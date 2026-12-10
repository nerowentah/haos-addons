#!/usr/bin/env bash
# Works out which apps a run has to act on and writes `changed` (true/false)
# and `changed_apps` (a JSON list) to $GITHUB_OUTPUT. Used by builder-jobs.yaml
# (what to build and publish) and code-quality.yml (which app configs to lint).
#
# Environment:
#   APPS        space-separated app folders (find-addons output)
#   EVENT_NAME  github.event_name
#   BEFORE      github.event.before (push only)
#   REF         github.ref
#   MONITORED   space-separated paths inside an app folder that count as a
#               change (a file, or a folder prefix); empty: any file of the app
#   ALL_IF      extended regex; a changed path matching it selects every app;
#               empty: nothing does
#
# The base the diff is taken from:
#   pull_request                  HEAD^1 (HEAD is the merge commit)
#   workflow_dispatch off main    merge-base with origin/main (the PR queue)
#   anything else                 BEFORE (push: the previous tip)
# When no base is known (schedule, dispatch on main, a first or forced push)
# every app is selected. Needs a full-history checkout.
set -euo pipefail

base=""
if [[ "${EVENT_NAME}" == "pull_request" ]]; then
  base="HEAD^1"
elif [[ "${EVENT_NAME}" == "workflow_dispatch" && "${REF}" != "refs/heads/main" ]]; then
  base=$(git merge-base origin/main HEAD 2>/dev/null || true)
elif [[ "${EVENT_NAME}" == "push" ]]; then
  base="${BEFORE:-}"
fi

known=false
changed_files=()
if [[ -n "${base}" ]] && git cat-file -e "${base}^{commit}" 2>/dev/null; then
  known=true
  mapfile -t changed_files < <(git diff --name-only "${base}" HEAD)
fi

# shellcheck disable=SC2206 # APPS is a space-separated list
app_list=(${APPS})
selected=()
if [[ "${known}" != true ]]; then
  echo "Changed files: unknown, selecting every app"
  selected=("${app_list[@]}")
else
  echo "Changed files (${#changed_files[@]}):"
  printf '  %s\n' "${changed_files[@]}"
  all=false
  if [[ -n "${ALL_IF:-}" ]]; then
    for path in "${changed_files[@]}"; do
      if [[ "${path}" =~ ${ALL_IF} ]]; then
        echo "${path} selects every app"
        all=true
        break
      fi
    done
  fi
  if [[ "${all}" == true ]]; then
    selected=("${app_list[@]}")
  else
    # shellcheck disable=SC2206 # MONITORED is a space-separated list
    monitored=(${MONITORED:-})
    for app in "${app_list[@]}"; do
      for path in "${changed_files[@]}"; do
        [[ "${path}" == "${app}/"* ]] || continue
        hit=false
        if [[ ${#monitored[@]} -eq 0 ]]; then
          hit=true
        else
          rel=${path#"${app}/"}
          for item in "${monitored[@]}"; do
            if [[ "${rel}" == "${item}" || "${rel}" == "${item}/"* ]]; then
              hit=true
              break
            fi
          done
        fi
        if [[ "${hit}" == true ]]; then
          selected+=("${app}")
          break
        fi
      done
    done
  fi
fi

echo "Selected apps: ${selected[*]:-(none)}"
if [[ ${#selected[@]} -gt 0 ]]; then
  echo "changed=true" >> "${GITHUB_OUTPUT}"
  echo "changed_apps=$(jq -nc '$ARGS.positional' --args "${selected[@]}")" >> "${GITHUB_OUTPUT}"
else
  echo "changed=false" >> "${GITHUB_OUTPUT}"
  echo "changed_apps=[]" >> "${GITHUB_OUTPUT}"
fi
