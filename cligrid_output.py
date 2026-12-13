"""Opt-in Bash command boundaries, stored privately and read through tmux.

No prompt guessing: PS0 records the cursor before a command and PROMPT_COMMAND
captures its output before the next prompt. A full history ring is refused
because tmux's history_size no longer gives a reliable line offset there.
"""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time


def run_tmux(*args):
    result = subprocess.run(["tmux", *args], capture_output=True, text=True,
                            timeout=3, check=False)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "tmux command failed")
    return result.stdout


def directory():
    root = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "cligrid" / "commands"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def pane_key(pane):
    if not pane.startswith("%") or not pane[1:].isdigit():
        raise ValueError("Invalid tmux pane")
    # pane IDs are reused after a server restart; include the server PID.
    server = run_tmux("display-message", "-p", "-t", pane, "#{pid}").strip()
    return server + "-" + pane[1:]


def cursor(pane):
    raw = run_tmux("display-message", "-p", "-t", pane,
                   "#{history_size} #{cursor_y} #{cursor_x} #{history_limit}")
    return tuple(int(item) for item in raw.split())


def capture_range(before, after):
    history, row, _column, limit = before
    now, end, column, _limit = after
    if history >= limit or now >= limit or now < history:
        raise ValueError("History rolled over; last command output cannot be identified reliably")
    start = history + row - now
    end = end if column else end - 1
    return (start, end) if end >= start else None


def write_private(path, data):
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(data, stream)
    os.replace(temporary, path)


def record(phase, status=0):
    pane = os.environ.get("TMUX_PANE", "")
    key = pane_key(pane)
    root = directory()
    start = root / (key + "-start.json")
    output = root / (key + ".json")
    if phase == "start":
        write_private(start, {"cursor": cursor(pane)})
        write_private(output, {"error": "Command still running"})
        return
    if not start.exists():
        return
    try:
        before = json.loads(start.read_text())["cursor"]
        bounds = capture_range(before, cursor(pane))
        text = run_tmux("capture-pane", "-p", "-J", "-t", pane,
                        "-S", str(bounds[0]), "-E", str(bounds[1])) if bounds else ""
        data = {"text": text, "exit_status": int(status), "captured_at": time.time()}
    except (ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        data = {"error": str(exc)}
    write_private(output, data)
    start.unlink(missing_ok=True)


def last_output(target):
    pane = run_tmux("display-message", "-p", "-t", "=" + target + ":", "#{pane_id}").strip()
    path = directory() / (pane_key(pane) + ".json")
    if not path.exists():
        raise ValueError("Enable Bash command capture in the pane menu, then run a command")
    data = json.loads(path.read_text())
    if data.get("error"):
        raise ValueError(data["error"])
    return data["text"]


def bash_hook():
    command = shlex.quote(sys.executable) + " " + shlex.quote(os.path.abspath(__file__))
    return '''# Cli Griderator: scoped to this Bash session, never edits .bashrc.
if [[ -n ${BASH_VERSION-} && -n ${TMUX_PANE-} && -z ${_CLIGRID_CAPTURE_ENABLED-} ]]; then
    _CLIGRID_CAPTURE_ENABLED=1
    _cligrid_capture_finish() {
        local result=$?
        @@RUN@@ finish "$result" >/dev/null 2>&1
        return "$result"
    }
    PS0=${PS0-}'$(@@RUN@@ start >/dev/null 2>&1)'
    PROMPT_COMMAND=(_cligrid_capture_finish "${PROMPT_COMMAND[@]}")
fi
'''.replace("@@RUN@@", command)


def setup_command():
    return "source <(%s %s bash-hook)" % (shlex.quote(sys.executable), shlex.quote(os.path.abspath(__file__)))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "bash-hook":
        print(bash_hook())
    elif len(sys.argv) > 1 and sys.argv[1] in ("start", "finish"):
        record(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else 0)


def clear_cache(max_age=0):
    """Remove only command snapshots belonging to this cache, never unrelated files."""
    import re
    cutoff = time.time() - max_age
    count = 0
    for path in directory().glob("*.json"):
        if not re.fullmatch(r"\d+-\d+(-start)?\.json", path.name):
            continue
        try:
            if path.lstat().st_mtime <= cutoff:
                path.unlink()
                count += 1
        except FileNotFoundError:
            continue
    return count
