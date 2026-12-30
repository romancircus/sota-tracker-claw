# Verification Guide — `sota-tracker-claw`

Deterministic local checks that mirror `.github/workflows/daily-scrape.yml`.

## Pre-Commit Hook Activation

Install as a repo-local symlink so it chains cleanly under any host global identity guard:

```bash
ln -sf ../../.githooks/pre-commit .git/hooks/pre-commit
```

## Required Checks

1. **Ruff lint (Python 3.10 target, pinned `ruff==0.17.8`):**
   ```bash
   ruff check --no-fix --select E4,E7,E9,F --target-version py310 .
   ```
2. **Python 3.10 AST & bytecode compilation:**
   ```bash
   python3 scripts/check_hygiene.py --check-py310
   python3 -c 'import pathlib, py_compile; [py_compile.compile(str(p), doraise=True) for p in sorted(pathlib.Path(".").rglob("*.py")) if ".git" not in p.parts]'
   ```
3. **Shell syntax & hygiene guards:**
   ```bash
   sh -n bin/sota
   bash -n .githooks/pre-commit
   python3 scripts/check_hygiene.py --scan-pkill
   ```
4. **Test suite:**
   - **Full CI suite (in a venv with `requirements.txt` + `pytest` + `pytest-xdist`):**
     ```bash
     python3 -m pytest tests/ -n auto -v --tb=short
     ```
   - **Host quick suite (when optional `fastmcp` / `fastapi` MCP server deps are not installed in system Python):**
     ```bash
     python3 -m pytest tests/ --ignore=tests/test_server.py --ignore=tests/test_rest_api.py -q
     ```
5. **Fast-path CLI smoke test:**
   ```bash
   bin/sota brief edit --private >/dev/null
   ```
