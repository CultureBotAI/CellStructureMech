#!/usr/bin/env python3
"""Count the checker tests that fail with a base revision's scripts/check_curies.py restored.

Purpose:  The identifier-liveness history record
          (history/infrastructure/identifier-liveness/2026-12-01T044428Z-claude-code-773ec5.yaml)
          states how many tests in tests/test_check_curies.py fail when main's
          checker is put back under this branch's tests: a mutation check that
          those tests pin this branch's behaviour. An earlier hand count went
          stale twice (#3084, #3113), so this measures it. It swaps the base
          revision's checker into the working copy, runs the test file, and
          restores the committed checker in a finally block.
Inputs:   --base REV (default 7a5ef9e01fe8e8bc44f649d94b61b4b2bab5ef2b, main at
          the merge base of PR 3082); HEAD's tests/test_check_curies.py, run
          from the working tree. Refuses to run when tests/test_check_curies.py
          or scripts/check_curies.py differs from HEAD (#3115). Only those two
          files are checked. Local fixtures, configuration and other working
          tree files can affect the count. No network.
Outputs:  stdout only: the base and HEAD revisions, each failing or erroring
          test id with the first line of its message, and the totals. Exit 0
          when the measurement ran, whatever the count; 1 when it could not run
          or the restore did not hold.
Issue/PR: CultureBotAI/CellStructureMech#3113 (and #3112, #3115); PR 3082, branch
          fix/identifier-liveness-20261201T0435Z.
Date:     2026-12-02

Usage:
    uv run python scripts/adhoc/count_check_curies_tests_failing_on_base.py
    uv run python scripts/adhoc/count_check_curies_tests_failing_on_base.py --base <rev>
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CHECKER = "scripts/check_curies.py"
TESTS = "tests/test_check_curies.py"
DEFAULT_BASE = "7a5ef9e01fe8e8bc44f649d94b61b4b2bab5ef2b"


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=REPO_ROOT, check=False,
                          capture_output=True, text=True, encoding="utf-8")


def matches_head(rel_path: str) -> bool:
    return git("diff", "--quiet", "HEAD", "--", rel_path).returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default=DEFAULT_BASE, help="Revision whose checker is restored.")
    args = parser.parse_args()

    for rel_path in (TESTS, CHECKER):
        if not matches_head(rel_path):
            print(f"{rel_path} differs from HEAD; commit or stash it first", file=sys.stderr)
            return 1
    shown = git("show", f"{args.base}:{CHECKER}")
    if shown.returncode:
        print(shown.stderr, file=sys.stderr)
        return 1
    path = REPO_ROOT / CHECKER
    committed = path.read_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "junit.xml"
        try:
            path.write_text(shown.stdout, encoding="utf-8")
            run = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                 f"--junitxml={report}", TESTS],
                cwd=REPO_ROOT, check=False, capture_output=True, text=True, encoding="utf-8",
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        finally:
            path.write_bytes(committed)
        if not matches_head(CHECKER):
            print(f"{CHECKER} was not restored to HEAD", file=sys.stderr)
            return 1
        if not report.exists():
            print(run.stdout[-4000:], file=sys.stderr)
            return 1
        cases = list(ET.parse(report).getroot().iter("testcase"))

    failed, errored, skipped, passed = [], [], [], []
    for case in cases:
        test_id = f"{case.get('classname')}::{case.get('name')}"
        if (problem := case.find("failure")) is not None:
            failed.append(f"{test_id} -- {(problem.get('message') or '').splitlines()[0][:100]}")
        elif (problem := case.find("error")) is not None:
            errored.append(f"{test_id} -- {(problem.get('message') or '').splitlines()[0][:100]}")
        elif case.find("skipped") is not None:
            skipped.append(test_id)
        else:
            passed.append(test_id)

    head = git("rev-parse", "HEAD").stdout.strip()
    base = git("rev-parse", args.base).stdout.strip()
    print(f"tests:   working tree (only {TESTS} and {CHECKER} compared with HEAD {head})")
    print(f"checker: {CHECKER} from {base}")
    for label, ids in (("FAILED", failed), ("ERROR", errored)):
        for test_id in ids:
            print(f"  {label} {test_id}")
    print(f"{len(failed)} failed, {len(errored)} error, {len(passed)} passed, "
          f"{len(skipped)} skipped, {len(cases)} total")
    print(f"pytest: {run.stdout.strip().splitlines()[-1] if run.stdout.strip() else '(no output)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
