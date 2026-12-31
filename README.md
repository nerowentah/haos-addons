# HAOS Apps by nerowentah

Home Assistant OS apps (formerly called add-ons) covering:

- LG webOS Developer Mode management
- Malaysian utility checkers
- a manager for your Companion app devices
- an API key (long-lived access token) reviewer
- a Cloudflare Tunnel connector
- a TLS certificate manager (Let's Encrypt, Cloudflare Origin CA, your own CA)
- a storage optimizer (where the disk space went, and a safe clean-up)
- a network firewall manager (open ports, connections, services, outbound destinations, opt-in blocking)

## Add this repository

[![Add repository](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fnerowentah%2Fhaos-addons)

Or add it by hand: go to **Settings → Apps → App store**, open **⋮ → Repositories** and add:

```text
https://github.com/nerowentah/haos-addons
```

## Apps

| | App | Version | Arch | What it does |
| --- | --- | --- | --- | --- |
| <img src="tnb-usage-checker/icon.png" width="32" alt=""> | [TNB Usage Checker](tnb-usage-checker/) | 0.5.11 | aarch64, amd64 | Imports myTNB usage and cost into the Energy dashboard and estimates your TNB bill live, for multiple accounts under one myTNB login. |
| <img src="lg-webos-devmode-mgmt/icon.png" width="32" alt=""> | [LG webOS DevMode Mgmt](lg-webos-devmode-mgmt/) | 1.13.4 | aarch64, amd64 | Renews LG webOS Developer Mode sessions on a schedule so they never expire. |
| <img src="mobile-device-manager/icon.png" width="32" alt=""> | [Mobile Device Manager](mobile-device-manager/) | 0.1.16 | aarch64, amd64 | Lists your Companion app devices with last seen, battery and every automation, script and notify call that uses them. Flags stale and duplicate devices and removes them safely. |
| <img src="ranhill-saj-bill-checker/icon.png" width="32" alt=""> | [Ranhill SAJ Bill Checker](ranhill-saj-bill-checker/) | 0.2.14 | aarch64, amd64 | Shows the amount due on your Ranhill SAJ (Johor) water accounts, read from the public Quick Payment page with no login. |
| <img src="token-manager/icon.png" width="32" alt=""> | [Token Manager](token-manager/) | 0.3.0 | aarch64, amd64 | Lists every user's long-lived access tokens (API keys) with description, owner, last used and IP. Flags unused, vague, expired, deactivated-owner and admin keys, and lets you approve, mark suspicious and annotate each one. Can revoke tokens (opt-in) and clean up stale login sessions. |
| <img src="cloudflare-tunnel/icon.png" width="32" alt=""> | [Cloudflare Tunnel](cloudflare-tunnel/) | 0.5.3 | aarch64, amd64 | Puts Home Assistant on the Internet through a Cloudflare Tunnel with no open ports: sign in to Cloudflare from the panel and it creates the tunnel, DNS record and proxy settings (or use a Zero Trust token), then keeps the connector watched with failure notifications. With SSL Cert Manager it checks Home Assistant's certificate and rolls back a change that breaks the tunnel. |
| <img src="ssl-cert-manager/icon.png" width="32" alt=""> | [SSL Cert Manager](ssl-cert-manager/) | 0.1.10 | aarch64, amd64 | Gets, imports and renews TLS certificates (Let's Encrypt and Cloudflare Origin via your Cloudflare account, your own certificates and CA), publishes them to `/ssl`, adds an optional HTTPS proxy for secure local access and lets Cloudflare Tunnel check Home Assistant's certificate. |
| <img src="storage-optimizer/icon.png" width="32" alt=""> | [HA Storage Optimizer](storage-optimizer/) | 0.1.4 | aarch64, amd64 | Shows where the disk space went (per area, app and folder, with a 30-day chart of free space) and frees it safely: recorder purge and repack, old local backups, and Home Assistant's log and cache files. Nothing is cleaned automatically unless you switch it on. |
| <img src="grocery-price-tracker/icon.png" width="32" alt=""> | [Grocery Price Tracker](grocery-price-tracker/) | 0.9.4 | aarch64, amd64 | Compares grocery prices across Lotus's, Village Grocer, Jaya Grocer, AEON, FairPrice, Cold Storage, The Meat Club and Venus Beauty, and shows the cheapest store to buy from, in RM and S$ with a daily exchange rate. A tracking list, product URLs with validity checks and a home inventory, all with add, edit and delete, kept in a local SQLite database. |

| <img src="network-firewall-manager/icon.png" width="32" alt=""> | [Network Firewall Manager](network-firewall-manager/) | 0.1.0 | aarch64, amd64 | Lists the ports the Home Assistant OS host listens on, the open connections, the services that own them and every outbound destination. Optionally blocks a port or an outbound address, with an automatic rollback so a mistake cannot lock you out. Look-only unless you switch rule enforcement on. |

**Planned:** TM Unifi Bill Checker.

Each app folder contains:

- a short `README.md` (the store's Info tab)
- a full `DOCS.md` (the app's Documentation tab)
- a `CHANGELOG.md`

## What every app has in common

- **A sidebar panel** opened through ingress. It follows your Home Assistant theme, including dark mode, and works on phones. Panels can link straight to the Home Assistant page you need to edit.
- **Switches that apply immediately.** They are saved to the app options. Edits made in the Configuration tab are picked up within about 30 seconds, with no restart.
- **No crash loops.** Invalid options start a setup page in the panel that names the problem. The app starts by itself once the options are fixed.
- **Runs as an s6-overlay service** (`rootfs/etc/s6-overlay/s6-rc.d/<app>/`), registered in the `user` bundle at `rootfs/etc/s6-overlay/user-bundles.d/user/contents.d/<app>`, with quiet s6 logging.
- **Notifications** when something needs attention — a failed sync or renewal, a new API key, an unpaid bill, a stale device — go to the Companion apps linked to your Home Assistant. Phones are found automatically, and each has its own switch in the panel.
- **A `log_level` option** in every app (`trace`, `debug`, `info`, `notice`, `warning`, `error` or `fatal`), applied without a restart.
- **`!secret` support** for passwords, tokens and other sensitive options.
- **Privacy.** Passwords, tokens and account-specific URLs are never logged and never shown in the panel.

## Repository layout

```text
repository.yaml            store metadata
tnb-usage-checker/         one folder per app: config.yaml, Dockerfile, docs, icons, translations,
                           tests, and rootfs/app/ (code + panel) + rootfs/etc/s6-overlay/
                           (the s6 service and its user-bundle registration)
lg-webos-devmode-mgmt/
mobile-device-manager/
ranhill-saj-bill-checker/
token-manager/
cloudflare-tunnel/
ssl-cert-manager/
storage-optimizer/
grocery-price-tracker/
network-firewall-manager/
shared/app/                the modules every app ships a copy of (panel, store, Supervisor client,
                           safe file/HTTP helpers); shared/tests/ tests them
tools/sync_shared.py       copies shared/app/ into the apps (--check: fail when a copy differs)
.github/workflows/         builder.yml + builder-jobs.yml (finds changed apps), build-app.yml (builds, signs,
                           verifies one app),
                           code-quality.yml (shared CI from nerowentah/scripts: secrets scan, spelling and
                           markdown, plus app config, shared copies in sync, mypy, ruff, tests, s6 layout),
                           pr-auto-update.yml (serial PR queue: one PR brought up to date and tested at a time),
                           retry-signing.yml (re-runs builds that failed only because Sigstore was down),
                           cleanup-packages.yml (deletes ghcr packages no app uses anymore,
                           and keeps only the newest 3 releases),
                           codeql.yml (static analysis of the Python, the panel script and the workflows),
                           scan-images.yml (Trivy scan of the published images, weekly and of each app as it is published),
                           red-run-audit.yml (weekly: unexplained failed runs, and app versions without an image)
.github/dependabot.yml     weekly updates for actions, base images and CI tools
requirements-dev.txt       pinned CI tools and test libraries (pip install -r requirements-dev.txt)
SECURITY.md                what the apps are trusted with, and how to report a problem
pyproject.toml             ruff settings for every app
```

- **Naming:** folder names are descriptive kebab-case, usually brand or product first (`<brand>-<product>`), for example `tnb-usage-checker` or `cloudflare-tunnel`.
  - The store name matches the folder name.
  - The `slug` and `image` never change after release, because changing them would make Home Assistant treat the app as new.
- **Folder depth:** keep apps exactly one level below the root. The CI app finder only looks two levels deep.
- **Shared modules:** the panel (`webui.py`, `web/`), `store.py`, `supervisor.py`, `apphost.py` (live options and phone switches) and the safety helpers (`safefile.py`, `safehttp.py`, `redact.py`, `jsonval.py`) live in `shared/app/`. Every app ships a copy, because each image is built from its own folder only. Edit the file in `shared/app/`, then run `python tools/sync_shared.py`; CI fails when a copy differs (`python tools/sync_shared.py --check`).

## Development

```bash
ruff check . && ruff format --check .
python -m unittest discover -s tnb-usage-checker/tests        # needs paho-mqtt and websocket-client
python -m unittest discover -s lg-webos-devmode-mgmt/tests
python -m unittest discover -s mobile-device-manager/tests    # needs websocket-client
python -m unittest discover -s ranhill-saj-bill-checker/tests # needs paho-mqtt
python -m unittest discover -s token-manager/tests
python -m unittest discover -s cloudflare-tunnel/tests
python -m unittest discover -s ssl-cert-manager/tests         # needs cryptography
python -m unittest discover -s storage-optimizer/tests
python -m unittest discover -s grocery-price-tracker/tests
python -m unittest discover -s network-firewall-manager/tests
```

**s6 layout:** keep the service in `rootfs/etc/s6-overlay/s6-rc.d/<app>/` and register it with an empty file at `rootfs/etc/s6-overlay/user-bundles.d/user/contents.d/<app>`. Never create `s6-rc.d/user`; s6-overlay warns about it at startup.

**Pull requests:** CI lints the config of every changed app, runs ruff and every app's tests, checks the s6 layout, runs CodeQL, and builds every changed app for aarch64 and amd64. Every GitHub Action is pinned to a commit and the base image to a digest; Dependabot proposes the updates. A PR can merge only when the linters, the tests and the image builds have passed.

**Merges to `main`:**

- CI pushes the images to `ghcr.io/nerowentah/<arch>-<image>` and publishes a multi-arch manifest, tagged with the version and `latest`.
- Every image and manifest is **signed with Sigstore cosign**, keyless through GitHub OIDC. The workflow then **verifies the signature** before it finishes.
- If Sigstore is down, `retry-signing.yml` waits for it to recover and re-runs the failed jobs. Images are never published unsigned.
- `cleanup-packages.yml` tidies ghcr: every week (or manually, dry run by default) it deletes packages that no app in this repository uses anymore, and keeps only the newest 3 releases of each live package (`latest` plus the two before it; `keep-releases` changes the count on a manual run). Everything a kept release needs — its platform and attestation manifests and its cosign `sha256-*` signature — is read from the registry and kept; every other version is deleted (restorable for 30 days).

**Releasing a change:**

1. Bump `version` in the app's `config.yaml` and add a `CHANGELOG.md` entry.
2. Home Assistant offers the update once the new image is published.

**Checking an image signature yourself:**

```bash
cosign verify ghcr.io/nerowentah/power-tnb:0.5.1 \
  --certificate-identity-regexp '^https://github.com/nerowentah/haos-addons/' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

## Disclaimer

- These are community projects. They are not affiliated with LG Electronics, Tenaga Nasional Berhad, TM, Ranhill SAJ or Cloudflare.
- The myTNB portal has no public API. TNB Usage Checker uses it unofficially, so it may break if TNB changes its website.
- Ranhill SAJ Bill Checker reads the public Quick Payment page unofficially, so it may break if Ranhill SAJ changes its website.
- Cloudflare Tunnel wraps Cloudflare's open-source `cloudflared` connector, pinned and verified at build time, but Cloudflare's edge behavior can change.
- Token Manager only reads Home Assistant's auth store until you switch on **Allow revoking**; then it edits the store (with a backup) to remove the tokens you choose, and only while Home Assistant is stopped.
- HA Storage Optimizer deletes only what you select or switch on. Deleted backups and cleaned files cannot be restored.

## License

MIT. See [LICENSE](LICENSE).

## Git hooks

Commits are checked locally by `pre-commit`, `commit-msg` and `pre-push` hooks; enable them once per clone with `git config core.hooksPath .githooks`.
The checks are listed in [`.githooks/checks.mjs`](.githooks/checks.mjs). A missing tool fails the hook;
set `HOOKS_ALLOW_MISSING=1` to skip it, or use `--no-verify` to bypass the hooks once.
