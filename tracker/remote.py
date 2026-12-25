"""Run the app on another computer you own (a home server) only when you want it, from this Mac.

    track.py remote start    update the code there, start the app, open a private tunnel, open the page
    track.py remote stop     stop it there, close the tunnel, copy its data back here as a backup
    track.py remote status   is it running, which address answered
    track.py remote open     open the page again
    track.py remote move     one time: copy this Mac's trader/ folder to the server

The app on the server keeps listening on 127.0.0.1 only, exactly like here. This Mac reaches it through an SSH
tunnel on the same port, so the page address and every safety check stay the same.

Settings live in remote.json next to track.py (git-ignored, so addresses and user names stay out of the repo):
    {"hosts": ["user@100.x.y.z", "user@192.168.0.10"], "dir": "trader-tracker", "port": 8765}
The hosts are tried in order (a Tailscale address first works away from home; a home address is the fallback).
"""
from __future__ import annotations

import json
import re
import shlex
import socket
import subprocess
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Callable, Sequence

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "remote.json"
MOVED = ROOT / "trader" / ".moved-to-server"   # written by move; until then stop never copies data back
SOCKET = Path.home() / ".ssh" / "trader-tracker-tunnel.sock"
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
HOST_RE = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9.:_-]+$")
DIR_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
READY_TRIES = 40          # x 0.5 s: the app needs a few seconds to come up
Run = Callable[..., subprocess.CompletedProcess]


class RemoteError(Exception):
    """Something the owner should read: what went wrong and what to do."""


def load_config(path: Path = CONFIG) -> dict:
    try:
        cfg = json.loads(path.read_text())
    except OSError:
        raise RemoteError("No %s yet. Create it like: %s" % (path.name, json.dumps(
            {"hosts": ["you@server-address"], "dir": "trader-tracker", "port": 8765})))
    except ValueError as e:
        raise RemoteError("%s isn't valid JSON: %s" % (path.name, e))
    hosts = cfg.get("hosts") or []
    port, folder = cfg.get("port", 8765), cfg.get("dir", "trader-tracker")
    if not hosts or not all(isinstance(h, str) and HOST_RE.fullmatch(h) for h in hosts):
        raise RemoteError("remote.json: hosts must be a list like [\"you@100.x.y.z\"]")
    if not isinstance(port, int) or not 1024 <= port <= 65535:
        raise RemoteError("remote.json: port must be a number from 1024 to 65535")
    if not isinstance(folder, str) or not DIR_RE.fullmatch(folder) or ".." in folder:
        raise RemoteError("remote.json: dir must be a plain folder path under your home folder")
    return {"hosts": list(hosts), "port": port, "dir": folder}


def _ssh(run: Run, host: str, command: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return run(["ssh", *SSH_OPTS, host, command], capture_output=True, text=True, timeout=timeout)


def pick_host(cfg: dict, run: Run = subprocess.run) -> str:
    """The first host that answers over SSH."""
    for host in cfg["hosts"]:
        try:
            if _ssh(run, host, "true", timeout=15).returncode == 0:
                return host
        except subprocess.TimeoutExpired:
            continue
    raise RemoteError("Can't reach the server at %s. Is it on, and is this Mac on Tailscale or the home Wi-Fi?"
                      % " or ".join(h.split("@")[1] for h in cfg["hosts"]))


def _app_pattern(port: int) -> str:
    """A pgrep pattern for the app; the [t] keeps it from matching the shell that runs the check itself."""
    return "[t]rack.py app --port %d" % port


def start_script(cfg: dict) -> str:
    """Runs on the server: update to the published main, then start the app unless it already runs."""
    d, pat = shlex.quote(cfg["dir"]), shlex.quote(_app_pattern(cfg["port"]))
    # the port goes in through $PORT so this script's own text never matches the pgrep pattern
    app = "PYTHONPATH=$HOME/%s/.deps setsid nohup python3 track.py app --port $PORT --no-open" % d
    return ("PORT=%d; cd ~/%s && git fetch -q origin && git merge -q --ff-only origin/main && mkdir -p trader/logs && "
            "if pgrep -f %s >/dev/null; then echo already; else "
            "%s >> trader/logs/app-stdout.log 2>&1 < /dev/null & echo started; fi; git rev-parse --short HEAD"
            % (cfg["port"], d, pat, app))


def stop_script(cfg: dict) -> str:
    pat = shlex.quote(_app_pattern(cfg["port"]))
    return ("P=$(pgrep -f %s); if [ -z \"$P\" ]; then echo none; exit 0; fi; kill -TERM $P; "
            "for i in $(seq 1 20); do sleep 0.5; pgrep -f %s >/dev/null || { echo stopped; exit 0; }; done; "
            "echo still-running" % (pat, pat))


def local_app_running(port: int, run: Run = subprocess.run) -> bool:
    """An app started on this Mac (not the tunnel) already holds the port."""
    return run(["pgrep", "-f", _app_pattern(port)], capture_output=True, text=True).returncode == 0


def port_busy(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def tunnel_open(host: str, run: Run = subprocess.run) -> bool:
    return SOCKET.exists() and run(["ssh", "-S", str(SOCKET), "-O", "check", host],
                                   capture_output=True, text=True).returncode == 0


def open_tunnel(host: str, port: int, run: Run = subprocess.run) -> None:
    if tunnel_open(host, run):
        return
    SOCKET.unlink(missing_ok=True)
    got = run(["ssh", *SSH_OPTS, "-M", "-S", str(SOCKET), "-fN", "-o", "ExitOnForwardFailure=yes",
               "-o", "ServerAliveInterval=30", "-L", "%d:127.0.0.1:%d" % (port, port), host],
              capture_output=True, text=True, timeout=30)
    if got.returncode != 0:
        raise RemoteError("The tunnel didn't open: %s" % (got.stderr.strip() or "unknown error"))


def close_tunnel(host: str, run: Run = subprocess.run) -> None:
    if SOCKET.exists():
        run(["ssh", "-S", str(SOCKET), "-O", "exit", host], capture_output=True, text=True)
        SOCKET.unlink(missing_ok=True)


def page_url(port: int) -> str:
    return "http://127.0.0.1:%d/workspace" % port


def wait_ready(port: int, tries: int = READY_TRIES, sleep: Callable[[float], None] = time.sleep) -> bool:
    for _ in range(tries):
        try:
            with urllib.request.urlopen(page_url(port), timeout=3) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass
        sleep(0.5)
    return False


def rsync_args(src: str, dest: str, extra: Sequence[str] = ()) -> list[str]:
    """Copies every file, compares by content (checksum), never deletes on the receiving side."""
    return ["rsync", "-a", "--checksum", *extra, "-e", "ssh " + " ".join(SSH_OPTS), src, dest]


def backup(host: str, cfg: dict, run: Run = subprocess.run) -> bool:
    """The server's trader/ folder copied back into this Mac's trader/ (nothing deleted here)."""
    src = "%s:%s/trader/" % (host, cfg["dir"])
    return run(rsync_args(src, str(ROOT / "trader") + "/"), capture_output=True, text=True,
               timeout=600).returncode == 0


def cmd_start(cfg: dict, run: Run = subprocess.run, out: Callable[[str], None] = print,
              browse: Callable[[str], object] = webbrowser.open) -> int:
    port = cfg["port"]
    if local_app_running(port, run):
        raise RemoteError("The tracker is already running on this Mac on port %d. Stop it first, so there is "
                          "only one copy of your data in use." % port)
    host = pick_host(cfg, run)
    if not MOVED.exists():
        out("Note: your data hasn't been moved to the server yet, so it starts with what's there.")
    if port_busy(port) and not tunnel_open(host, run):
        raise RemoteError("Something else on this Mac uses port %d." % port)
    got = _ssh(run, host, start_script(cfg), timeout=120)
    if got.returncode != 0:
        raise RemoteError("Couldn't start it on the server: %s" % (got.stderr.strip() or got.stdout.strip()))
    lines = got.stdout.split()
    out("Server %s: %s (code %s)" % (host.split("@")[1], "already running" if "already" in lines else "started",
                                     lines[-1] if lines else "?"))
    open_tunnel(host, port, run)
    if not wait_ready(port):
        raise RemoteError("The tunnel is open but the app didn't answer. Its log is trader/logs/app-stdout.log "
                          "on the server.")
    out("Open: %s" % page_url(port))
    browse(page_url(port))
    return 0


def cmd_stop(cfg: dict, run: Run = subprocess.run, out: Callable[[str], None] = print) -> int:
    host = pick_host(cfg, run)
    got = _ssh(run, host, stop_script(cfg))
    state = (got.stdout.split() or ["?"])[-1]
    out({"none": "It wasn't running on the server.", "stopped": "Stopped on the server.",
         "still-running": "It didn't stop on the server; try again in a minute."}.get(state, got.stdout.strip()))
    close_tunnel(host, run)
    if not MOVED.exists():
        out("No backup copied: your data hasn't been moved to the server yet (track.py remote move).")
    elif backup(host, cfg, run):
        out("Backup of your data copied to this Mac.")
    else:
        out("The backup copy failed; your data is still safe on the server.")
    return 0 if state != "still-running" else 1


def cmd_status(cfg: dict, run: Run = subprocess.run, out: Callable[[str], None] = print) -> int:
    host = pick_host(cfg, run)
    running = _ssh(run, host, "pgrep -f %s >/dev/null && echo yes || echo no"
                   % shlex.quote(_app_pattern(cfg["port"]))).stdout.strip() == "yes"
    out("Server %s: %s. Tunnel: %s." % (host.split("@")[1], "running" if running else "not running",
                                       "open" if tunnel_open(host, run) else "closed"))
    return 0


def cmd_open(cfg: dict, run: Run = subprocess.run, out: Callable[[str], None] = print,
             browse: Callable[[str], object] = webbrowser.open) -> int:
    host = pick_host(cfg, run)
    open_tunnel(host, cfg["port"], run)
    browse(page_url(cfg["port"]))
    out("Open: %s" % page_url(cfg["port"]))
    return 0


def cmd_move(cfg: dict, force: bool = False, run: Run = subprocess.run, out: Callable[[str], None] = print) -> int:
    """One time: this Mac's trader/ to the server. Refuses while either app runs, or if the server has data."""
    if local_app_running(cfg["port"], run):
        raise RemoteError("Stop the tracker on this Mac first, so nothing changes while it copies.")
    host = pick_host(cfg, run)
    d, pat = shlex.quote(cfg["dir"]), shlex.quote(_app_pattern(cfg["port"]))
    check = _ssh(run, host, "pgrep -f %s >/dev/null && echo running; test -e ~/%s/trader/journal.json && echo data; "
                 "true" % (pat, d)).stdout.split()
    if "running" in check:
        raise RemoteError("The tracker is running on the server; run stop first.")
    if "data" in check and not force:
        raise RemoteError("The server already has trading data. Add --force to overwrite it with this Mac's.")
    src, dest = str(ROOT / "trader") + "/", "%s:%s/trader/" % (host, cfg["dir"])
    if run(rsync_args(src, dest), capture_output=True, text=True, timeout=900).returncode:
        raise RemoteError("The copy failed; nothing was changed on this Mac.")
    same = run(rsync_args(src, dest, ["-n", "--itemize-changes"]), capture_output=True, text=True, timeout=900)
    if same.returncode or same.stdout.strip():
        raise RemoteError("The copy finished but doesn't match yet; run move again.")
    MOVED.write_text("%s %s\n" % (host, cfg["dir"]))
    out("Copied and checked: the server now has your data. Use remote start from now on.")
    return 0


def main(argv: Sequence[str]) -> int:
    commands = {"start": cmd_start, "stop": cmd_stop, "status": cmd_status, "open": cmd_open}
    what = argv[0] if argv else "status"
    try:
        cfg = load_config()
        if what == "move":
            return cmd_move(cfg, force="--force" in argv[1:])
        if what not in commands:
            print("Use: start, stop, status, open or move")
            return 2
        return commands[what](cfg)
    except RemoteError as e:
        print(e)
        return 1
    except subprocess.TimeoutExpired:
        print("The server took too long to answer; try again.")
        return 1
