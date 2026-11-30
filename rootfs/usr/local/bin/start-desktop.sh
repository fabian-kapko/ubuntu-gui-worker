#!/bin/bash
# XFCE session on display :1 (Xvnc is started by supervisord).
for i in $(seq 1 50); do xdpyinfo >/dev/null 2>&1 && break; sleep 0.2; done
xset s off -dpms 2>/dev/null || true
exec startxfce4
