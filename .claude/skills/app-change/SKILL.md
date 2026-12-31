---
name: app-change
description: Checklist for changing a Home Assistant app in this repository (its code, options, Dockerfile or a shared module). Covers which apps are affected, the version bump, CHANGELOG, DOCS and translations, the shared-copy sync, and the checks to run.
---

# Change an app

Read `AGENTS.md` first. This checklist covers one change to one or more apps.

## 1. Find the affected apps

- **A change inside `<app>/`** affects that app.
- **A change under `shared/app/`** affects every app that receives the file:
  1. Edit `shared/app/`.
  2. Run `python tools/sync_shared.py`.
  3. Run `git status`. Each app folder with a changed copy is affected.

  Never edit an app's copy directly.
- An app needs a new image, and therefore a version bump, when its `config.yaml`, `Dockerfile` or anything under
  `rootfs/` changes. Changes that touch only `DOCS.md`, `README.md`, `CHANGELOG.md` or `translations/` need no
  bump.

## 2. Options (when you add, rename or remove one)

Keep these in step:

1. In `config.yaml`, update `options` (the default) and `schema`. The schema uses Supervisor syntax:
   `int(1,168)`, `password?`, `match(...)`, and so on.
2. In `translations/en.yaml`, update the option's `name` and `description`.
3. In `DOCS.md`, update the options section.
4. Update the code that reads the options, usually `rootfs/app/config.py`. An invalid value must show the setup
   page instead of crashing the app.

Renaming or removing an option drops the value users have set. Ask before you do it.

## 3. Version and changelog

1. Bump `version` in each affected app's `config.yaml`:
   - a patch for fixes, rebuilds and shared-module updates;
   - a minor for new features or options.

   Follow the app's own `CHANGELOG.md` history.
2. Add a `## <version>` section at the top of `CHANGELOG.md`, directly under `# Changelog`. Write bullets in the
   user's terms:
   - start security fixes with `**Security:**`;
   - for a shared change, say what users see, for example "Shared panel update: ...".
3. If user-facing behaviour changed, update the app's `DOCS.md` and `README.md`, and the "Apps" section of the
   root `README.md`.

## 4. Checks, one at a time, stopping at the first failure

```sh
ruff check .
ruff format --check .
python -B tools/sync_shared.py --check
python -B .github/scripts/check_schema.py <app>
python -B -m unittest discover -s <app>/tests     # each affected app; shared/tests when shared/ changed
node .githooks/run.mjs pre-push                   # mypy, with the right MYPYPATH per app
codespell --config .github/linters/.codespellrc <changed files>
```

Install the tools with `pip install -r requirements-dev.txt`, and run it again when the hooks report a version that
does not match the pins.

## 5. Commit

- Scope the commit to the app folders, for example `fix(tnb-usage-checker): ...` or
  `feat(ssl-cert-manager,cloudflare-tunnel): ...`.
- Put the version bumps and changelog entries in the same PR as the change.
- Report each app with its old and new versions, and every check you could not run.
