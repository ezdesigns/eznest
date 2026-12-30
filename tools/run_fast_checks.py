"""Fail-fast, auto-discovering syntax and Node test runner for CI and local dev.

Eliminates hardcoded JS/CJS file lists (which silently drop new test files or
shipped scripts) and prevents Windows PowerShell multi-command steps from
masking non-final native exit codes.
"""
import argparse
import os
from pathlib import Path
import py_compile
import shutil
import subprocess
import sys
import tempfile
import time

REPO_ROOT = Path(__file__).resolve().parents[1]
CJS_TEST_TIMEOUT_SECONDS = 60
IGNORED_DIRS = frozenset({
    '.git',
    '.venv',
    'venv',
    '.local',
    'node_modules',
    'build',
    'dist',
    '__pycache__',
    '.pytest_cache',
})


def _walk_matching(root, suffixes):
    root = Path(root).resolve()
    matches = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        current = Path(dirpath)
        for name in sorted(filenames):
            path = current / name
            if path.suffix in suffixes:
                matches.append(path.relative_to(root))
    return sorted(matches, key=lambda p: p.as_posix())


def discover_python_files(root=REPO_ROOT):
    return _walk_matching(root, ('.py',))


def discover_js_files(root=REPO_ROOT):
    return _walk_matching(root, ('.js', '.cjs'))


def discover_cjs_tests(root=REPO_ROOT):
    root = Path(root).resolve()
    tests_dir = root / 'tests'
    if not tests_dir.is_dir():
        return []
    return sorted(
        (p.relative_to(root) for p in tests_dir.glob('test_*.cjs') if p.is_file()),
        key=lambda p: p.as_posix(),
    )


def check_python_syntax(root=REPO_ROOT):
    root = Path(root).resolve()
    files = discover_python_files(root)
    if not files:
        return ['No Python (.py) files discovered under ' + str(root)]
    failures = []
    with tempfile.TemporaryDirectory() as cache_dir:
        cfile = str(Path(cache_dir) / 'check.pyc')
        for rel in files:
            try:
                py_compile.compile(str(root / rel), cfile=cfile, doraise=True)
            except (py_compile.PyCompileError, SyntaxError, OSError) as error:
                failures.append(f'{rel.as_posix()}: {error}')
    return failures


def check_js_syntax(root=REPO_ROOT, node=None):
    root = Path(root).resolve()
    node_bin = node or shutil.which('node')
    if not node_bin:
        return ['Node executable not found on PATH for JS syntax checks.']
    files = discover_js_files(root)
    if not files:
        return ['No JavaScript (.js/.cjs) files discovered under ' + str(root)]
    failures = []
    for rel in files:
        result = subprocess.run(
            [node_bin, '--check', str(root / rel)],
            cwd=str(root),
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or f'exit {result.returncode}').strip()
            failures.append(f'{rel.as_posix()}: {detail}')
    return failures


def run_cjs_tests(root=REPO_ROOT, node=None, stream=None):
    root = Path(root).resolve()
    node_bin = node or shutil.which('node')
    if not node_bin:
        return ['Node executable not found on PATH for Node (.cjs) tests.']
    tests = discover_cjs_tests(root)
    if not tests:
        return ['No tests/test_*.cjs files discovered under ' + str(root)]
    failures = []
    for rel in tests:
        started = time.perf_counter()
        try:
            result = subprocess.run(
                [node_bin, str(root / rel)],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=CJS_TEST_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as error:
            elapsed = time.perf_counter() - started
            if stream is not None:
                print(f'  {"TIMEOUT":8s} {elapsed:5.2f}s  {rel.as_posix()}', file=stream)
            detail = (error.stderr or error.stdout or f'timed out after {CJS_TEST_TIMEOUT_SECONDS}s')
            if isinstance(detail, bytes):
                detail = detail.decode('utf-8', 'replace')
            failures.append(f'{rel.as_posix()}: {str(detail).strip()}')
            continue
        elapsed = time.perf_counter() - started
        label = 'PASS' if result.returncode == 0 else f'FAIL({result.returncode})'
        if stream is not None:
            print(f'  {label:8s} {elapsed:5.2f}s  {rel.as_posix()}', file=stream)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or f'exit {result.returncode}').strip()
            failures.append(f'{rel.as_posix()}: {detail}')
    return failures


def run_all(root=REPO_ROOT, only='all', node=None, stream=sys.stdout):
    root = Path(root).resolve()
    started = time.perf_counter()
    all_failures = []

    if only in ('all', 'py'):
        py_files = discover_python_files(root)
        t0 = time.perf_counter()
        py_failures = check_python_syntax(root)
        print(
            f'[py_compile] checked {len(py_files)} files in {time.perf_counter() - t0:.2f}s '
            f'({len(py_failures)} failed)',
            file=stream,
        )
        all_failures.extend(py_failures)

    if only in ('all', 'js'):
        js_files = discover_js_files(root)
        t0 = time.perf_counter()
        js_failures = check_js_syntax(root, node=node)
        print(
            f'[node --check] checked {len(js_files)} files in {time.perf_counter() - t0:.2f}s '
            f'({len(js_failures)} failed)',
            file=stream,
        )
        all_failures.extend(js_failures)

    if only in ('all', 'cjs'):
        cjs_tests = discover_cjs_tests(root)
        t0 = time.perf_counter()
        print(f'[node tests] running {len(cjs_tests)} tests/test_*.cjs files:', file=stream)
        cjs_failures = run_cjs_tests(root, node=node, stream=stream)
        print(
            f'[node tests] finished {len(cjs_tests)} files in {time.perf_counter() - t0:.2f}s '
            f'({len(cjs_failures)} failed)',
            file=stream,
        )
        all_failures.extend(cjs_failures)

    total = time.perf_counter() - started
    if all_failures:
        print(f'FAST CHECKS FAILED ({len(all_failures)} failure(s)) in {total:.2f}s:', file=sys.stderr)
        for item in all_failures:
            print('  - ' + item, file=sys.stderr)
        return 1
    print(f'FAST CHECKS PASSED in {total:.2f}s.', file=stream)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=REPO_ROOT)
    parser.add_argument('--node', default=None)
    parser.add_argument('--only', choices=('all', 'py', 'js', 'cjs'), default='all')
    args = parser.parse_args(argv)
    return run_all(root=args.root, only=args.only, node=args.node)


if __name__ == '__main__':
    raise SystemExit(main())
