#!/usr/bin/env bash
# Runs gh with the given arguments, trying again when GitHub answers with a
# server error (5xx), a rate limit (429) or not at all. Any other failure is
# final at once. Output reaches stdout only from the attempt that counts, so
# a failed attempt never leaves half a response in a pipe.
#
# Usage: gh-retry.sh api --method DELETE /user/packages/container/NAME
#
# GH_RETRY_ATTEMPTS (default 5) and GH_RETRY_DELAY (seconds, default 5,
# multiplied by the attempt number) tune the retries.
set -u

attempts=${GH_RETRY_ATTEMPTS:-5}
delay=${GH_RETRY_DELAY:-5}
out=$(mktemp)
err=$(mktemp)
trap 'rm -f "${out}" "${err}"' EXIT

is_delete=false
for arg in "$@"; do
  [[ "${arg}" == "DELETE" ]] && is_delete=true
done

rc=0
for ((attempt = 1; attempt <= attempts; attempt++)); do
  rc=0
  gh "$@" > "${out}" 2> "${err}" || rc=$?
  [[ ${rc} -eq 0 ]] && break
  # A DELETE repeated after a server error finds nothing left when the first
  # try went through after all: that is the outcome that was asked for.
  if [[ "${is_delete}" == "true" && ${attempt} -gt 1 ]] && grep -q 'HTTP 404' "${err}"; then
    exit 0
  fi
  # An HTTP status other than 5xx or 429 will not change by asking again.
  if grep -Eq 'HTTP [0-9]{3}' "${err}" && ! grep -Eq 'HTTP (5[0-9]{2}|429)' "${err}"; then
    break
  fi
  [[ ${attempt} -eq ${attempts} ]] && break
  wait=$((delay * attempt))
  echo "::warning::gh $1 failed (attempt ${attempt} of ${attempts}): $(head -n 1 "${err}"); trying again in ${wait}s." >&2
  sleep "${wait}"
done

cat "${out}"
cat "${err}" >&2
exit "${rc}"
