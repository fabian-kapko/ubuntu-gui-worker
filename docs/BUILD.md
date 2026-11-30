# How this was built

Built on 2026-11-30 by Claude (Claude Code, cloud session) for Fabián's homelab
(Portainer + Nginx Proxy Manager on kapko.eu). Goal: Claude can create its own Linux GUI
workers and control them over MCP, like the Windows harness VM but disposable and many.

## Design decisions

| Decision | Why |
|---|---|
| **Ubuntu 24.04 + XFCE** | Light, stable, full GTK desktop with accessibility. GNOME needs systemd, KDE is heavy. |
| **TigerVNC `Xvnc` as the X server** | One process is both the X display and the VNC server: no Xvfb + x11vnc pair. Bound to localhost. |
| **noVNC + websockify behind nginx** | One HTTP port (8080) for both MCP and the web desktop, so one NPM proxy host per worker. |
| **Google Chrome .deb, not Chromium** | Chromium on Ubuntu 24.04 is a snap and snaps do not run in Docker. Real Chrome also matches the Windows harness. |
| **Chrome with `--remote-debugging-port=9222` (localhost)** | The `Browser`/`Scrape` tools attach with Playwright `connect_over_cdp` to the *same* Chrome you see on screen, so agent and human share tabs, cookies and logins. No bundled Playwright browsers. |
| **Python MCP server (`mcp` 1.30, FastMCP), streamable HTTP, stateless, JSON responses** | Works through proxies and gateways without sticky sessions. Pinned to 1.x because 2.x changed the API. |
| **Tool names like Windows-MCP** | Same skills/prompts work on Windows and Linux workers. |
| **xdotool / wmctrl / xclip** | Mouse, keyboard (Unicode typing), windows and clipboard. Simple and robust on X11. |
| **Pillow `ImageGrab` for screenshots** | `mss` failed on Xvnc (`drawable's visual not found`). Pillow's XCB grab works. |
| **AT-SPI (pyatspi) for `Snapshot`** | Text list of clickable elements with coordinates, far cheaper than screenshots. Needs a fixed session D-Bus shared by desktop and MCP (`/tmp/worker-bus`) and, for Chrome, `ACCESSIBILITY_ENABLED=1` + `--force-renderer-accessibility`. |
| **Bearer token checked in the MCP server (ASGI middleware)**, also `?token=` | claude.ai custom connectors cannot send headers; the query form covers them. Constant-time compare. |
| **supervisord** | Starts and restarts dbus, Xvnc, XFCE, websockify, MCP, nginx. |
| **Non-root `worker` user with passwordless sudo, `/home/worker` volume** | Agent can `apt install` what it needs; downloads and Chrome profile survive redeploys. |
| **Secrets only via env; unset before supervisord starts, the token goes to `/run/mcp.env` (0600) loaded only by the MCP process** | Desktop apps and Chrome don't inherit the token in their environment. |
| **Image on GHCR via GitHub Actions** | Portainer just pulls; "Pull and redeploy" updates a worker. |

## Auth modes (changed 2026-11-30, Fabián's request)

`MCP_TOKEN` and `VNC_PASSWORD` are optional (recommended). Without a token the MCP server accepts every
request; without a VNC password Xvnc runs with `-SecurityTypes None`. On kapko.eu the workers run with
neither and are protected by a Nginx Proxy Manager access list with basic auth on the proxy host, so one
set of credentials (kept in Bitwarden) covers MCP and the web desktop. Never run a worker reachable from
outside with no protection at all.

## Problems hit while building (and fixes)

1. `pip` failed behind the build sandbox's TLS-intercepting proxy → optional BuildKit secret `extra_ca` sets `PIP_CERT`. Not needed on GitHub Actions or the homelab.
2. Playwright's bundled Node driver crashed (`Connection closed while reading from the driver`): missing `libatomic.so.1` → `libatomic1` added.
3. `mss` screenshots failed on Xvnc → switched to Pillow `ImageGrab.grab(xdisplay=":1")`.
4. `Snapshot` returned no elements: the AT-SPI "application" nodes have no SHOWING state, the walker stopped at them → skip that check for applications.
5. Chrome exposed no accessibility tree → `ACCESSIBILITY_ENABLED=1` in the launcher.
6. Browser actions went to the wrong tab (Playwright's page order ≠ recency) → pick the tab Chrome lists first in `/json/list` (most recently activated).
7. nginx redirect `/` → `http://host:8080/vnc.html` broke behind NPM → `absolute_redirect off`.

## Verified

Local run in Docker (`tests/smoke_test.py`): 401 without token; all 16 tools listed; terminal
launched, text typed into it and read back via `Shell`; Unicode file write/read; clipboard;
screenshot; Chrome navigate/text/tabs over CDP; download; `Snapshot` lists XFCE panel/terminal
and Chrome UI + page elements with coordinates. Then deployed as `gui-worker-1` on Portainer and
tested over MCP through `https://gui-worker-1.kapko.eu/mcp` (see the repo history / thread).

## File map

```
Dockerfile                       image
docker-compose.yml               Portainer stack (one worker)
.env.example                     stack variables
mcp_server/server.py             MCP server (all tools)
rootfs/usr/local/bin/entrypoint.sh   secrets, home volume seed, starts supervisord
rootfs/usr/local/bin/chrome      Chrome launcher (CDP, accessibility, no-sandbox)
rootfs/usr/local/bin/start-desktop.sh  XFCE session
rootfs/etc/supervisor/conf.d/worker.conf  process list
rootfs/etc/nginx/conf.d/worker.conf       :8080 routing
scripts/worker_ctl.py            create/list/delete workers via Portainer + NPM API
tests/smoke_test.py              end-to-end MCP test
.github/workflows/build.yml      build + push to GHCR
```

## Troubleshooting

- `docker logs <container>`: MCP server log; `docker exec <c> supervisorctl status`: all processes.
- Black desktop in noVNC: `supervisorctl restart desktop`.
- Chrome won't start: `supervisorctl tail mcp`, or run `chrome` in the desktop terminal. Delete
  `~/.config/chrome-worker/Singleton*` after an unclean stop.
- `Browser` errors "no CDP": Chrome was started without the launcher (e.g. `google-chrome` directly).
  Close it and use `App(launch, chrome)` or just call `Browser` again.
