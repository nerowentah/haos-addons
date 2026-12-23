#!/usr/bin/env bash
# The test legs of code-quality.yml (shared-ci's test-matrix). Each leg runs as its
# own GitHub-hosted job, in parallel; run one locally from the repository root:
#
#   bash .github/scripts/ci-tests.sh <layout|mypy|ruff|unittest>
#
#   layout    the app schemas, the shared/ copies, and the s6 service registration
#   mypy      shared/, tools/ and every app's rootfs/app and tests
#   ruff      lint and format check
#   unittest  every folder's tests/
set -euo pipefail

# The app folders: those with a config.yaml.
apps() {
    local dir
    for dir in */; do
        [ -f "${dir%/}/config.yaml" ] && echo "${dir%/}"
    done
    return 0
}

layout() {
    python .github/scripts/check_schema.py
    python tools/sync_shared.py --check
    # s6 layout: services register in the user bundle, never the deprecated s6-rc.d/user.
    # No pipe into grep -q: with pipefail, git failing on the closed pipe hid a match.
    if [ -n "$(git ls-files -- '*/rootfs/etc/s6-overlay/s6-rc.d/user/*')" ]; then
        echo "::error::Register services in rootfs/etc/s6-overlay/user-bundles.d/user/contents.d/, not s6-rc.d/user/"
        exit 1
    fi
    local app
    for app in $(apps); do
        if [ ! -f "$app/rootfs/etc/s6-overlay/user-bundles.d/user/contents.d/$app" ]; then
            echo "::error::$app does not register its service in rootfs/etc/s6-overlay/user-bundles.d/user/contents.d/"
            exit 1
        fi
    done
}

typecheck() {
    MYPYPATH=shared/app:shared/tests/stubs:tools mypy shared/app shared/tests tools
    local app
    for app in $(apps); do
        echo "::group::mypy $app"
        MYPYPATH="$app/rootfs/app" mypy "$app/rootfs/app" "$app/tests"
        echo "::endgroup::"
    done
}

unittests() {
    local dir
    for dir in */; do
        [ -d "${dir%/}/tests" ] || continue
        echo "::group::tests ${dir%/}"
        python -m unittest discover -s "${dir%/}/tests"
        echo "::endgroup::"
    done
}

case "${1:-}" in
    layout) layout ;;
    mypy) typecheck ;;
    ruff) ruff check . && ruff format --check . ;;
    unittest) unittests ;;
    *)
        echo "usage: $0 <layout|mypy|ruff|unittest>" >&2
        exit 2
        ;;
esac
