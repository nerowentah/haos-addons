// Fail when an installed tool is not the version requirements-dev.txt pins: CI
// installs the pins, so another version can pass here and fail there.
//
//   node .githooks/tool-versions.mjs <ruff|codespell|mypy>...
//
// A tool that is not installed is left to the check that needs it.
import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import process from 'node:process';

const python = process.platform === 'win32' ? 'python' : 'python3';
const commands = { ruff: ['ruff'], codespell: ['codespell'], mypy: [python, '-m', 'mypy'] };
const requirements = readFileSync('requirements-dev.txt', 'utf8');
const pins = new Map([...requirements.matchAll(/^([\w-]+)==([^\s;#]+)/gm)].map((match) => match.slice(1)));

let ok = true;
for (const tool of process.argv.slice(2)) {
  const [command, ...args] = commands[tool];
  const result = spawnSync(command, [...args, '--version'], { encoding: 'utf8' });
  if (result.error || result.status !== 0) continue;
  const installed = /\d+(?:\.\d+)+\S*/.exec(result.stdout)?.[0];
  if (installed === pins.get(tool)) continue;
  console.error(`  ${tool} is ${installed}, but requirements-dev.txt pins ${pins.get(tool) ?? 'no version'}.`);
  ok = false;
}
if (!ok) {
  console.error('  Run: pip install -r requirements-dev.txt');
  process.exit(1);
}
