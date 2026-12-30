"""Tests for repository hygiene guards (Py3.10 AST, pkill-f ban, comment slop)."""

from pathlib import Path

from scripts.check_hygiene import check_py310_ast, scan_comment_slop_text, scan_pkill_text


def test_py310_ast_rejects_fstring_backslash(tmp_path: Path):
    bad = tmp_path / "bad_py310.py"
    bad.write_text('x = f"{\'a\'.split(\'\\n\')[0]}"\n', encoding="utf-8")
    errors = check_py310_ast([bad])
    assert len(errors) == 1
    assert "Python 3.10 syntax error" in errors[0]


def test_py310_ast_accepts_clean_python(tmp_path: Path):
    good = tmp_path / "good_py310.py"
    good.write_text('part = "a\\nb".split("\\n")[0]\nx = f"{part}"\n', encoding="utf-8")
    assert check_py310_ast([good]) == []


def test_pkill_guard_blocks_pattern_kills_and_allows_safe_echo():
    bad_sh = "#!/bin/sh\npkill -f worker\n"
    assert scan_pkill_text(bad_sh, "run.sh")
    bad_pipe = "#!/bin/sh\npgrep worker | xargs kill\n"
    assert scan_pkill_text(bad_pipe, "run.sh")
    bad_py = 'import subprocess\nsubprocess.run(["pkill", "-f", "worker"])\n'
    assert scan_pkill_text(bad_py, "run.py")
    safe_sh = '#!/bin/sh\necho "never run pkill -f"\n'
    assert scan_pkill_text(safe_sh, "run.sh") == []


def test_comment_slop_allows_why_and_rejects_todo_or_narration():
    good = "# WHY: Keep Python 3.10 syntax valid across CI and Linux hosts.\nx = 1\n"
    assert scan_comment_slop_text(good, "sample.py", added_lines={1, 2}) == []
    bad_todo = "# TODO: fix later\nx = 1\n"
    assert scan_comment_slop_text(bad_todo, "sample.py", added_lines={1, 2})
    bad_narration = "# Set x to one\nx = 1\n"
    assert scan_comment_slop_text(bad_narration, "sample.py", added_lines={1, 2})


def test_git_diff_added_lines_ignores_mnemonic_prefix(tmp_path: Path):
    import subprocess
    from scripts.check_hygiene import _git_diff_added_lines

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "diff.mnemonicPrefix", "true"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "Test"], check=True)
    sample = tmp_path / "sample.py"
    sample.write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "sample.py"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "-c", "core.hooksPath=/dev/null", "commit", "--no-verify", "-q", "-m", "init"], check=True)
    sample.write_text("x = 1\n# narration\ny = 2\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "sample.py"], check=True)
    added = _git_diff_added_lines(tmp_path, None)
    assert added == {"sample.py": {2, 3}}
