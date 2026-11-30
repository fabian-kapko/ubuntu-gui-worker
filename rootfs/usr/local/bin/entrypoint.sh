#!/bin/bash
# Prepares secrets, the home volume and the desktop, then hands over to supervisord.
set -euo pipefail

: "${RESOLUTION:=1600x900}"
: "${WORKER_NAME:=$(hostname)}"
export RESOLUTION WORKER_NAME

# Both secrets are optional (recommended when the worker is reachable without another auth layer,
# e.g. an NPM access list with basic auth in front of it).
if [ -z "${MCP_TOKEN:-}" ]; then
  echo "[entrypoint] NOTE: MCP_TOKEN not set, /mcp has no token auth. Protect the worker another way (e.g. NPM access list)."
fi
H=/home/worker
if [ -n "${VNC_PASSWORD:-}" ]; then
  VNC_ARGS="-SecurityTypes VncAuth -rfbauth $H/.vnc/passwd"
else
  VNC_ARGS="-SecurityTypes None"
  echo "[entrypoint] NOTE: VNC_PASSWORD not set, the web desktop has no VNC password."
fi
export VNC_ARGS

# The home dir is a volume: seed it on first start, keep it afterwards.
if [ ! -f "$H/.worker-initialized" ]; then
  cp -rn /etc/skel/. "$H/" 2>/dev/null || true
  mkdir -p "$H/Desktop" "$H/Downloads" "$H/work" "$H/.config"
  touch "$H/.worker-initialized"
fi
mkdir -p "$H/.vnc"
rm -f "$H/.vnc/passwd" "$H/.vnc/password.txt"
if [ -n "${VNC_PASSWORD:-}" ]; then
  echo "$VNC_PASSWORD" | vncpasswd -f > "$H/.vnc/passwd"
  chmod 600 "$H/.vnc/passwd"
fi
chown -R worker:worker "$H"

# Stale X locks from a previous container run on the same volume/host.
rm -f /tmp/.X1-lock /tmp/.X11-unix/X1 /tmp/worker-bus
mkdir -p /tmp/.X11-unix && chmod 1777 /tmp/.X11-unix

# The token goes to the MCP process only, via a 0600 env file.
umask 077
echo "MCP_TOKEN=${MCP_TOKEN:-}" > /run/mcp.env
chown worker:worker /run/mcp.env
umask 022
unset MCP_TOKEN VNC_PASSWORD

exec /usr/bin/supervisord -n -c /etc/supervisor/supervisord.conf
