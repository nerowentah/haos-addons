#!/usr/bin/env bash
# Fails when the version in an app's config.yaml has no public image for both
# amd64 and aarch64. Asks ghcr.io anonymously, as Home Assistant does. Used by
# red-run-audit.yml; run it locally from the repository root. Needs curl and jq.
#
# Environment:
#   WAITS  seconds to wait before each round (default "0 60 120 240": the later
#          rounds cover a publish in progress)
set -euo pipefail

accept='application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json'

field() { # <key> <config.yaml>
  sed -nE "s/^$1:[[:space:]]*\"?([^\"[:space:]]+)\"?.*/\1/p" "$2" | head -n 1
}

published() { # <image> <version>
  local repo=${1#ghcr.io/} token
  token=$(curl -fsS --max-time 20 "https://ghcr.io/token?service=ghcr.io&scope=repository:${repo}:pull" |
    jq -r '.token // empty' | tr -d '\r') || return 1
  curl -fsS --max-time 20 -H "Authorization: Bearer ${token}" -H "Accept: ${accept}" \
    "https://ghcr.io/v2/${repo}/manifests/$2" |
    jq -e '[.manifests[]?.platform | "\(.os)/\(.architecture)"]
      | index("linux/amd64") != null and index("linux/arm64") != null' > /dev/null
}

pending=(*/config.yaml)
read -r -a waits <<< "${WAITS:-0 60 120 240}"
for wait in "${waits[@]}"; do
  sleep "${wait}"
  missing=()
  for config in "${pending[@]}"; do
    image=$(field image "${config}")
    version=$(field version "${config}")
    if [[ -n "${image}" && -n "${version}" ]] && published "${image}" "${version}"; then
      echo "ok ${image}:${version}"
    else
      missing+=("${config}")
    fi
  done
  [[ ${#missing[@]} -eq 0 ]] && exit 0
  pending=("${missing[@]}")
done
for config in "${pending[@]}"; do
  echo "::error file=${config}::No public amd64 and arm64 image for $(field image "${config}"):$(field version "${config}")"
done
exit 1
