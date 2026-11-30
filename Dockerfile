# syntax=docker/dockerfile:1
# Ubuntu GUI worker: XFCE desktop + noVNC + Google Chrome + MCP server.
# One container = one worker. See README.md.
FROM ubuntu:24.04

ARG DEBIAN_FRONTEND=noninteractive
# Set to "none" to skip Chrome (e.g. for an offline test build).
ARG BROWSER=chrome

ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    TZ=Europe/Bratislava \
    DISPLAY=:1 \
    WORKER_USER=worker \
    HOME=/home/worker

# Desktop, VNC, noVNC, X tooling, accessibility, reverse proxy, supervisor.
RUN apt-get update && apt-get install -y --no-install-recommends \
        xfce4 xfce4-terminal xfce4-taskmanager mousepad thunar ristretto \
        dbus-x11 at-spi2-core gir1.2-atspi-2.0 python3-gi python3-pyatspi \
        tigervnc-standalone-server tigervnc-tools novnc websockify \
        xdotool wmctrl xclip x11-utils x11-xserver-utils xauth \
        nginx supervisor sudo ca-certificates curl wget gnupg \
        unzip zip p7zip-full jq git file less nano procps psmisc iproute2 \
        python3 python3-venv python3-pip tzdata \
        fonts-dejavu fonts-liberation fonts-noto-color-emoji \
        libnss3 libgbm1 libasound2t64 libatomic1 \
    && apt-get purge -y xfce4-screensaver light-locker xscreensaver 2>/dev/null || true \
    && rm -rf /var/lib/apt/lists/*

# Google Chrome (real Chrome, like on the Windows harness). Chromium on 24.04 is a snap and does not run in Docker.
RUN if [ "$BROWSER" = "chrome" ]; then \
        curl -fsSL -o /tmp/chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb \
        && apt-get update && apt-get install -y --no-install-recommends /tmp/chrome.deb \
        && rm -rf /tmp/chrome.deb /var/lib/apt/lists/*; \
    fi

# Non-root desktop user with passwordless sudo (the agent may install packages).
RUN userdel -r ubuntu 2>/dev/null || true \
    && useradd -m -u 1000 -s /bin/bash worker \
    && echo 'worker ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/worker && chmod 440 /etc/sudoers.d/worker

# MCP server in its own venv.
COPY mcp_server/requirements.txt /opt/mcp/requirements.txt
# Optional build secret "extra_ca" = CA bundle for builds behind a TLS-intercepting proxy.
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export PIP_CERT=/run/secrets/extra_ca; fi \
    && python3 -m venv --system-site-packages /opt/mcp/venv \
    && /opt/mcp/venv/bin/pip install --no-cache-dir -r /opt/mcp/requirements.txt
COPY mcp_server/ /opt/mcp/app/

COPY rootfs/ /
RUN chmod +x /usr/local/bin/*.sh /usr/local/bin/chrome \
    && rm -f /etc/nginx/sites-enabled/default

# 8080 = nginx: /mcp -> MCP server, / -> noVNC (web desktop)
EXPOSE 8080
VOLUME ["/home/worker"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD curl -fs http://127.0.0.1:8080/healthz || exit 1

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
