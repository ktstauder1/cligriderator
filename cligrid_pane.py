"""Pane identity and delivery checks shared by interactive commands."""


def identity(pane):
    return (pane.cmd, pane.generation)


def available(pane):
    return pane.spawned and not (pane.dead or pane.exited or pane.pending_fresh)


def deliver(panes, paste, text, execute):
    failures = []
    for pane in panes:
        if not paste(pane.term, text.rstrip("\r\n") if execute else text):
            failures.append(pane.name + " (paste)")
        elif execute and not pane.send_text("", enter=True):
            failures.append(pane.name + " (Enter)")
    return failures
