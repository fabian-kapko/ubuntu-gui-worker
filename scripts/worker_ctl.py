#!/usr/bin/env python3
"""Create, list and remove Ubuntu GUI workers on Portainer (+ Nginx Proxy Manager).

Standard library only, so it runs anywhere with Python 3.9+ (the Windows harness VM too).

Environment:
  PORTAINER_URL        e.g. https://portainer.kapko.eu
  PORTAINER_TOKEN      Portainer access token (My account > Access tokens)
  PORTAINER_ENDPOINT   endpoint id (optional, default: the first endpoint)
  NPM_URL              e.g. https://proxy.kapko.eu          (optional: skip proxy host if unset)
  NPM_EMAIL / NPM_PASSWORD   NPM login                       (optional, same)
  WORKER_DOMAIN        e.g. kapko.eu  -> worker gets <name>.kapko.eu
  WORKER_IMAGE         default ghcr.io/fabian-kapko/ubuntu-gui-worker:latest

Usage:
  worker_ctl.py create gui-worker-2 [--access-list gui-workers [--with-secrets]] [--resolution 1600x900] [--cpus 2] [--memory 4g]
  worker_ctl.py list
  worker_ctl.py delete gui-worker-2 [--keep-volume]

`create` prints the MCP URL and the generated MCP token / VNC password ONCE. It writes them
to ./<name>.worker.json as well (keep that file private).
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path

COMPOSE = (Path(__file__).resolve().parent.parent / "docker-compose.yml")


def http(method: str, url: str, body=None, headers=None, timeout=120):
    data = None
    hdrs = {"Accept": "application/json", **(headers or {})}
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raise SystemExit(f"{method} {url} -> HTTP {e.code}: {e.read().decode(errors='replace')[:500]}")


class Portainer:
    def __init__(self):
        self.url = os.environ["PORTAINER_URL"].rstrip("/")
        self.h = {"X-API-Key": os.environ["PORTAINER_TOKEN"]}
        ep = os.environ.get("PORTAINER_ENDPOINT")
        self.endpoint = int(ep) if ep else http("GET", f"{self.url}/api/endpoints", headers=self.h)[0]["Id"]

    def stacks(self):
        return http("GET", f"{self.url}/api/stacks", headers=self.h) or []

    def create(self, name, compose, env):
        return http("POST", f"{self.url}/api/stacks/create/standalone/string?endpointId={self.endpoint}",
                    {"name": name, "stackFileContent": compose,
                     "env": [{"name": k, "value": v} for k, v in env.items()]}, self.h, timeout=900)

    def delete(self, stack_id):
        http("DELETE", f"{self.url}/api/stacks/{stack_id}?endpointId={self.endpoint}", headers=self.h)

    def delete_volume(self, name):
        try:
            http("DELETE", f"{self.url}/api/endpoints/{self.endpoint}/docker/volumes/{name}", headers=self.h)
            return True
        except SystemExit as e:
            print(f"  volume {name}: {e}")
            return False


class NPM:
    def __init__(self):
        self.url = os.environ["NPM_URL"].rstrip("/")
        tok = http("POST", f"{self.url}/api/tokens",
                   {"identity": os.environ["NPM_EMAIL"], "secret": os.environ["NPM_PASSWORD"]})["token"]
        self.h = {"Authorization": f"Bearer {tok}"}

    def hosts(self):
        return http("GET", f"{self.url}/api/nginx/proxy-hosts", headers=self.h) or []

    def find_cert(self, domain):
        """Reuse a certificate that covers the domain (exact or wildcard), else request a new one."""
        parent = domain.split(".", 1)[1]
        for c in http("GET", f"{self.url}/api/nginx/certificates", headers=self.h) or []:
            names = c.get("domain_names", [])
            if domain in names or f"*.{parent}" in names:
                return c["id"]
        return "new"

    def access_list_id(self, name):
        for al in http("GET", f"{self.url}/api/nginx/access-lists", headers=self.h) or []:
            if al["name"] == name:
                return al["id"]
        raise SystemExit(f"NPM access list '{name}' not found (create it in NPM first)")

    def create(self, domain, forward_host, port=8080, access_list_id=0):
        cert = self.find_cert(domain)
        body = {
            "domain_names": [domain], "forward_scheme": "http", "forward_host": forward_host,
            "forward_port": port, "allow_websocket_upgrade": True, "block_exploits": True,
            "caching_enabled": False, "access_list_id": access_list_id, "certificate_id": cert,
            "ssl_forced": True, "http2_support": True, "hsts_enabled": False,
            "advanced_config": "proxy_read_timeout 3600s;\nproxy_buffering off;",
            "meta": {"letsencrypt_agree": True, "dns_challenge": False}, "locations": [],
        }
        if cert == "new":
            body["meta"]["letsencrypt_email"] = os.environ.get("NPM_LE_EMAIL", os.environ["NPM_EMAIL"])
        return http("POST", f"{self.url}/api/nginx/proxy-hosts", body, self.h, timeout=300)

    def delete(self, host_id):
        http("DELETE", f"{self.url}/api/nginx/proxy-hosts/{host_id}", headers=self.h)


def domain_for(name):
    d = os.environ.get("WORKER_DOMAIN", "kapko.eu")
    return f"{name}.{d}"


def cmd_create(a):
    p = Portainer()
    if any(s["Name"] == a.name for s in p.stacks()):
        raise SystemExit(f"stack {a.name} already exists")
    use_secrets = a.with_secrets or not a.access_list
    if not use_secrets and not os.environ.get("NPM_URL"):
        raise SystemExit("--access-list needs NPM_URL/NPM_EMAIL/NPM_PASSWORD (otherwise the worker would be unprotected)")
    env = {
        "WORKER_NAME": a.name,
        "MCP_TOKEN": secrets.token_hex(32) if use_secrets else "",
        "VNC_PASSWORD": secrets.token_urlsafe(6)[:8] if use_secrets else "",
        "RESOLUTION": a.resolution, "CPUS": str(a.cpus), "MEMORY": a.memory,
        "IMAGE": os.environ.get("WORKER_IMAGE", "ghcr.io/fabian-kapko/ubuntu-gui-worker:latest"),
    }
    print(f"creating stack {a.name} on endpoint {p.endpoint} …")
    st = p.create(a.name, COMPOSE.read_text(), env)
    print(f"  stack id {st['Id']}")
    domain = domain_for(a.name)
    if os.environ.get("NPM_URL"):
        n = NPM()
        if any(domain in h["domain_names"] for h in n.hosts()):
            print(f"  NPM host {domain} already exists, left as is")
        else:
            al = n.access_list_id(a.access_list) if a.access_list else 0
            h = n.create(domain, f"{a.name}-worker-1", access_list_id=al)
            print(f"  NPM proxy host {h['id']} {domain} -> {a.name}-worker-1:8080"
                  + (f" (access list {a.access_list})" if al else ""))
    info = {"name": a.name, "mcp_url": f"https://{domain}/mcp", "desktop_url": f"https://{domain}/",
            "mcp_token": env["MCP_TOKEN"] or None, "vnc_password": env["VNC_PASSWORD"] or None,
            "access_list": a.access_list, "stack_id": st["Id"]}
    out = Path(f"{a.name}.worker.json")
    out.write_text(json.dumps(info, indent=2))
    print(json.dumps(info, indent=2))
    print(f"saved to {out.resolve()} (contains secrets)")


def cmd_list(a):
    p = Portainer()
    rows = [s for s in p.stacks() if any(e.get("name") == "WORKER_NAME" for e in (s.get("Env") or []))]
    for s in rows:
        state = {1: "running", 2: "stopped"}.get(s.get("Status"), s.get("Status"))
        print(f"{s['Id']:>4}  {s['Name']:<24} {state:<8} https://{domain_for(s['Name'])}/mcp")
    if not rows:
        print("no workers")


def cmd_delete(a):
    p = Portainer()
    st = next((s for s in p.stacks() if s["Name"] == a.name), None)
    if not st:
        raise SystemExit(f"no stack {a.name}")
    p.delete(st["Id"])
    print(f"deleted stack {a.name}")
    if not a.keep_volume:
        if p.delete_volume(f"{a.name}_home"):
            print(f"deleted volume {a.name}_home")
    if os.environ.get("NPM_URL"):
        n = NPM()
        for h in n.hosts():
            if domain_for(a.name) in h["domain_names"]:
                n.delete(h["id"])
                print(f"deleted NPM host {h['id']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("name")
    c.add_argument("--resolution", default="1600x900")
    c.add_argument("--cpus", default="2")
    c.add_argument("--memory", default="4g")
    c.add_argument("--access-list", help="existing NPM access list (basic auth) to protect the host; "
                   "then no MCP token / VNC password is set")
    c.add_argument("--with-secrets", action="store_true", help="set token + VNC password even with --access-list")
    sub.add_parser("list")
    d = sub.add_parser("delete")
    d.add_argument("name")
    d.add_argument("--keep-volume", action="store_true")
    a = ap.parse_args()
    {"create": cmd_create, "list": cmd_list, "delete": cmd_delete}[a.cmd](a)


if __name__ == "__main__":
    try:
        main()
    except KeyError as e:
        sys.exit(f"missing environment variable {e}")
