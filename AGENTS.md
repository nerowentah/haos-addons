# Guidance for AI coding agents

This **public** repository is a Home Assistant OS app store (add-ons). Each top-level app folder builds one
container image that users install from Home Assistant. Anyone can read this file and every commit: never add
host names, IP addresses, tokens, account details or personal data.

## Read first

1. [`README.md`](README.md): the sections "What every app has in common", "Repository layout" and "Development".
2. [`SECURITY.md`](SECURITY.md): what the apps are trusted with.
3. To change an app, follow [`.claude/skills/app-change/SKILL.md`](.claude/skills/app-change/SKILL.md). Claude
   Code loads it as a skill; other agents should read it as a checklist.

## Layout

- `<app>/`: one folder per app, exactly one level below the root. Each contains:
  - `config.yaml`: version, slug, image, options and schema;
  - `Dockerfile`;
  - `DOCS.md`, shown in Home Assistant;
  - `README.md` and `CHANGELOG.md`;
  - `translations/en.yaml`, the option names and descriptions;
  - `rootfs/app/`, the Python code and the panel;
  - `rootfs/etc/s6-overlay/`, the service;
  - `tests/`.
- `shared/app/`: the one place to edit the modules every app ships a copy of (panel, store, Supervisor client,
  safety helpers). `shared/tests/` tests them. `tools/sync_shared.py` writes the copies.
- `.github/scripts/`: CI helpers. `check_schema.py` validates app schemas; `changed-apps.sh` decides which apps a
  run builds.
- `.github/workflows/shared-*.yml`: generated copies of the shared CI platform (see their
  `GENERATED - DO NOT EDIT` header).

## Toolchain

- Python and Ruff settings: `pyproject.toml`. Each app runs on the Home Assistant base image named in its
  `Dockerfile`, pinned by digest.
- Dev tools and test libraries: `pip install -r requirements-dev.txt`.
- Git hooks: `git config core.hooksPath .githooks`, once per clone.

## Checks

The hooks are the source of truth: `.githooks/checks.mjs`, run by `.githooks/run.mjs`.

- **Pre-commit**, in order. The checks run in a temporary export of the staged files, so an edit you did not stage
  is not checked and cannot make a check pass:
  1. the installed `ruff` and `codespell` are the versions pinned in `requirements-dev.txt`
  2. `ruff check .`, when a Python or Markdown file or `pyproject.toml` changes
  3. `ruff format --check .`, for the same files
  4. `codespell --config .github/linters/.codespellrc`, on the staged files
  5. `python -B tools/sync_shared.py --check`, when `shared/` or an app's `rootfs/app/` changes
  6. `python -B .github/scripts/check_schema.py`, when a `config.yaml` or translation changes
  7. `python -B -m unittest discover -s <app>/tests` for each touched app. A change under `shared/` or `tools/`
     runs every app's tests and `shared/tests`.
- **Pre-push**: the installed mypy is the pinned version, then mypy for `shared/app`, `shared/tests` and `tools`,
  then for each app, with `MYPYPATH` set to that app's `rootfs/app`. `node .githooks/run.mjs pre-push` runs the same set by hand.
- Run checks one at a time, in order, and stop at the first failure. Never `git commit --no-verify`, and never set
  `HOOKS_ALLOW_MISSING=1` to get past a real failure. It is only for a tool that is not installed, and you must
  say which check you skipped.
- CI:
  - `code-quality.yml` runs the shared CI (secrets scan, spelling, Markdown), plus each changed app's config
    and four parallel test legs (`test-matrix`, in `.github/scripts/ci-tests.sh`): the schemas, shared copies and
    s6 layout; mypy; ruff; the tests. Run a leg locally with `bash .github/scripts/ci-tests.sh <leg>`.
  - `builder.yml` builds each changed app for aarch64 and amd64.
  - `codeql.yml` runs static analysis.
  - Required to merge: `shared-ci / lint`, `secrets-scan`, `gap-linting` and `test-result`, plus
    `builder / Initialize builds` and `builder / Image builds`. CodeQL and the app config linter are not required.
    `.github/rulesets/branch-main.json` is a copy of the live ruleset: change both.
  - `red-run-audit.yml` runs weekly. It lists failed runs nobody explained, and fails when an app's `config.yaml`
    version has no public image (`.github/scripts/check-images.sh`).

## Git and pull requests

- Use Conventional Commits, with the app folders as the scope, for example
  `feat(grocery-price-tracker): ...` or `fix(ssl-cert-manager,cloudflare-tunnel): ...`. `.githooks/commit-msg`
  enforces the format.
- Branch from `main` and open a PR to `main`. Never push to `main`.
- A PR that touches any Markdown file lints every `.md` in the repository, so keep all Markdown lint-clean.
- PR queue: only the oldest queued PR (owner-authored, or with auto-merge armed) that is up to date with `main` gets
  a CI run. The queue brings PRs up to date one at a time.
  - Nudge the queue with `gh workflow run pr-auto-update.yml`.
  - A green PR that nobody merges blocks every newer PR.
  - After the queue updates a branch, do not approve the held `action_required` run.

## Rules

- **Versions**: an app whose `config.yaml`, `Dockerfile` or `rootfs/` changes gets a version bump in
  `config.yaml` and a `CHANGELOG.md` entry, in the same PR. A merge to `main` publishes, signs and tags every
  changed app with its version, so a skipped bump republishes a version users already have.
- **Shared copies**: do not edit an app's copy of a shared module. Edit `shared/app/`, then run
  `python tools/sync_shared.py`.
- **Identity**: do not change an app's `slug` or `image` after release. Home Assistant would treat the result as
  a new app.
- **s6**: do not create `s6-rc.d/user`. Register a service with an empty file under
  `rootfs/etc/s6-overlay/user-bundles.d/user/contents.d/`.
- **Generated workflows**: do not edit `.github/workflows/shared-*.yml`. They are regenerated from the platform.
- **Secrets in logs**: do not log or display passwords, tokens or account-specific URLs. Use the shared
  `redact.py`.
- **Dependencies**: do not add a Python package, Alpine package, base image or GitHub Action without asking.
  Actions are pinned to a commit and base images to a digest. Dependabot's base image PRs are never auto-merged:
  add the version bumps and changelog entries to the PR first.
- **Build scope**: do not widen it. CI builds only changed apps (`changed-apps.sh`). Only edits to
  `builder-jobs.yml` or `build-app.yml` test-build every app, and those builds never publish.
- **Public repository**: no self-hosted runners. CI on a fork PR from an outside contributor waits for approval.
- **ghcr retention** (`cleanup-packages.yml`): keep the newest releases together with everything they reference
  (platform and attestation manifests, cosign signatures), as read from the registry. Never prune by age.

## Gotchas

- Run mypy by hand with the hook's `MYPYPATH`, or imports between an app's modules fail. The pre-push hook sets
  it.
- Tests import the app code from `<app>/rootfs/app/`, and some need `paho-mqtt`, `websocket-client` or
  `cryptography`. `requirements-dev.txt` installs all three.
- `gh api` from Git Bash: write the path with no leading slash (`gh api repos/...`).
- Windows `jq` writes CRLF, so pipe its output through `tr -d '\r'` before you compare it.

## Before you finish

- [ ] The hooks' checks for what you touched pass, run one at a time.
- [ ] Every app with an image change has a version bump and a `CHANGELOG.md` entry.
- [ ] `DOCS.md` and `translations/en.yaml` match any option you added, renamed or removed.
- [ ] Your final message says what you changed and what you could not verify.

## When to stop and ask

- A new app, a removed app, or a change to `slug`, `image`, `arch`, ingress, or the API and privilege settings in
  `config.yaml`.
- A new dependency, secret, or external service.
- Deleting ghcr packages, re-running publishing, or changing signing.
- Deleting files you did not create.
