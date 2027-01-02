"""The comparison counts the working tree with two guarded files."""

import subprocess
import sys

from scripts.adhoc import count_check_curies_tests_failing_on_base as counter


def test_count_qualifies_local_collection_and_guards_both_files(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(counter, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["count", "--base", "HEAD"])
    tests = tmp_path / counter.TESTS
    checker = tmp_path / counter.CHECKER
    tests.parent.mkdir()
    checker.parent.mkdir()
    tests.write_text("def test_a(): pass\ndef test_b(): pass\n")
    checker.write_text("# base\n")
    conftest = tests.with_name("conftest.py")
    conftest.touch()
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                    "commit", "-qm", "fixture"], cwd=tmp_path, check=True)

    conftest.write_text("def pytest_collection_modifyitems(items): items.pop()\n")
    assert counter.main() == 0
    output = capsys.readouterr().out
    assert "1 passed, 0 skipped, 1 total" in output
    assert "working tree" in output
    assert f"only {counter.TESTS} and {counter.CHECKER} compared with HEAD" in output
    for path in (tests, checker):
        original = path.read_bytes()
        path.write_text("# local edit\n")
        assert counter.main() == 1
        assert f"{path.name} differs from HEAD" in capsys.readouterr().err
        path.write_bytes(original)
