import { existsSync, readdirSync } from 'node:fs';
import path from 'node:path';
import process from 'node:process';

const python = process.platform === 'win32' ? 'python' : 'python3';
const dirs = readdirSync('.', { withFileTypes: true })
  .filter((entry) => entry.isDirectory() && !entry.name.startsWith('.'))
  .map((entry) => entry.name);
const apps = dirs.filter((dir) => existsSync(`${dir}/rootfs/app`));

const unittest = (dir) => [python, '-B', '-m', 'unittest', 'discover', '-s', `${dir}/tests`];

// root is the staged tree, which can hold other folders than the working tree.
function testsFor(files, root) {
  const all = files.some((file) => /^(shared|tools)\//.test(file));
  const tested = readdirSync(root).filter((dir) => existsSync(path.join(root, dir, 'tests')));
  return tested.filter((dir) => all || files.some((file) => file.startsWith(`${dir}/`))).map(unittest);
}

const mypy = (name, targets, mypyPath) => ({
  name: `mypy ${name}`,
  run: [python, '-m', 'mypy', ...targets],
  env: { MYPYPATH: mypyPath.join(path.delimiter) }
});

// What CI's ruff leg reads: it also formats the Python blocks in Markdown, and
// pyproject.toml holds the rules for every file. The whole tree takes 0.1 s.
const ruffFiles = /\.(pyi?|md)$|^pyproject\.toml$/;

export default {
  stagedTree: true,
  preCommit: [
    { name: 'tool versions', run: ['node', '.githooks/tool-versions.mjs', 'ruff', 'codespell'] },
    { name: 'ruff check', when: ruffFiles, run: ['ruff', 'check', '.'] },
    { name: 'ruff format', when: ruffFiles, run: ['ruff', 'format', '--check', '.'] },
    { name: 'codespell', files: true, run: ['codespell', '--config', '.github/linters/.codespellrc'] },
    {
      name: 'shared copies in sync',
      when: /^shared\/|\/rootfs\/app\//,
      run: [python, '-B', 'tools/sync_shared.py', '--check']
    },
    {
      name: 'app config schema',
      when: /\/config\.yaml$|\/translations\//,
      run: [python, '-B', '.github/scripts/check_schema.py']
    },
    { name: 'unit tests', when: /^[^./][^/]*\//, run: testsFor }
  ],
  prePush: [
    { name: 'tool versions', run: ['node', '.githooks/tool-versions.mjs', 'mypy'] },
    mypy('shared', ['shared/app', 'shared/tests', 'tools'], ['shared/app', 'shared/tests/stubs', 'tools']),
    ...apps.map((app) =>
      mypy(app, [`${app}/rootfs/app`, ...(existsSync(`${app}/tests`) ? [`${app}/tests`] : [])], [`${app}/rootfs/app`])
    )
  ]
};
