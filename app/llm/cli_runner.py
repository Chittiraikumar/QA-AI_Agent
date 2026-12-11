"""Runs kiro-cli once, text in, text out, with no tools trusted.

Runs in an empty temporary folder so no workspace steering, agents or MCP servers are loaded.
The prompt goes through stdin, which avoids Windows quoting problems.
"""
import re
import shutil
import subprocess
import tempfile
import time

from app.errors import LlmAuthError, LlmError, LlmTimeout

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_LOGIN_HINTS = ("not logged in", "log in", "login", "sign in", "expired", "unauthorized")


def _clean(s: str) -> str:
    return _ANSI.sub("", s or "")


def run_kiro_cli(prompt: str, *, cli_path: str, model: str | None, timeout_s: int) -> tuple[str, float]:
    workdir = tempfile.mkdtemp(prefix="kiro-call-")
    cmd = [resolve_cli(cli_path), "chat", "--no-interactive", "--trust-tools="]
    if model:
        cmd += ["--model", model]
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            input=prompt,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            cwd=workdir,
        )
    except subprocess.TimeoutExpired as e:
        raise LlmTimeout() from e
    except FileNotFoundError as e:
        raise LlmError("KIRO_CLI_NOT_FOUND", f"kiro-cli not found at '{cli_path}'") from e
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    duration = time.perf_counter() - started
    out, err = _clean(proc.stdout).strip(), _clean(proc.stderr).strip()
    if proc.returncode != 0 or not out:
        blob = (err + " " + out).lower()
        if any(h in blob for h in _LOGIN_HINTS):
            raise LlmAuthError()
        raise LlmError("KIRO_CALL_FAILED", (err or out or "empty reply")[:500], retryable=True)
    return out, duration


def resolve_cli(cli_path: str) -> str:
    """Find the kiro-cli binary on PATH (like `where kiro-cli`). Falls back to the configured value."""
    return shutil.which(cli_path) or cli_path


def kiro_whoami(cli_path: str, timeout_s: int = 20) -> dict:
    """Login check. Does not call the model, so it spends no credits.

    Returns logged_in plus a state: ok | login_needed | cli_missing | timeout.
    """
    try:
        proc = subprocess.run(
            [resolve_cli(cli_path), "whoami"], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout_s,
        )
    except FileNotFoundError:
        return {"logged_in": False, "state": "cli_missing", "detail": f"kiro-cli not found ('{cli_path}')"}
    except subprocess.TimeoutExpired:
        return {"logged_in": False, "state": "timeout", "detail": "whoami timed out"}
    text = _clean(proc.stdout + proc.stderr)
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    low = text.lower()
    ok = proc.returncode == 0 and "not logged in" not in low
    return {"logged_in": ok, "state": "ok" if ok else "login_needed", "detail": first}