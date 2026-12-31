ARG BUILD_VERSION
ARG BUILD_ARCH

# Multi-arch Alpine base (aarch64/amd64). S6-Overlay, bashio and
# ca-certificates are already provided.
FROM ghcr.io/home-assistant/base:3.24@sha256:79952bf1e1155b2b2480898792a3168a133bc4c094ed5c0bf343fc2a0d06f858

ARG BUILD_VERSION
ARG BUILD_ARCH

# Python standard library only; nftables is the firewall tool (only run when rule enforcement is on).
# apk upgrade: the security fixes Alpine published after the base image was built.
# APK_REFRESH (the build date, set by build-app.yaml) changes this layer's cache key,
# so a rebuild never reuses a cached layer that still holds the old packages.
# tempio (a Go template tool in the base image) is not used by this app.
ARG APK_REFRESH
RUN apk upgrade --no-cache \
    && apk add --no-cache python3 nftables \
    && rm -f /usr/bin/tempio

WORKDIR /app

# /app: the app and the shared ingress panel (webui.py, web/).
# /etc/s6-overlay: the app runs as an s6-overlay service (no legacy CMD).
COPY rootfs/ /
RUN chmod a+x /etc/s6-overlay/s6-rc.d/network-firewall-manager/run /etc/s6-overlay/s6-rc.d/network-firewall-manager/finish \
    && python3 -m compileall -q /app

ENV NETWORK_FIREWALL_MANAGER_VERSION=${BUILD_VERSION} \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    S6_VERBOSITY=1 \
    S6_BEHAVIOUR_IF_STAGE2_FAILS=2 \
    S6_CMD_WAIT_FOR_SERVICES_MAXTIME=0

LABEL \
    io.hass.name="Network Firewall Manager" \
    io.hass.description="Open ports, connections, services and outbound destinations, with opt-in blocking" \
    io.hass.arch="${BUILD_ARCH}" \
    io.hass.type="app" \
    io.hass.version=${BUILD_VERSION} \
    maintainer="nerowentah" \
    org.opencontainers.image.title="Network Firewall Manager" \
    org.opencontainers.image.description="Network port and outbound firewall manager for Home Assistant OS" \
    org.opencontainers.image.vendor="nerowentah" \
    org.opencontainers.image.authors="nerowentah" \
    org.opencontainers.image.licenses="MIT" \
    org.opencontainers.image.url="https://github.com/nerowentah/haos-addons" \
    org.opencontainers.image.source="https://github.com/nerowentah/haos-addons" \
    org.opencontainers.image.documentation="https://github.com/nerowentah/haos-addons/tree/main/network-firewall-manager"
