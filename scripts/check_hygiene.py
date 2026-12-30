#!/usr/bin/env python3
"""Deterministic hygiene guard: Py3.10 AST check, quote-aware pkill-f ban, and comment-slop lint."""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from pathlib import Path

SKIP_PKILL_NAMES = frozenset({"check_hygiene.py", "test_hygiene.py"})
PYTHON_SUFFIXES = frozenset({".py"})
SHELL_SUFFIXES = frozenset({".sh", ".bash", ".zsh"})
SCANNED_SUFFIXES = PYTHON_SUFFIXES | SHELL_SUFFIXES
SHEBANG_SHELL_RE = re.compile(r"\b(?:ba|z|da|k|a)?sh\b")
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")

PKILL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "pattern kill via pkill(-f/--full)",
        re.compile(r"""\bpkill\b[^\n;|&]*(?:\s['"]?-[a-zA-Z0-9]*f[a-zA-Z0-9]*['"]?(?=\s|$|[;|&)'"])|\s['"]?--full['"]?(?=\s|$|[;|&)'"]))"""),
    ),
    ("pgrep piped to kill", re.compile(r"\bpgrep\b[^\n;]*\|[^\n]*\bkill\b")),
    ("kill with pgrep command substitution", re.compile(r"\bkill\b[^\n;|&]*(?:\$\(\s*pgrep\b|`\s*pgrep\b)")),
    ("for-loop kill over pgrep", re.compile(r"\bfor\b[^\n;]*(?:\$\(\s*pgrep\b|`\s*pgrep\b)[^\n]*\bkill\b")),
    (
        "regex killall(-r/--regexp)",
        re.compile(r"""\bkillall\b[^\n;|&]*(?:\s['"]?-[a-zA-Z0-9]*r[a-zA-Z0-9]*['"]?(?=\s|$|[;|&)'"])|\s['"]?--regexp['"]?(?=\s|$|[;|&)'"]))"""),
    ),
)
PKILL_ARGV_BIN_RE = re.compile(r"^(?:.*/)?pkill$")
PKILL_ARGV_FLAG_RE = re.compile(r"^(?:-[a-zA-Z0-9]*f[a-zA-Z0-9]*|--full)$")
KILLALL_ARGV_BIN_RE = re.compile(r"^(?:.*/)?killall$")
KILLALL_ARGV_FLAG_RE = re.compile(r"^(?:-[a-zA-Z0-9]*r[a-zA-Z0-9]*|--regexp)$")
ALLOW_PKILL_RE = re.compile(r"\ballow-pkill-pattern:\s*\S")

PY_LEX_RE = re.compile(
    r'"""[^"\\]*(?:(?:\\[\s\S]|"(?!""))[^"\\]*)*"""'
    r"|'''[^'\\]*(?:(?:\\[\s\S]|'(?!''))[^'\\]*)*'''"
    r'|"(?:[^"\\\r\n]|\\[\s\S])*"'
    r"|'(?:[^'\\\r\n]|\\[\s\S])*'"
    r"|(#[^\r\n]*)"
)
SHELL_COMMENT_PRECEDERS = frozenset({" ", "\t", ";", "|", "&", ")", "("})
SAFE_SHELL_PRINT_CMDS = frozenset({"echo", "printf", "logger"})
SHELL_CONTROL_PREFIXES = frozenset({"then", "else", "do", "!"})
HEREDOC_START_RE = re.compile(r"(?<!<)<<(-?)\s*(?:(['\"])([A-Za-z_][A-Za-z0-9_]*)\2|\\?([A-Za-z_][A-Za-z0-9_]*))")

ENCODING_RE = re.compile(r"^#\s*-\*-\s*coding[:=]\s*[-\w.]+\s*-\*-|^#\s*coding[:=]\s*[-\w.]+")
SPDX_RE = re.compile(r"^#\s*SPDX-(?:License-Identifier|FileCopyrightText):\s*\S", re.IGNORECASE)
DIRECTIVE_RE = re.compile(
    r"^#\s*(?:noqa(?:\b|:)|type:\s*ignore\b|pyright:|mypy:|ruff:|fmt:\s*(?:off|on|skip)\b|"
    r"isort:|pragma:\s*no\s*cover\b|pylint:|nosec\b|shellcheck\b|health:\s*allow\b|"
    r"allow-pkill-pattern:\s*\S|bandit:|coverage:)",
    re.IGNORECASE,
)
WHY_QUIRK_RE = re.compile(r"^#\s*(WHY|QUIRK):\s*(.*)$")
SLOP_WORKAROUND_RE = re.compile(
    r"\b(?:TODO|FIXME|XXX|HACK)\b|\b(?:temporary\s+workaround|workaround\s+for|deprecated\b)",
    re.IGNORECASE,
)
SAFE_LOG_METHODS = frozenset({"debug", "info", "warning", "warn", "error", "critical", "exception", "fatal"})
MAX_WHY_BLOCK_LINES = 3


def _classify_language(path: Path, text: str) -> str | None:
    suffix = path.suffix.lower()
    if suffix in PYTHON_SUFFIXES:
        return "python"
    if suffix in SHELL_SUFFIXES:
        return "shell"
    if suffix or not text.startswith("#!"):
        return None
    first = text.partition("\n")[0]
    if "python" in first:
        return "python"
    if SHEBANG_SHELL_RE.search(first):
        return "shell"
    return None


def _find_shell_comment(line: str) -> tuple[int, str] | None:
    if "#" not in line:
        return None
    in_single = False
    in_double = False
    escaped = False
    for i, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and not in_single:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double and (i == 0 or line[i - 1] in SHELL_COMMENT_PRECEDERS):
            return i, line[i:]
    return None


def _mask_shell_quotes_if_safe_print(code: str) -> str:
    tokens = code.split()
    idx = 0
    while idx < len(tokens) and tokens[idx] in SHELL_CONTROL_PREFIXES:
        idx += 1
    cmd = tokens[idx] if idx < len(tokens) else ""
    if cmd not in SAFE_SHELL_PRINT_CMDS or "|" in code or "$(" in code or "`" in code:
        return code
    return re.sub(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"", '""', code)


def _match_pkill_line(code: str) -> str | None:
    for label, regex in PKILL_PATTERNS:
        if regex.search(code):
            return label
    return None


def _match_argv_seq(items: list[str]) -> str | None:
    for idx, token in enumerate(items[:-1]):
        rest = items[idx + 1 :]
        if PKILL_ARGV_BIN_RE.match(token) and any(PKILL_ARGV_FLAG_RE.match(arg) for arg in rest):
            return "subprocess pattern kill via pkill(-f/--full)"
        if KILLALL_ARGV_BIN_RE.match(token) and any(KILLALL_ARGV_FLAG_RE.match(arg) for arg in rest):
            return "subprocess regex killall(-r/--regexp)"
    return None


def _collect_exempt_python_str_ids(tree: ast.AST) -> set[int]:
    exempt: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                exempt.add(id(first.value))
        elif isinstance(node, ast.Call):
            is_print = isinstance(node.func, ast.Name) and node.func.id == "print"
            is_log = isinstance(node.func, ast.Attribute) and node.func.attr in SAFE_LOG_METHODS
            if is_print or is_log:
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        exempt.add(id(arg))
    return exempt


def scan_pkill_text(text: str, filename: str, added_lines: set[int] | None = None) -> list[str]:
    if Path(filename).name in SKIP_PKILL_NAMES:
        return []
    lang = _classify_language(Path(filename), text)
    if lang is None or not any(tok in text for tok in ("pkill", "pgrep", "killall")):
        return []

    raw_lines = text.splitlines()
    findings: list[str] = []
    reported: set[int] = set()

    if lang == "shell":
        pending_heredocs: list[tuple[str, bool]] = []
        for lineno, raw in enumerate(raw_lines, start=1):
            if pending_heredocs:
                delim, strip_tabs = pending_heredocs[0]
                if (raw.lstrip("\t") if strip_tabs else raw) == delim:
                    pending_heredocs.pop(0)
                continue
            found = _find_shell_comment(raw)
            code = raw[: found[0]] if found is not None else raw
            for m in HEREDOC_START_RE.finditer(code):
                delim = m.group(3) or m.group(4)
                if delim:
                    pending_heredocs.append((delim, m.group(1) == "-"))
            if added_lines is not None and lineno not in added_lines:
                continue
            if ALLOW_PKILL_RE.search(raw):
                continue
            sanitized = _mask_shell_quotes_if_safe_print(code)
            label = _match_pkill_line(sanitized)
            if label:
                findings.append(f"{filename}:{lineno}: {label} — kill only captured PIDs ({raw.strip()})")
        return findings

    try:
        tree = ast.parse(text, filename=filename)
    except SyntaxError:
        tree = None

    if tree is not None:
        exempt = _collect_exempt_python_str_ids(tree)
        for node in ast.walk(tree):
            label: str | None = None
            if isinstance(node, (ast.List, ast.Tuple)):
                elts = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                label = _match_argv_seq(elts)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in exempt:
                label = _match_pkill_line(node.value)
            if label is None:
                continue
            lineno = getattr(node, "lineno", 0)
            if lineno in reported or (added_lines is not None and lineno not in added_lines):
                continue
            raw = raw_lines[lineno - 1] if 1 <= lineno <= len(raw_lines) else ""
            if ALLOW_PKILL_RE.search(raw):
                continue
            reported.add(lineno)
            findings.append(f"{filename}:{lineno}: {label} — kill only captured PIDs ({raw.strip()})")
    else:
        for lineno, raw in enumerate(raw_lines, start=1):
            if added_lines is not None and lineno not in added_lines:
                continue
            if raw.lstrip().startswith("#") or ALLOW_PKILL_RE.search(raw):
                continue
            label = _match_pkill_line(raw)
            if label:
                findings.append(f"{filename}:{lineno}: {label} — kill only captured PIDs ({raw.strip()})")
    return findings


def _extract_comments(text: str, lang: str) -> list[tuple[int, int, str, bool]]:
    comments: list[tuple[int, int, str, bool]] = []
    if lang == "python":
        lineno = 1
        last = 0
        for match in PY_LEX_RE.finditer(text):
            c = match.group(1)
            if c is None:
                continue
            start = match.start(1)
            lineno += text.count("\n", last, start)
            last = start
            line_start = text.rfind("\n", 0, start) + 1
            comments.append((lineno, start - line_start, c, text[line_start:start].strip() == ""))
        return comments

    pending_heredocs: list[tuple[str, bool]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if pending_heredocs:
            delim, strip_tabs = pending_heredocs[0]
            if (line.lstrip("\t") if strip_tabs else line) == delim:
                pending_heredocs.pop(0)
            continue
        found = _find_shell_comment(line)
        code = line[: found[0]] if found is not None else line
        if found is not None:
            comments.append((lineno, found[0], found[1], code.strip() == ""))
        for m in HEREDOC_START_RE.finditer(code):
            delim = m.group(3) or m.group(4)
            if delim:
                pending_heredocs.append((delim, m.group(1) == "-"))
    return comments


def _is_exempt_comment(lineno: int, comment: str) -> bool:
    if lineno == 1 and comment.startswith("#!"):
        return True
    if lineno in (1, 2) and ENCODING_RE.match(comment):
        return True
    return bool(SPDX_RE.match(comment) or DIRECTIVE_RE.match(comment))


def scan_comment_slop_text(text: str, filename: str, added_lines: set[int] | None = None) -> list[str]:
    lang = _classify_language(Path(filename), text)
    if lang is None or "#" not in text:
        return []
    comments = _extract_comments(text, lang)
    if not comments:
        return []

    blocks: list[list[tuple[int, int, str, bool]]] = []
    for item in comments:
        prev = blocks[-1][-1] if blocks else None
        if (
            item[3]
            and prev is not None
            and prev[3]
            and prev[0] == item[0] - 1
            and prev[1] == item[1]
            and not _is_exempt_comment(prev[0], prev[2])
            and not _is_exempt_comment(item[0], item[2])
        ):
            blocks[-1].append(item)
        else:
            blocks.append([item])

    findings: list[str] = []
    for block in blocks:
        if added_lines is not None and not any(item[0] in added_lines for item in block):
            continue
        first_line, _, first_text, _ = block[0]
        if len(block) == 1 and _is_exempt_comment(first_line, first_text):
            continue
        match = WHY_QUIRK_RE.match(first_text)
        if match:
            tag, body = match.group(1), match.group(2).strip()
            if len(body) < 5:
                findings.append(f"{filename}:{first_line}: comment-slop — '# {tag}:' must state a concrete reason")
            elif SLOP_WORKAROUND_RE.search(" ".join(c[2] for c in block)):
                findings.append(f"{filename}:{first_line}: comment-slop (TODO/workaround/deprecation banned) — {first_text}")
            elif len(block) > MAX_WHY_BLOCK_LINES:
                findings.append(f"{filename}:{first_line}: comment-slop — '# {tag}:' exceeds {MAX_WHY_BLOCK_LINES} lines")
            continue
        for lineno, _, ctext, _ in block:
            if added_lines is not None and lineno not in added_lines:
                continue
            if _is_exempt_comment(lineno, ctext):
                continue
            if SLOP_WORKAROUND_RE.search(ctext):
                findings.append(f"{filename}:{lineno}: comment-slop (TODO/workaround/deprecation banned) — {ctext}")
            else:
                findings.append(f"{filename}:{lineno}: comment-slop (narration banned; use 1-3 line '# WHY:' / '# QUIRK:') — {ctext}")
    return findings


def check_py310_ast(paths: list[Path]) -> list[str]:
    errors: list[str] = []
    for path in paths:
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=str(path), feature_version=(3, 10))
            compile(tree, str(path), "exec")
        except SyntaxError as exc:
            errors.append(f"{path}:{exc.lineno}: Python 3.10 syntax error: {exc.msg}")
            continue
        # WHY: CPython 3.12+ PEP 701 lexer permits backslashes inside f-string expressions even with feature_version=(3, 10).
        for node in ast.walk(tree):
            if isinstance(node, ast.FormattedValue):
                seg = ast.get_source_segment(text, node.value) or ""
                if "\\" in seg:
                    errors.append(
                        f"{path}:{getattr(node, 'lineno', 0)}: Python 3.10 syntax error: "
                        "f-string expression part cannot include a backslash"
                    )
    return errors


def _git_diff_added_lines(repo_root: Path, revspec: str | None) -> dict[str, set[int]]:
    diff_args = [revspec] if revspec else ["--cached"]
    proc = subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "-c",
            "diff.mnemonicPrefix=false",
            "-c",
            "diff.noprefix=false",
            "-C",
            str(repo_root),
            "diff",
            *diff_args,
            "--no-renames",
            "--unified=0",
            "--no-color",
            "--diff-filter=ACMT",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"git diff {diff_args[0]} failed")

    added: dict[str, set[int]] = {}
    current_file: str | None = None
    lineno = 0
    for line in proc.stdout.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:].rstrip("\r\n")
            added.setdefault(current_file, set())
            continue
        if line.startswith("+++ /dev/null"):
            current_file = None
            continue
        if current_file is None:
            continue
        hunk = HUNK_RE.match(line)
        if hunk:
            lineno = int(hunk.group(1))
            continue
        if line.startswith("+") and not line.startswith("+++"):
            added[current_file].add(lineno)
            lineno += 1
    return added


def _git_blobs(repo_root: Path, relpaths: list[str], *, ref: str) -> dict[str, str]:
    if not relpaths:
        return {}
    # WHY: Read index or HEAD blobs via cat-file so unstaged workspace edits cannot mask staged violations.
    query = "".join(f"{ref}:{rel}\n" for rel in relpaths).encode("utf-8")
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "cat-file", "--batch"],
        input=query,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return {}
    blobs: dict[str, str] = {}
    raw = proc.stdout
    pos = 0
    total = len(raw)
    for rel in relpaths:
        nl = raw.find(b"\n", pos)
        if nl < 0:
            break
        header = raw[pos:nl].decode("utf-8", errors="replace")
        pos = nl + 1
        parts = header.rsplit(" ", 2)
        if len(parts) == 3 and parts[1] == "blob" and parts[2].isdigit():
            size = int(parts[2])
            if pos + size > total:
                break
            content = raw[pos : pos + size]
            pos += size + 1
            if b"\x00" not in content:
                blobs[rel] = content.decode("utf-8", errors="replace")
    return blobs


def _git_tracked_files(repo_root: Path, pattern: str | None = None) -> list[Path]:
    cmd = ["git", "-C", str(repo_root), "ls-files", "-z"]
    if pattern:
        cmd.append(pattern)
    proc = subprocess.run(cmd, capture_output=True, check=True)
    return [repo_root / name for name in proc.stdout.decode("utf-8", errors="replace").split("\0") if name]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="Git repository root")
    parser.add_argument("--staged", action="store_true", help="Lint staged added lines (pkill + comment slop)")
    parser.add_argument("--revspec", help="Lint added lines in git revspec (e.g. origin/master...HEAD)")
    parser.add_argument("--scan-pkill", action="store_true", help="Scan all tracked code files for pkill -f / pgrep | kill")
    parser.add_argument("--check-py310", action="store_true", help="Verify Python 3.10 AST compatibility")
    parser.add_argument("files", nargs="*", help="Optional files for --check-py310")
    args = parser.parse_args(argv)

    repo_root = Path(args.repo).resolve()
    findings: list[str] = []

    if args.check_py310:
        targets = [Path(f) for f in args.files] if args.files else _git_tracked_files(repo_root, "*.py")
        findings.extend(check_py310_ast(targets))

    if args.scan_pkill:
        for path in _git_tracked_files(repo_root):
            if not path.is_file():
                continue
            if path.suffix.lower() not in SCANNED_SUFFIXES and path.suffix:
                continue
            rel = str(path.relative_to(repo_root))
            text = path.read_text(encoding="utf-8", errors="replace")
            findings.extend(scan_pkill_text(text, rel))

    if args.staged or args.revspec:
        try:
            added_by_file = _git_diff_added_lines(repo_root, args.revspec)
        except RuntimeError as exc:
            print(f"check_hygiene: ERROR: {exc}", file=sys.stderr)
            return 2
        candidates = [
            rel
            for rel in sorted(added_by_file)
            if added_by_file[rel] and (not Path(rel).suffix or Path(rel).suffix.lower() in SCANNED_SUFFIXES)
        ]
        blob_ref = "HEAD" if args.revspec else ""
        blobs = _git_blobs(repo_root, candidates, ref=blob_ref)
        for rel in candidates:
            text = blobs.get(rel)
            if text is None:
                continue
            findings.extend(scan_pkill_text(text, rel, added_lines=added_by_file[rel]))
            findings.extend(scan_comment_slop_text(text, rel, added_lines=added_by_file[rel]))

    if findings:
        print("check_hygiene: FAILED", file=sys.stderr)
        for item in findings:
            print(f"  {item}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
