import { existsSync, readdirSync } from 'node:fs';
import path from 'node:path';
import process from 'node:process';

const python = process.platform === 'win32' ? 'python' : 'python3';
const dirs = readdirSync('.', { withFileTypes: true })
  .filter((entry) => entry.isDirectory() && !entry.name.startsWith('.'))
  .map((entry) => entry.name);
const apps = dirs.filter((dir) => existsSync(`${dir}/rootfs/app`));
const tested = dirs.filter((dir) => existsSync(`${dir}/tests`));

const unittest = (dir) => [python, '-B', '-m', 'unittest', 'discover', '-s', `${dir}/tests`];

function testsFor(files) {
  const all = files.some((file) => /^(shared|tools)\//.test(file));
  return tested.filter((dir) => all || files.some((file) => file.startsWith(`${dir}/`))).map(unittest);
}

const mypy = (name, targets, mypyPath) => ({
  name: `mypy ${name}`,
  run: [python, '-m', 'mypy', ...targets],
  env: { MYPYPATH: mypyPath.join(path.delimiter) }
});

export default {
  preCommit: [
    { name: 'ruff check', when: /\.py$/, files: true, run: ['ruff', 'check'] },
    { name: 'ruff format', when: /\.py$/, files: true, run: ['ruff', 'format', '--check'] },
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
    mypy('shared', ['shared/app', 'shared/tests', 'tools'], ['shared/app', 'shared/tests/stubs', 'tools']),
    ...apps.map((app) =>
      mypy(app, [`${app}/rootfs/app`, ...(existsSync(`${app}/tests`) ? [`${app}/tests`] : [])], [`${app}/rootfs/app`])
    )
  ]
};
