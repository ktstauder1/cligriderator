"""Read-only tmux inventory and workspace client lifecycle."""

import subprocess


def inventory():
    """One query across the server. Include only each session's active pane."""
    fields = ("session_name", "session_attached", "pane_pid", "pane_current_command",
              "window_active", "pane_active", "pane_current_path")
    result = subprocess.run(["tmux", "list-panes", "-a", "-F",
                             "\t".join("#{" + field + "}" for field in fields)],
                            capture_output=True, text=True, errors="replace", timeout=3, check=False)
    if result.returncode and "no server running" not in result.stderr:
        raise RuntimeError(result.stderr.strip() or "tmux unavailable")
    sessions = {}
    for line in result.stdout.splitlines():
        row = line.split("\t", 6)
        if len(row) == 7 and row[4:6] == ["1", "1"] and row[2].isdigit():
            sessions[row[0]] = (row[1], int(row[2]), row[3], row[6])
    return sessions


def retire(pane):
    # Closing this VTE's PTY releases just its child client. Other terminals
    # attached to the same server session must stay connected.
    pane.dead = True
    pane.history.close()
    pane.box.destroy()
