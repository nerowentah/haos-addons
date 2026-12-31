// Git hook runner: node <hooks-dir>/run.mjs <pre-commit|commit-msg|pre-push>
// The checks for this repository live in checks.mjs next to this file.
//
// A check is { name, run, when?, unless?, files?, each?, cwd?, env?, needs?, advisory?, optional? }:
//   run       argv array, or a function (files, root) returning a list of argv arrays
//   when      RegExp; the check runs only if a staged path matches (pre-commit)
//   files     append the matched staged files to run (deleted files are left out)
//   each      with files: one invocation per file
//   needs     paths that must exist (installed dependencies)
//   advisory  a failure is reported but does not block
//   optional  a missing tool is reported as SKIPPED instead of failing
//
// stagedTree: true in checks.mjs runs the pre-commit checks in a temporary
// export of the index, so they see exactly what the commit will hold. Leave it
// out where checks need untracked files such as node_modules.
//
// A missing required tool fails the hook. HOOKS_ALLOW_MISSING=1 skips it instead.
import { execFileSync, spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import process from 'node:process';
import checks from './checks.mjs';

const root = execFileSync('git', ['rev-parse', '--show-toplevel'], {
  encoding: 'utf8'
}).trim();

function git(args) {
  return execFileSync('git', args, {
    cwd: root,
    encoding: 'utf8',
    maxBuffer: 64 * 1024 * 1024
  });
}

const gitList = (args) => git(args).split('\0').filter(Boolean);

// Where the checks run: the repository, or the export of the index.
let checkRoot = root;

function useStagedTree() {
  checkRoot = mkdtempSync(path.join(os.tmpdir(), 'pre-commit-'));
  process.on('exit', () => rmSync(checkRoot, { recursive: true, force: true, maxRetries: 3 }));
  process.on('SIGINT', () => process.exit(130));
  git(['checkout-index', '--all', `--prefix=${checkRoot.replaceAll('\\', '/')}/`]);
}

// Git exports these to hooks. A test that runs git in a temporary directory
// would otherwise operate on this repository.
function cleanEnv(extra) {
  const env = { ...process.env, ...extra };
  for (const key of [
    'GIT_DIR',
    'GIT_WORK_TREE',
    'GIT_INDEX_FILE',
    'GIT_PREFIX',
    'GIT_CONFIG_PARAMETERS'
  ]) {
    delete env[key];
  }
  return env;
}

function execute(argv, check) {
  const [command, ...args] = argv;
  const options = {
    cwd: path.resolve(checkRoot, check.cwd ?? '.'),
    env: cleanEnv(check.env),
    stdio: 'inherit'
  };
  // npm is a .cmd file on Windows, so it needs a shell. Its arguments are fixed
  // strings from checks.mjs, never file names.
  if (command === 'npm') return spawnSync(argv.join(' '), { ...options, shell: true });
  return spawnSync(command === 'node' ? process.execPath : command, args, options);
}

function missing(check, what) {
  if (check.optional || process.env.HOOKS_ALLOW_MISSING === '1') {
    console.warn(`  SKIPPED ${check.name}: ${what} is not available`);
    return true;
  }
  console.error(`  ${check.name}: ${what} is not available. Install it, or set HOOKS_ALLOW_MISSING=1.`);
  return false;
}

function chunks(files) {
  const out = [[]];
  let size = 0;
  for (const file of files) {
    if (size + file.length > 6000 && out.at(-1).length > 0) {
      out.push([]);
      size = 0;
    }
    out.at(-1).push(file);
    size += file.length + 3;
  }
  return out;
}

function commandsFor(check, files) {
  if (typeof check.run === 'function') return check.run(files, checkRoot);
  if (!check.files) return [check.run];
  const relative = files.map((file) => path.posix.relative(check.cwd ?? '.', file));
  const groups = check.each ? relative.map((file) => [file]) : chunks(relative);
  return groups.map((group) => [...check.run, ...group]);
}

function runCheck(check, files) {
  const absent = (check.needs ?? []).find((need) => !existsSync(path.resolve(checkRoot, need)));
  if (absent) return missing(check, absent);

  const commands = commandsFor(check, files);
  if (commands.length === 0) return true;
  console.log(`\n> ${check.name}`);
  let ok = true;
  for (const argv of commands) {
    const result = execute(argv, check);
    if (result.error?.code === 'ENOENT') return missing(check, argv[0]);
    if (result.status !== 0) ok = false;
  }
  if (!ok && check.advisory) {
    console.warn(`  ADVISORY: ${check.name} failed; not blocking.`);
    return true;
  }
  return ok;
}

function finish(failed) {
  if (failed.length === 0) return;
  console.error(`\nHook failed: ${failed.join(', ')}`);
  process.exit(1);
}

// lint-staged drops its backup stash in a finally block, so a hard kill leaves
// the entry behind. Drop one only when every file in it is byte-identical to the
// worktree or HEAD; otherwise it may be the only copy, so report and keep it.
function pruneStrandedLintStagedBackups() {
  // Highest index first, so dropping one does not renumber those still to check.
  const stranded = git(['stash', 'list', '--format=%gd%x09%gs'])
    .split('\n')
    .filter((line) => line.includes('lint-staged automatic backup'))
    .map((line) => line.split('\t')[0])
    .reverse();
  const blob = (ref, file) => git(['ls-tree', '-r', ref, '--', file]).trim().split(/\s+/)[2];

  for (const ref of stranded) {
    const changed = git(['diff', '--name-only', `${ref}^1`, ref]).split('\n').filter(Boolean);
    if (changed.length === 0) continue;
    const unique = changed.filter((file) => {
      const stashed = blob(ref, file);
      if (!stashed) return false;
      const inWorktree = existsSync(path.resolve(root, file)) && git(['hash-object', '--', file]).trim();
      return stashed !== inWorktree && stashed !== blob('HEAD', file);
    });
    if (unique.length === 0) {
      git(['stash', 'drop', ref]);
      console.log(`Pruned redundant lint-staged backup ${ref}`);
    } else {
      console.warn(`Kept lint-staged backup ${ref}: only copy of ${unique.slice(0, 3).join(', ')}`);
    }
  }
}

function preCommit() {
  if (checks.lintStaged) {
    pruneStrandedLintStagedBackups();
    const bin = path.join(root, 'node_modules/lint-staged/bin/lint-staged.js');
    if (!existsSync(bin)) {
      console.error('lint-staged is not installed. Run: npm ci');
      process.exit(1);
    }
    // lint-staged keeps Git's environment: it works on the index being committed.
    const result = spawnSync(process.execPath, [bin], { cwd: root, stdio: 'inherit' });
    if (result.status !== 0) finish(['lint-staged']);
  }

  const present = gitList(['diff', '--cached', '--name-only', '-z', '--diff-filter=ACMR']);
  const touched = gitList(['diff', '--cached', '--name-only', '-z', '--no-renames']);
  if (checks.stagedTree) {
    useStagedTree();
  } else if (!checks.lintStaged) {
    const unstaged = new Set(gitList(['diff', '--name-only', '-z']));
    const partial = present.filter((file) => unstaged.has(file));
    if (partial.length > 0) {
      console.warn(`Note: checks read the working tree, which has unstaged edits in: ${partial.join(', ')}`);
    }
  }

  const failed = [];
  for (const check of checks.preCommit ?? []) {
    const candidates = check.files ? present : touched;
    const matched = candidates.filter(
      (file) => (!check.when || check.when.test(file)) && !check.unless?.test(file)
    );
    if (matched.length === 0) continue;
    if (!runCheck(check, matched)) failed.push(check.name);
  }
  finish(failed);
}

function prePush() {
  const failed = [];
  for (const check of checks.prePush ?? []) {
    if (!runCheck(check, [])) failed.push(check.name);
  }
  finish(failed);
}

function commitMsg(file) {
  const subject =
    readFileSync(file, 'utf8')
      .split(/\r?\n/)
      .find((line) => line.trim() !== '' && !line.startsWith('#')) ?? '';
  if (/^(Merge |Revert "|fixup! |squash! |amend! )/.test(subject)) return;
  const types = [
    'feat',
    'fix',
    'docs',
    'style',
    'refactor',
    'perf',
    'test',
    'build',
    'ci',
    'chore',
    'revert',
    ...(checks.commitTypes ?? [])
  ];
  if (new RegExp(`^(${types.join('|')})(\\([^)]*\\))?!?: .+`).test(subject)) return;
  console.error('Commit message must follow Conventional Commits: <type>(<scope>)!: <description>');
  console.error(`Types: ${types.join(', ')}`);
  console.error(`Got: ${subject}`);
  process.exit(1);
}

const [hook, argument] = process.argv.slice(2);
if (hook === 'pre-commit') preCommit();
else if (hook === 'pre-push') prePush();
else if (hook === 'commit-msg') commitMsg(argument);
else {
  console.error(`Unknown hook: ${hook}`);
  process.exit(2);
}
