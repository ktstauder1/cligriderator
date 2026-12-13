"""Agent detection and optional Linux foreground-process resource sampling."""

import os
from pathlib import Path
import time

AGENTS = {"claude": "Claude", "codex": "Codex", "gemini": "Gemini",
          "hermes": "Hermes", "aider": "Aider", "opencode": "OpenCode"}


def identify(command):
    return AGENTS.get(os.path.basename(command or "").lower().split(".")[0], "")


def foreground(pid, command, monitor):
    """Read only process metadata. Never retain prompt or command arguments."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        group = int(stat[5])
        if group <= 0:
            return command, None
        root = Path(f"/proc/{group}")
        comm = (root / "comm").read_text().strip()
        if not identify(command):
            command = comm
        if comm in ("node", "python", "python3", "bun"):
            with (root / "cmdline").open("rb") as stream:
                args = stream.read(512).split(b"\0")
            if len(args) > 1 and identify(os.fsdecode(args[1])):
                command = os.fsdecode(args[1])
        if monitor:
            fields = (root / "stat").read_text().rsplit(")", 1)[1].split()
            seconds = (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
            rss = int(fields[21]) * os.sysconf("SC_PAGE_SIZE") / 1048576
            return command, ((group, fields[19]), time.monotonic(), seconds, rss)
    except (OSError, ValueError, IndexError):
        pass
    return command, None


def resources(old, new):
    if not new:
        return ""
    cpu = "…"
    if old and old[0] == new[0] and new[1] > old[1]:
        cpu = "%.0f%%" % (100 * max(0, new[2] - old[2]) / (new[1] - old[1]))
    return f"CPU {cpu} · {new[3]:.0f} MiB"
