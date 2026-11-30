# ubuntu-gui-worker

A Docker container with a full **Ubuntu 24.04 desktop (XFCE)**, **Google Chrome** and a built-in
**MCP server**, so an AI agent (Claude) can work on it like on a computer: take screenshots, read
the screen as text, click, type, use keyboard shortcuts, run shell commands, download and move
files and drive the browser. A human can watch or take over in a web browser (noVNC).

One container = one worker. Spin up as many as you need on Portainer.

```
             https://<worker>.kapko.eu
                       │  (Nginx Proxy Manager, TLS, websockets)
┌──────────────────────┴──────────────────── container ───┐
│ nginx :8080   /mcp ─► MCP server :8000 (bearer token)   │
│               /    ─► noVNC :6080 ─► Xvnc :5901 (VNC pw) │
│ Xvnc :1 ── XFCE desktop ── Chrome (CDP 127.0.0.1:9222)  │
│ dbus + AT-SPI (accessibility tree for Snapshot)         │
│ supervisord runs and restarts all of the above          │
│ /home/worker = persistent volume                        │
└─────────────────────────────────────────────────────────┘
```

## MCP tools

Names match [Windows-MCP](https://github.com/CursorTouch/Windows-MCP) where an equivalent exists,
so skills written for the Windows harness carry over.

| Tool | What it does |
|---|---|
| `Snapshot` | Screen size, cursor, open windows and visible clickable elements (AT-SPI accessibility: buttons, links, fields with center x,y). Cheap text, use it before `Screenshot`. Works for XFCE apps and Chrome (browser UI and page content). |
| `Screenshot` | JPEG of the desktop or a region, scaled to `max_width`; tells you the scale to convert to screen coordinates. |
| `Click` | Click at x,y (left/right/middle, single/double). |
| `Move` | Move the mouse, or drag and drop. |
| `Type` | Type text (Unicode, Slovak diacritics OK), optionally click first, clear, press Enter. |
| `Shortcut` | Key combos: `ctrl+l`, `enter`, `alt+f4`, `ctrl+shift+t`, sequences like `ctrl+a ctrl+c`. |
| `Scroll` | Mouse wheel up/down/left/right at a point. |
| `Wait` | Sleep up to 60 s. |
| `App` | Launch apps (`chrome`, `terminal`, `files`, `editor`, any command), list/switch/close/maximize/resize windows. |
| `Shell` | Run bash as `worker` (passwordless sudo), with timeout. |
| `Process` | List or kill processes. |
| `FileSystem` | read (text, images as images, binaries as base64) / write (text or base64) / list / info / mkdir / move / delete. |
| `Download` | Download a URL into the container (`~/Downloads` by default). |
| `Clipboard` | Get/set the clipboard. |
| `Browser` | Drive the **visible** Chrome over CDP with Playwright: `navigate`, `text`, `html`, `tabs`, `click`, `fill`, `press`, `eval`, `back`, `wait_for`, `close_tab`. |
| `Scrape` | Open a URL in a new tab and return the page text. |

Rule of thumb for agents: `Shell` and `Browser` first (fast, cheap, reliable), `Snapshot` + `Click`/`Type`
for real GUI work, `Screenshot` only when pixels matter.

## Endpoints and auth

| Path | |
|---|---|
| `/mcp` | MCP, streamable HTTP (stateless, JSON responses). If `MCP_TOKEN` is set: `Authorization: Bearer <MCP_TOKEN>` **or** `?token=<MCP_TOKEN>`, otherwise HTTP 401. If it is not set, no token check. |
| `/` | noVNC web desktop; asks for `VNC_PASSWORD` if one is set. |
| `/healthz` | `ok` (used by the Docker healthcheck). |

Both secrets are **optional but recommended**. You can leave them out when something in front of the
worker already authenticates every request, e.g. a **Nginx Proxy Manager access list with basic auth**
(that is how the kapko.eu workers run). Never expose a worker with neither.

| Protection | MCP client must send | Desktop |
|---|---|---|
| `MCP_TOKEN` + `VNC_PASSWORD` | `Authorization: Bearer <token>` or `?token=` | VNC password prompt |
| NPM access list (basic auth), no token/password | `Authorization: Basic base64(user:pass)` | browser basic-auth prompt |
| both | basic auth on the proxy; the token can go in `?token=` | both prompts |

## Spin up a worker

### A. Portainer UI (by hand)

1. **Stacks → Add stack**, name it e.g. `gui-worker-1`.
2. Paste [`docker-compose.yml`](docker-compose.yml) into the web editor (or use *Repository* with this repo).
3. Environment variables:
   - `WORKER_NAME=gui-worker-1`
   - `MCP_TOKEN=` output of `openssl rand -hex 32` (optional, recommended; skip it when using an NPM access list)
   - `VNC_PASSWORD=` up to 8 characters (optional, recommended; empty = no VNC password)
   - optional: `RESOLUTION` (1600x900), `CPUS` (2), `MEMORY` (4g), `IMAGE`
4. Deploy. The container joins the external `proxy` network and publishes no ports.
5. **Nginx Proxy Manager → Proxy host**: `gui-worker-1.kapko.eu` → `http://gui-worker-1-worker-1:8080`,
   **Websockets support ON**, Block common exploits ON, SSL with the existing certificate, Force SSL.
   (Advanced: `proxy_read_timeout 3600s; proxy_buffering off;`)
   **Access list** (required if you skipped `MCP_TOKEN`/`VNC_PASSWORD`): NPM → Access Lists → add one with
   *Authorization* user(s) (basic auth) and select it on the proxy host. Check that the host then answers 401
   without credentials.
6. Check: `https://gui-worker-1.kapko.eu/healthz` → `ok`; open `https://gui-worker-1.kapko.eu/` for the desktop.

### B. Script (Portainer + NPM API)

```bash
export PORTAINER_URL=https://portainer.kapko.eu PORTAINER_TOKEN=ptr_xxx
export NPM_URL=https://proxy.kapko.eu NPM_EMAIL=... NPM_PASSWORD=...   # optional
python3 scripts/worker_ctl.py create gui-worker-2
python3 scripts/worker_ctl.py list
python3 scripts/worker_ctl.py delete gui-worker-2      # also removes its volume and proxy host
```

`create` generates the MCP token and VNC password, prints them once and saves them to
`gui-worker-2.worker.json`. With `--access-list <name>` it puts the worker behind that existing NPM access
list instead and sets no token/password (`--with-secrets` keeps both).

### C. Plain Docker (local test)

```bash
docker run -d --name gw --shm-size 2g -p 8080:8080 \
  -e MCP_TOKEN=$(openssl rand -hex 32) -e VNC_PASSWORD=secret12 \
  ghcr.io/fabian-kapko/ubuntu-gui-worker:latest
```

## Connect Claude to a worker

- **Claude Code**: `claude mcp add --transport http gui-worker-1 https://gui-worker-1.kapko.eu/mcp --header "Authorization: Bearer <MCP_TOKEN>"`
- **claude.ai custom connector** (no header support): URL `https://gui-worker-1.kapko.eu/mcp?token=<MCP_TOKEN>`
- **Any MCP gateway** (e.g. the kapko.eu gateway): streamable HTTP, URL `/mcp`, header `Authorization: Bearer <MCP_TOKEN>`.
- **Behind an NPM access list**: send `Authorization: Basic <base64 user:pass>` instead
  (Claude Code: `--header "Authorization: Basic $(printf 'user:pass' | base64)"`).

Smoke test from any machine with Python:

```bash
pip install "mcp==1.30.0"
python tests/smoke_test.py https://gui-worker-1.kapko.eu/mcp <MCP_TOKEN>
python tests/smoke_test.py https://gui-worker-1.kapko.eu/mcp --basic=user:pass   # NPM access list, no token
```

## Image

Built by GitHub Actions on every push to `main` and pushed to
`ghcr.io/fabian-kapko/ubuntu-gui-worker:latest` (and `:sha-<commit>`).
To update a worker: Portainer → stack → *Pull and redeploy* (home volume is kept).

Local build: `docker build -t ubuntu-gui-worker .`
(`--build-arg BROWSER=none` skips Chrome; behind a TLS-intercepting proxy add
`--secret id=extra_ca,src=/path/to/ca.pem` so pip trusts it.)

## Security notes

- Whoever passes the auth (token or basic auth) controls the desktop and has sudo inside the container.
  Use a per-worker `MCP_TOKEN`, an NPM access list, or both; never neither. Rotate: change it, redeploy.
- The container is not privileged and has no Docker socket. Chrome runs with `--no-sandbox`
  (normal for Chrome in Docker); set `CHROME_NO_SANDBOX=0` if your host allows user namespaces.
- VNC itself listens only on localhost inside the container; the outside sees only nginx :8080.

See [docs/BUILD.md](docs/BUILD.md) for how this was built and the design decisions.
