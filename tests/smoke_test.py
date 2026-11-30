"""End-to-end smoke test of a running worker over MCP.

    pip install "mcp==1.30.0"
    python tests/smoke_test.py https://gui-worker-1.kapko.eu/mcp [MCP_TOKEN] [--basic=user:pass] [--no-browser] [--page=URL]

Checks auth, lists tools, opens a terminal, types, takes a screenshot, runs a shell
command, writes/reads a file, downloads a file and drives Chrome over CDP.
"""
import asyncio
import json
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def main(url: str, headers: dict, browser: bool = True, page: str = "https://example.com/") -> int:
    # 1. a request without credentials must be rejected (token or proxy basic auth)
    r = httpx.post(url, json={}, timeout=15)
    assert r.status_code == 401, f"expected 401 without credentials, got {r.status_code}"
    print("auth: 401 without credentials OK")

    fails = 0
    async with streamablehttp_client(url, headers=headers) as (rd, wr, _):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            tools = sorted(t.name for t in (await s.list_tools()).tools)
            print("tools:", ", ".join(tools))

            async def call(tool, **args):
                nonlocal fails
                res = await s.call_tool(tool, args)
                parts = []
                for c in res.content:
                    parts.append(c.text[:300] if c.type == "text" else f"<{c.type} {getattr(c, 'mimeType', '')} {len(getattr(c, 'data', ''))}b64>")
                status = "ERR" if res.isError else "ok"
                fails += res.isError
                print(f"[{status}] {tool}({json.dumps(args, ensure_ascii=False)[:80]}): {' | '.join(parts)[:400]}")
                return res

            await call("Snapshot", include_elements=False)
            await call("App", mode="launch", name="terminal")
            await call("Wait", seconds=2)
            await call("Type", text="echo ahoj-zo-workera > ~/work/typed.txt", press_enter=True)
            await call("Wait", seconds=1)
            await call("Shell", command="cat ~/work/typed.txt && uname -a")
            await call("Snapshot")
            await call("Shortcut", keys="alt+f4")
            await call("FileSystem", mode="write", path="work/hello.txt", content="Dobrý deň, šťastný ťuk!")
            await call("FileSystem", mode="read", path="work/hello.txt")
            await call("Clipboard", mode="set", text="clip-test")
            await call("Clipboard", mode="get")
            await call("Screenshot", max_width=800)
            if browser:
                await call("Browser", action="navigate", url=page, new_tab=True)
                await call("Browser", action="text")
                await call("Download", url=page, path="~/Downloads/example.html")
                await call("Browser", action="tabs")
                await call("Snapshot")
                await call("Screenshot", max_width=1000)
    print("FAILED" if fails else "ALL OK", f"({fails} tool errors)")
    return 1 if fails else 0


if __name__ == "__main__":
    import base64
    opt = lambda name: next((a.split("=", 1)[1] for a in sys.argv if a.startswith(f"--{name}=")), None)
    pos = [a for a in sys.argv[1:] if not a.startswith("--")]
    hdrs = {}
    if opt("basic"):
        hdrs["Authorization"] = "Basic " + base64.b64encode(opt("basic").encode()).decode()
    elif len(pos) > 1:
        hdrs["Authorization"] = f"Bearer {pos[1]}"
    url = pos[0]
    if opt("basic") and len(pos) > 1:  # both layers: token goes in the query string
        url += ("&" if "?" in url else "?") + f"token={pos[1]}"
    sys.exit(asyncio.run(main(url, hdrs, "--no-browser" not in sys.argv, opt("page") or "https://example.com/")))
