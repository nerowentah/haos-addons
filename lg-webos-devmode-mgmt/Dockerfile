ARG BUILD_VERSION
ARG BUILD_ARCH

# Multi-arch Alpine base (aarch64/amd64) since docker-base 2026.03.1.
# S6-Overlay, bashio and ca-certificates are already provided.
FROM ghcr.io/home-assistant/base:3.24@sha256:58422480a299b16b6ea376c2167463206d430619ed02b40cd687c8bd6875519e

ARG BUILD_VERSION
ARG BUILD_ARCH

# The base image ships Bash but not always Python; python3 only needs the
# stdlib for this add-on, so no pip packages are required.
# apk upgrade: the security fixes Alpine published after the base image was built.
# APK_REFRESH (the build date, set by build-app.yaml) changes this layer's cache key,
# so a rebuild never reuses a cached layer that still holds the old packages.
# tempio (a Go template tool in the base image) is not used by this app.
# openssh-client: reads the session token from the TV (what ares-novacom does).
ARG APK_REFRESH
RUN apk upgrade --no-cache \
    && apk add --no-cache \
        python3 \
        openssh-client-default \
    && rm -f /usr/bin/tempio

WORKDIR /app

# /app: the app and the shared ingress panel (webui.py, web/).
# /etc/s6-overlay: the app runs as an s6-overlay service (no legacy CMD).
COPY rootfs/ /
RUN chmod a+x /etc/s6-overlay/s6-rc.d/lg-webos-devmode-mgmt/run /etc/s6-overlay/s6-rc.d/lg-webos-devmode-mgmt/finish /app/askpass.sh \
    && python3 -m compileall -q /app

ENV LG_RENEW_VERSION=${BUILD_VERSION} \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    S6_VERBOSITY=1 \
    S6_BEHAVIOUR_IF_STAGE2_FAILS=2 \
    S6_CMD_WAIT_FOR_SERVICES_MAXTIME=0

LABEL \
    io.hass.name="LG webOS DevMode Mgmt" \
    io.hass.description="Periodically renews LG webOS Developer Mode sessions via the LG Developer API" \
    io.hass.arch="${BUILD_ARCH}" \
    io.hass.type="app" \
    io.hass.version=${BUILD_VERSION} \
    maintainer="nerowentah"
