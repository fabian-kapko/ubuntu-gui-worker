"""MCP server for the Ubuntu GUI worker.

Gives an AI agent the desktop of this container: screenshots, accessibility snapshot,
mouse/keyboard, apps/windows, shell, files, downloads, clipboard and a Chrome driven
over CDP. Tool names follow Windows-MCP (Screenshot, Snapshot, Click, Type, Shortcut,
Scroll, Move, App, Wait, Clipboard, Process, FileSystem, Scrape) so the same skills
work on both. Linux-only extras: Shell, Download, Browser.

Transport: streamable HTTP on 127.0.0.1:8000/mcp (nginx in front on :8080).
Auth: `Authorization: Bearer <MCP_TOKEN>` or `?token=<MCP_TOKEN>`.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import io
import json
import mimetypes
import os
import shlex
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Literal

import httpx
import uvicorn
from mcp.server.fastmcp import FastMCP, Image
from mcp.server.transport_security import TransportSecuritySettings
from PIL import Image as PILImage
from PIL import ImageGrab

HOME = Path(os.environ.get("HOME", "/home/worker"))
WORKER_NAME = os.environ.get("WORKER_NAME", os.uname().nodename)
CDP_URL = "http://127.0.0.1:9222"
MAX_TEXT = 60_000
MAX_FILE_BYTES = 8 * 1024 * 1024

mcp = FastMCP(
    name=f"ubuntu-gui-worker ({WORKER_NAME})",
    instructions=(
        f"Ubuntu 24.04 XFCE desktop in a Docker container named '{WORKER_NAME}', user 'worker' "
        "(passwordless sudo), home /home/worker (persistent volume), downloads in ~/Downloads. "
        "Prefer Shell and Browser (CDP: navigate/text/click/fill/eval) over pixel clicking; they are faster "
        "and cheaper. For GUI work: Snapshot first (windows + clickable elements as text), Screenshot only "
        "when you must see pixels. Coordinates are screen pixels of the full desktop (see Snapshot 'screen'). "
        "Screenshots may be scaled down; the tool says the scale. Chrome is started with "
        "remote debugging so Browser/Scrape can drive the same window you see."
    ),
    host="127.0.0.1",
    port=8000,
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


# ---------------------------------------------------------------- helpers

def _run(cmd: list[str] | str, timeout: float = 30, check: bool = False, shell: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, shell=shell, capture_output=True, text=True, timeout=timeout, check=check,
        executable="/bin/bash" if shell else None,
    )


def _xdo(*args: str) -> str:
    r = _run(["xdotool", *args], timeout=20)
    if r.returncode != 0:
        raise RuntimeError(f"xdotool {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout.strip()


def _trunc(s: str, limit: int = MAX_TEXT) -> str:
    return s if len(s) <= limit else s[:limit] + f"\n… [truncated, {len(s) - limit} more chars]"


def _screen_size() -> tuple[int, int]:
    w, h = _xdo("getdisplaygeometry").split()
    return int(w), int(h)


def _resolve(path: str) -> Path:
    p = Path(os.path.expanduser(path))
    return p if p.is_absolute() else HOME / p


KEY_ALIASES = {
    "enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape", "tab": "Tab",
    "backspace": "BackSpace", "delete": "Delete", "del": "Delete", "space": "space",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right", "home": "Home", "end": "End",
    "pageup": "Prior", "pgup": "Prior", "pagedown": "Next", "pgdn": "Next", "insert": "Insert",
    "win": "super", "windows": "super", "cmd": "super", "meta": "super", "super": "super",
    "ctrl": "ctrl", "control": "ctrl", "alt": "alt", "shift": "shift",
    "printscreen": "Print", "menu": "Menu",
}


def _norm_key(combo: str) -> str:
    parts = []
    for k in combo.replace(" ", "").split("+"):
        low = k.lower()
        if low in KEY_ALIASES:
            parts.append(KEY_ALIASES[low])
        elif len(low) > 1 and low[0] == "f" and low[1:].isdigit():
            parts.append(low.upper())
        else:
            parts.append(k)
    return "+".join(parts)


def _windows() -> list[dict]:
    r = _run(["wmctrl", "-lpG"])
    active = ""
    a = _run(["xdotool", "getactivewindow"])
    if a.returncode == 0 and a.stdout.strip():
        active = hex(int(a.stdout.strip()))
    out = []
    for line in r.stdout.splitlines():
        f = line.split(None, 8)
        if len(f) < 8:
            continue
        wid, desk, pid, x, y, w, h = f[0], f[1], f[2], *map(int, f[3:7])
        title = f[8] if len(f) > 8 else ""
        if desk == "-1":  # panels/desktop
            continue
        out.append({"id": wid, "title": title, "pid": int(pid), "x": x, "y": y, "w": w, "h": h,
                    "active": int(wid, 16) == int(active, 16) if active else False})
    return out


# ---------------------------------------------------------------- screen

@mcp.tool(name="Screenshot")
def screenshot(max_width: int = 1280, quality: int = 70, x: int | None = None, y: int | None = None,
               width: int | None = None, height: int | None = None) -> list:
    """Capture the desktop (or a region x,y,width,height) as JPEG.

    The image is scaled down to max_width; multiply image coordinates by the reported
    scale to get screen coordinates for Click/Move. Use Snapshot first when text is enough.
    """
    bbox = None
    if None not in (x, y, width, height):
        bbox = (x, y, x + width, y + height)
    img = ImageGrab.grab(bbox=bbox, xdisplay=os.environ.get("DISPLAY", ":1")).convert("RGB")
    mon = {"left": bbox[0] if bbox else 0, "top": bbox[1] if bbox else 0}
    raw_size = img.size
    scale = 1.0
    if img.width > max_width:
        scale = img.width / max_width
        img = img.resize((max_width, round(img.height / scale)), PILImage.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=max(20, min(quality, 95)))
    info = (f"region left={mon['left']} top={mon['top']} {raw_size[0]}x{raw_size[1]}; "
            f"image {img.width}x{img.height}; scale={scale:.3f} (screen = region_offset + image_xy*scale)")
    return [info, Image(data=buf.getvalue(), format="jpeg")]


INTERACTIVE_ROLES = {
    "push button", "toggle button", "check box", "radio button", "menu item", "check menu item",
    "radio menu item", "menu", "combo box", "entry", "password text", "text", "link", "page tab",
    "list item", "tree item", "spin button", "slider", "icon", "table cell", "search box", "button",
}


def _a11y_elements(time_budget: float = 4.0, limit: int = 300) -> tuple[list[dict], str]:
    try:
        import pyatspi  # system package, visible via --system-site-packages
    except Exception as e:  # noqa: BLE001
        return [], f"accessibility unavailable: {e}"
    deadline = time.monotonic() + time_budget
    out: list[dict] = []

    def walk(node, app_name, depth=0):
        if time.monotonic() > deadline or len(out) >= limit or depth > 40 or node is None:
            return
        try:
            role = node.getRoleName()
            states = node.getState()
            if role != "application" and not states.contains(pyatspi.STATE_SHOWING):
                return
            if role in INTERACTIVE_ROLES:
                ext = node.queryComponent().getExtents(pyatspi.DESKTOP_COORDS)
                if ext.width > 0 and ext.height > 0:
                    name = (node.name or "").strip()
                    if not name and role in ("text", "entry"):
                        try:
                            ti = node.queryText()
                            name = ti.getText(0, min(ti.characterCount, 80))
                        except Exception:  # noqa: BLE001
                            pass
                    out.append({"app": app_name, "role": role, "name": name[:120],
                                "x": ext.x + ext.width // 2, "y": ext.y + ext.height // 2,
                                "focused": states.contains(pyatspi.STATE_FOCUSED)})
            for i in range(min(node.childCount, 500)):
                walk(node.getChildAtIndex(i), app_name, depth + 1)
        except Exception:  # noqa: BLE001
            return

    try:
        desktop = pyatspi.Registry.getDesktop(0)
        for i in range(desktop.childCount):
            app = desktop.getChildAtIndex(i)
            if app is not None:
                walk(app, app.name or "?")
    except Exception as e:  # noqa: BLE001
        return out, f"accessibility error: {e}"
    note = "" if time.monotonic() <= deadline else "(time budget hit, list may be partial)"
    return out, note


@mcp.tool(name="Snapshot")
def snapshot(include_elements: bool = True) -> str:
    """Desktop state as text: screen size, cursor, open windows (id/title/geometry/active) and,
    when available, visible interactive accessibility elements with click coordinates (center x,y).
    Much cheaper than a screenshot. Chrome pages are better read with Browser(action='text')."""
    w, h = _screen_size()
    loc = _xdo("getmouselocation", "--shell")
    cur = dict(line.split("=") for line in loc.splitlines() if "=" in line)
    result: dict = {"worker": WORKER_NAME, "screen": {"w": w, "h": h},
                    "cursor": {"x": int(cur.get("X", 0)), "y": int(cur.get("Y", 0))},
                    "windows": _windows()}
    if include_elements:
        els, note = _a11y_elements()
        result["elements"] = els
        if note:
            result["elements_note"] = note
    return _trunc(json.dumps(result, ensure_ascii=False))


# ---------------------------------------------------------------- input

BUTTONS = {"left": "1", "middle": "2", "right": "3"}


@mcp.tool(name="Click")
def click(x: int, y: int, button: Literal["left", "right", "middle"] = "left", clicks: int = 1) -> str:
    """Move the mouse to screen (x, y) and click. clicks=2 for double-click."""
    _xdo("mousemove", "--sync", str(x), str(y))
    _xdo("click", "--repeat", str(max(1, clicks)), "--delay", "80", BUTTONS[button])
    return f"{button} click x{clicks} at ({x},{y})"


@mcp.tool(name="Move")
def move(x: int, y: int, drag: bool = False, from_x: int | None = None, from_y: int | None = None) -> str:
    """Move the mouse to (x, y). drag=True presses the left button at (from_x, from_y) or the
    current position, moves to (x, y) and releases (drag and drop)."""
    if drag:
        if from_x is not None and from_y is not None:
            _xdo("mousemove", "--sync", str(from_x), str(from_y))
        _xdo("mousedown", "1")
        time.sleep(0.1)
        _xdo("mousemove", "--sync", str(x), str(y))
        time.sleep(0.1)
        _xdo("mouseup", "1")
        return f"dragged to ({x},{y})"
    _xdo("mousemove", "--sync", str(x), str(y))
    return f"moved to ({x},{y})"


@mcp.tool(name="Type")
def type_text(text: str, x: int | None = None, y: int | None = None, clear: bool = False,
              press_enter: bool = False) -> str:
    """Type text into the focused field (optionally click (x, y) first). clear=True selects all
    and deletes first. Unicode (Slovak diacritics etc.) is supported."""
    if x is not None and y is not None:
        click(x, y)
        time.sleep(0.15)
    if clear:
        _xdo("key", "--clearmodifiers", "ctrl+a")
        _xdo("key", "--clearmodifiers", "BackSpace")
    if text:
        _xdo("type", "--clearmodifiers", "--delay", "8", "--", text)
    if press_enter:
        _xdo("key", "--clearmodifiers", "Return")
    return f"typed {len(text)} chars" + (" + Enter" if press_enter else "")


@mcp.tool(name="Shortcut")
def shortcut(keys: str, repeat: int = 1) -> str:
    """Press a key or combo, e.g. 'ctrl+l', 'enter', 'alt+f4', 'ctrl+shift+t', 'win'.
    Several combos separated by spaces are pressed in order: 'ctrl+a ctrl+c'."""
    combos = [_norm_key(c) for c in keys.split()]
    for _ in range(max(1, repeat)):
        _xdo("key", "--clearmodifiers", "--delay", "50", *combos)
    return f"pressed {' '.join(combos)}" + (f" x{repeat}" if repeat > 1 else "")


@mcp.tool(name="Scroll")
def scroll(direction: Literal["up", "down", "left", "right"] = "down", amount: int = 3,
           x: int | None = None, y: int | None = None) -> str:
    """Scroll with the mouse wheel at (x, y) (or where the cursor is). amount = wheel notches."""
    if x is not None and y is not None:
        _xdo("mousemove", "--sync", str(x), str(y))
    btn = {"up": "4", "down": "5", "left": "6", "right": "7"}[direction]
    _xdo("click", "--repeat", str(max(1, amount)), "--delay", "30", btn)
    return f"scrolled {direction} {amount}"


@mcp.tool(name="Wait")
async def wait(seconds: float = 1.0) -> str:
    """Sleep for the given number of seconds (max 60)."""
    await asyncio.sleep(max(0.0, min(seconds, 60.0)))
    return f"waited {seconds}s"


@mcp.tool(name="Clipboard")
def clipboard(mode: Literal["get", "set"] = "get", text: str = "") -> str:
    """Read or set the desktop clipboard."""
    if mode == "set":
        subprocess.run(["xclip", "-selection", "clipboard", "-i"], input=text, text=True, timeout=10, check=True)
        return f"clipboard set ({len(text)} chars)"
    r = _run(["xclip", "-selection", "clipboard", "-o"], timeout=10)
    return _trunc(r.stdout) if r.returncode == 0 else "(clipboard empty)"


# ---------------------------------------------------------------- apps / processes / shell

APP_COMMANDS = {
    "chrome": "/usr/local/bin/chrome", "browser": "/usr/local/bin/chrome", "google chrome": "/usr/local/bin/chrome",
    "terminal": "xfce4-terminal", "files": "thunar", "file manager": "thunar", "thunar": "thunar",
    "editor": "mousepad", "text editor": "mousepad", "mousepad": "mousepad", "image viewer": "ristretto",
    "task manager": "xfce4-taskmanager",
}


def _spawn(command: str) -> int:
    p = subprocess.Popen(
        shlex.split(command), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True, cwd=str(HOME),
    )
    return p.pid


@mcp.tool(name="App")
def app(mode: Literal["launch", "list", "switch", "close", "maximize", "resize"] = "list",
        name: str = "", args: str = "", x: int | None = None, y: int | None = None,
        width: int | None = None, height: int | None = None) -> str:
    """Manage apps and windows.
    launch: start an app by friendly name (chrome, terminal, files, editor, image viewer, task manager)
            or any command line; args are appended (e.g. a URL for chrome).
    list: open windows. switch/close/maximize/resize: target a window by title substring or id (0x...)."""
    if mode == "launch":
        cmd = APP_COMMANDS.get(name.lower().strip(), name)
        full = f"{cmd} {args}".strip()
        pid = _spawn(full)
        time.sleep(1.5)
        return f"launched `{full}` pid={pid}"
    wins = _windows()
    if mode == "list":
        return json.dumps(wins, ensure_ascii=False)
    target = None
    for wdw in wins:
        if name and (name == wdw["id"] or name.lower() in wdw["title"].lower()):
            target = wdw
            break
    if not target:
        return f"no window matching '{name}'. Open: " + json.dumps([w_["title"] for w_ in wins], ensure_ascii=False)
    wid = target["id"]
    if mode == "switch":
        _run(["wmctrl", "-i", "-a", wid])
    elif mode == "close":
        _run(["wmctrl", "-i", "-c", wid])
    elif mode == "maximize":
        _run(["wmctrl", "-i", "-r", wid, "-b", "add,maximized_vert,maximized_horz"])
    elif mode == "resize":
        _run(["wmctrl", "-i", "-r", wid, "-b", "remove,maximized_vert,maximized_horz"])
        geo = f"0,{x if x is not None else -1},{y if y is not None else -1},{width or -1},{height or -1}"
        _run(["wmctrl", "-i", "-r", wid, "-e", geo])
    return f"{mode}: {target['title']} ({wid})"


@mcp.tool(name="Shell")
async def shell(command: str, timeout: int = 120, cwd: str = "~") -> str:
    """Run a bash command as user 'worker' (sudo works without password) on the desktop session
    (DISPLAY=:1). Returns exit code, stdout and stderr. For long-running GUI apps use App(launch)."""
    proc = await asyncio.create_subprocess_exec(
        "/bin/bash", "-lc", command, cwd=str(_resolve(cwd)),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=max(1, min(timeout, 3600)))
    except asyncio.TimeoutError:
        os.killpg(proc.pid, signal.SIGKILL)
        return f"timeout after {timeout}s (process group killed)"
    return _trunc(json.dumps({"exit": proc.returncode,
                              "stdout": out.decode(errors="replace"),
                              "stderr": err.decode(errors="replace")}, ensure_ascii=False))


@mcp.tool(name="Process")
def process(mode: Literal["list", "kill"] = "list", name: str = "", pid: int | None = None) -> str:
    """List processes (optionally filtered by name) or kill by pid / name."""
    if mode == "kill":
        if pid:
            os.kill(pid, signal.SIGTERM)
            return f"sent SIGTERM to {pid}"
        if name:
            r = _run(["pkill", "-f", name])
            return f"pkill -f {name}: exit {r.returncode}"
        return "give pid or name"
    r = _run(["ps", "-eo", "pid,pcpu,pmem,etime,args", "--sort=-pcpu"])
    lines = r.stdout.splitlines()
    if name:
        lines = lines[:1] + [ln for ln in lines[1:] if name.lower() in ln.lower()]
    return _trunc("\n".join(lines[:200]))


# ---------------------------------------------------------------- files

@mcp.tool(name="FileSystem")
def filesystem(mode: Literal["read", "write", "list", "delete", "info", "mkdir", "move"] = "list",
               path: str = "~", content: str = "", encoding: Literal["text", "base64"] = "text",
               destination: str = "", append: bool = False) -> list | str:
    """Files in the container (relative paths are under /home/worker).
    read: text files return text; images return the image; other binaries return base64 (max 8 MB).
          encoding='base64' forces base64 (use it to pull any file to yourself).
    write: write content (text, or base64 with encoding='base64'), creates parent dirs.
    list / info / mkdir / delete (files or whole dirs) / move (to destination)."""
    p = _resolve(path)
    if mode == "list":
        if not p.is_dir():
            return f"not a directory: {p}"
        rows = []
        for c in sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower()))[:1000]:
            try:
                st = c.stat()
                rows.append(f"{'d' if c.is_dir() else '-'} {st.st_size:>12} {time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime))} {c.name}")
            except OSError:
                rows.append(f"? {c.name}")
        return f"{p}\n" + "\n".join(rows)
    if mode == "info":
        if not p.exists():
            return f"not found: {p}"
        st = p.stat()
        mime = mimetypes.guess_type(p.name)[0]
        return json.dumps({"path": str(p), "dir": p.is_dir(), "size": st.st_size, "mime": mime,
                           "modified": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))})
    if mode == "mkdir":
        p.mkdir(parents=True, exist_ok=True)
        return f"created {p}"
    if mode == "delete":
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
        else:
            return f"not found: {p}"
        return f"deleted {p}"
    if mode == "move":
        dst = _resolve(destination)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(p), str(dst))
        return f"moved {p} -> {dst}"
    if mode == "write":
        p.parent.mkdir(parents=True, exist_ok=True)
        data = base64.b64decode(content) if encoding == "base64" else content.encode()
        with open(p, "ab" if append else "wb") as fh:
            fh.write(data)
        return f"wrote {len(data)} bytes to {p}"
    # read
    if not p.is_file():
        return f"not a file: {p}"
    size = p.stat().st_size
    if size > MAX_FILE_BYTES:
        return f"{p} is {size} bytes (> {MAX_FILE_BYTES}); split it with Shell (e.g. split/head) or read a part"
    data = p.read_bytes()
    mime = mimetypes.guess_type(p.name)[0] or ""
    if encoding != "base64" and mime in ("image/png", "image/jpeg", "image/gif", "image/webp"):
        return [f"{p} ({size} bytes, {mime})", Image(data=data, format=mime.split("/")[1])]
    if encoding != "base64":
        try:
            return _trunc(data.decode("utf-8"))
        except UnicodeDecodeError:
            pass
    return json.dumps({"path": str(p), "size": size, "mime": mime or "application/octet-stream",
                       "base64": base64.b64encode(data).decode()})


@mcp.tool(name="Download")
async def download(url: str, path: str = "~/Downloads/", timeout: int = 300) -> str:
    """Download a URL into the container (default ~/Downloads/, file name taken from the URL or
    the Content-Disposition header). Returns the saved path and size. Use FileSystem(read) to get it."""
    dest = _resolve(path)
    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout) as client:
        async with client.stream("GET", url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"}) as r:
            r.raise_for_status()
            if path.endswith("/") or dest.is_dir():
                fname = ""
                cd = r.headers.get("content-disposition", "")
                if "filename=" in cd:
                    fname = cd.split("filename=")[-1].strip('"; ')
                fname = fname or (r.url.path.rstrip("/").split("/")[-1]) or "download"
                dest.mkdir(parents=True, exist_ok=True)
                dest = dest / os.path.basename(fname)
            dest.parent.mkdir(parents=True, exist_ok=True)
            n = 0
            with open(dest, "wb") as fh:
                async for chunk in r.aiter_bytes(1 << 16):
                    fh.write(chunk)
                    n += len(chunk)
    return json.dumps({"path": str(dest), "size": n, "content_type": r.headers.get("content-type")})


# ---------------------------------------------------------------- browser (Chrome over CDP)

async def _cdp_ready(timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    async with httpx.AsyncClient(timeout=2) as client:
        while time.monotonic() < deadline:
            try:
                if (await client.get(f"{CDP_URL}/json/version")).status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)
    return False


async def _ensure_chrome() -> None:
    if await _cdp_ready(0.5):
        return
    _spawn("/usr/local/bin/chrome about:blank")
    if not await _cdp_ready(20):
        raise RuntimeError("Chrome did not start (no CDP on 127.0.0.1:9222)")


async def _active_page(ctx, pages):
    """The tab the user/agent used last: /json/list is ordered most-recently-activated first."""
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            targets = [t for t in (await client.get(f"{CDP_URL}/json/list")).json() if t.get("type") == "page"]
        want = targets[0]["id"] if targets else None
        for p in pages:
            cdp = await ctx.new_cdp_session(p)
            try:
                info = await cdp.send("Target.getTargetInfo")
            finally:
                await cdp.detach()
            if info["targetInfo"]["targetId"] == want:
                return p
    except Exception:  # noqa: BLE001
        pass
    return pages[-1]


async def _with_page(fn, tab: int | None = None, new_tab: bool = False):
    from playwright.async_api import async_playwright

    await _ensure_chrome()
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(CDP_URL)
        try:
            ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
            pages = [p for p in ctx.pages if not p.url.startswith("devtools://")]
            if new_tab or not pages:
                page = await ctx.new_page()
            elif tab is not None:
                page = pages[tab]
            else:
                page = await _active_page(ctx, pages)
            await page.bring_to_front()
            return await fn(page, ctx)
        finally:
            # Only disconnects Playwright; the visible Chrome keeps running.
            await browser.close()


@mcp.tool(name="Browser")
async def browser(action: Literal["navigate", "text", "html", "tabs", "click", "fill", "press", "eval",
                                  "back", "wait_for", "close_tab"] = "tabs",
                  url: str = "", selector: str = "", value: str = "", script: str = "",
                  tab: int | None = None, new_tab: bool = False, timeout_ms: int = 30000) -> str:
    """Drive the visible Chrome through CDP (Playwright). Faster and more reliable than clicking pixels.
    navigate(url, new_tab) · text (visible page text) · html · tabs (list) · click(selector) ·
    fill(selector, value) · press(value='Enter', selector optional) · eval(script: JS expression) ·
    back · wait_for(selector) · close_tab. Selectors are Playwright selectors, e.g. 'text=Log in',
    'role=button[name="Search"]', '#id', 'input[name=q]'. tab = index from 'tabs' (default: last)."""

    async def do(page, ctx):
        page.set_default_timeout(timeout_ms)
        if action == "tabs":
            return json.dumps([{"tab": i, "url": p.url, "title": await p.title()}
                               for i, p in enumerate(x for x in ctx.pages if not x.url.startswith("devtools://"))],
                              ensure_ascii=False)
        if action == "navigate":
            await page.goto(url, wait_until="domcontentloaded")
        elif action == "back":
            await page.go_back()
        elif action == "click":
            await page.locator(selector).first.click()
        elif action == "fill":
            await page.locator(selector).first.fill(value)
        elif action == "press":
            if selector:
                await page.locator(selector).first.press(value or "Enter")
            else:
                await page.keyboard.press(value or "Enter")
        elif action == "wait_for":
            await page.locator(selector).first.wait_for()
        elif action == "eval":
            res = await page.evaluate(script)
            return _trunc(json.dumps(res, ensure_ascii=False, default=str))
        elif action == "html":
            return _trunc(await page.content())
        elif action == "text":
            return _trunc(f"URL: {page.url}\nTITLE: {await page.title()}\n\n" + await page.inner_text("body"))
        elif action == "close_tab":
            u = page.url
            await page.close()
            return f"closed {u}"
        await page.wait_for_timeout(300)
        return f"{action} ok → {page.url} | {await page.title()}"

    return await _with_page(do, tab=tab, new_tab=new_tab or (action == "navigate" and new_tab))


@mcp.tool(name="Scrape")
async def scrape(url: str) -> str:
    """Open a URL in the visible Chrome (new tab) and return its text content."""
    async def do(page, ctx):
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        try:
            await page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:  # noqa: BLE001
            pass
        return _trunc(f"URL: {page.url}\nTITLE: {await page.title()}\n\n" + await page.inner_text("body"))
    return await _with_page(do, new_tab=True)


# ---------------------------------------------------------------- auth + app

class BearerAuth:
    """ASGI middleware: requires MCP_TOKEN via Authorization header or ?token= query."""

    def __init__(self, app, token: str):
        self.app, self.token = app, token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and self.token:
            headers = dict(scope.get("headers") or [])
            given = b""
            auth = headers.get(b"authorization", b"")
            if auth.lower().startswith(b"bearer "):
                given = auth[7:].strip()
            else:
                for part in (scope.get("query_string") or b"").split(b"&"):
                    if part.startswith(b"token="):
                        given = part[6:]
            if not hmac.compare_digest(given, self.token):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"www-authenticate", b"Bearer")]})
                await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})
                return
        await self.app(scope, receive, send)


def main() -> None:
    # Read the token, then drop it from the environment so Shell/App children never inherit it.
    token = os.environ.pop("MCP_TOKEN", "")
    if not token:
        print("WARNING: MCP_TOKEN not set, /mcp accepts every request (protect it in front, e.g. NPM access list)")
    app = BearerAuth(mcp.streamable_http_app(), token)
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="info", proxy_headers=True,
                forwarded_allow_ips="127.0.0.1")


if __name__ == "__main__":
    main()
