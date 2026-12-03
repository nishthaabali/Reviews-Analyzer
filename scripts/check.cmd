@echo off
rem Local CI: the same lint and offline test suite as .github/workflows/ci.yml.
rem Usage: scripts\check.cmd        (run from anywhere; exits non-zero on any failure)
setlocal
cd /d "%~dp0.."
set PY=.venv\Scripts\python.exe

echo == ruff check
"%PY%" -m ruff check . || exit /b 1
echo == ruff format --check
"%PY%" -m ruff format --check src tests || exit /b 1
echo == pytest (offline)
"%PY%" -m pytest -q || exit /b 1
echo == all checks passed
