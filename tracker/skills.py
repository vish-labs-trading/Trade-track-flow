"""Runs the 11 trader-* skill scripts from ~/.claude/skills, always from the tracker folder.

Every skill reads and writes ./trader/, so they all run with the tracker root as cwd.
"""

from __future__ import annotations

import json
import os
import threading
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

APP_ROOT = Path(__file__).resolve().parent.parent
# TRACKER_ROOT lets the app run the same commands against a practice copy of trader/.
ROOT = Path(os.environ.get("TRACKER_ROOT", str(APP_ROOT)))
TRADER = ROOT / "trader"
SKILLS_DIR = Path(os.environ.get("TRADER_SKILLS_DIR", str(Path.home() / ".claude" / "skills")))

SCRIPTS = {
    "alerts": "trader-alerts/alerts.py",
    "analyst": "trader-analyst/facts.py",
    "broker": "trader-broker/ticket.py",
    "budget": "trader-budget/size.py",
    "entry": "trader-entry/entry.py",
    "exit": "trader-exit/exit.py",
    "news": "trader-news/news.py",
    "pelosi": "trader-pelosi/ptr.py",
    "risk": "trader-risk/check.py",
    "scanner": "trader-scanner/scan.py",
    "timemachine": "trader-timemachine/timemachine.py",
}

DEFAULT_TIMEOUT_S = 900


class SkillMissing(RuntimeError):
    pass


def script_path(name: str) -> Path:
    path = SKILLS_DIR / SCRIPTS[name]
    if not path.exists():
        raise SkillMissing("%s not found at %s (is the Day-trade-skill pack installed?)" % (name, path))
    return path


def run(name: str, args: Sequence[Any], echo: bool = True, timeout: int = DEFAULT_TIMEOUT_S) -> tuple[int, str]:
    """Run one skill script. Returns (exit_code, combined output)."""
    cmd = [sys.executable, str(script_path(name))] + [str(a) for a in args]
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        msg = "%s timed out after %ds" % (name, timeout)
        if echo:
            print(msg)
        return 124, msg
    out = (proc.stdout or "") + (proc.stderr or "")
    if echo and out.strip():
        print(out.rstrip())
    return proc.returncode, out


def run_json(name: str, args: Sequence[Any], timeout: int = DEFAULT_TIMEOUT_S) -> Optional[Any]:
    """Run a skill with --json and parse its output. Returns None when it printed no JSON."""
    code, out = run(name, list(args) + ["--json"], echo=False, timeout=timeout)
    start = min([i for i in (out.find("{"), out.find("[")) if i >= 0] or [-1])
    if start < 0:
        return None
    try:
        return json.loads(out[start:])
    except ValueError:
        return None


def read_json(path: Any, default: Any = None) -> Any:
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_json(path: Any, data: Any, indent: Optional[int] = 2) -> None:
    """indent=None: one line, for big files no one reads by eye (several times faster to save)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # a temp name of its own per write: two threads saving the same file at once (two pages loading the same
    # cache) must not share one temp file, or one of them fails with "no such file"
    tmp = path.with_name("%s.%d-%d.tmp" % (path.name, os.getpid(), threading.get_ident()))
    try:
        with open(tmp, "w") as fh:
            fh.write(json.dumps(data, indent=indent))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def append_jsonl(path: Any, record: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as fh:
        fh.write(json.dumps(record) + "\n")


def read_jsonl(path: Any) -> list[dict]:
    rows = []
    try:
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue
    except OSError:
        pass
    return rows
