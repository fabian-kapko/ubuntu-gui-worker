#!/bin/bash
# Prepares secrets, the home volume and the desktop, then hands over to supervisord.
set -euo pipefail

: "${RESOLUTION:=1600x900}"
: "${WORKER_NAME:=$(hostname)}"
export RESOLUTION WORKER_NAME

if [ -z "${MCP_TOKEN:-}" ]; then
  if [ "${MCP_ALLOW_NOAUTH:-0}" = "1" ]; then
    echo "[entrypoint] WARNING: MCP_TOKEN empty and MCP_ALLOW_NOAUTH=1, MCP is UNAUTHENTICATED"
  else
    echo "[entrypoint] ERROR: set MCP_TOKEN (e.g. openssl rand -hex 32) or MCP_ALLOW_NOAUTH=1" >&2
    exit 1
  fi
fi
H=/home/worker
PWFILE="$H/.vnc/password.txt"
if [ -z "${VNC_PASSWORD:-}" ]; then
  # No password given: reuse the one generated on first start (kept in the home volume).
  if [ -s "$PWFILE" ]; then
    VNC_PASSWORD=$(cat "$PWFILE")
  else
    VNC_PASSWORD=$(head -c 32 /dev/urandom | base64 | tr -dc 'a-zA-Z0-9' | head -c 8)
    echo "[entrypoint] VNC_PASSWORD not set, generated one (saved in ~/.vnc/password.txt): ${VNC_PASSWORD}"
  fi
fi
# The home dir is a volume: seed it on first start, keep it afterwards.
if [ ! -f "$H/.worker-initialized" ]; then
  cp -rn /etc/skel/. "$H/" 2>/dev/null || true
  mkdir -p "$H/Desktop" "$H/Downloads" "$H/work" "$H/.config"
  touch "$H/.worker-initialized"
fi
mkdir -p "$H/.vnc"
echo "$VNC_PASSWORD" | vncpasswd -f > "$H/.vnc/passwd"
printf '%s' "$VNC_PASSWORD" > "$PWFILE"
chmod 600 "$H/.vnc/passwd" "$PWFILE"
chown -R worker:worker "$H"

# Stale X locks from a previous container run on the same volume/host.
rm -f /tmp/.X1-lock /tmp/.X11-unix/X1 /tmp/worker-bus
mkdir -p /tmp/.X11-unix && chmod 1777 /tmp/.X11-unix

# Secrets go to the MCP process only, via a root-readable env file.
umask 077
{
  echo "MCP_TOKEN=${MCP_TOKEN:-}"
  echo "MCP_ALLOW_NOAUTH=${MCP_ALLOW_NOAUTH:-0}"
} > /run/mcp.env
chown worker:worker /run/mcp.env
umask 022
unset MCP_TOKEN VNC_PASSWORD

exec /usr/bin/supervisord -n -c /etc/supervisor/supervisord.conf
