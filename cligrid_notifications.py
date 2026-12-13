"""Attention routing and in-memory activity records, without terminal contents."""

import time
from collections import deque


def next_attention(order, active):
    start = order.index(active) + 1 if active in order else 0
    ring = order[start:] + order[:start]
    for match in (lambda p: p.state == "waiting", lambda p: p.mark == "alert",
                  lambda p: p.mark == "activity"):
        for pane in ring:
            if match(pane):
                return pane
    return None


class Timeline:
    def __init__(self):
        self.entries = deque(maxlen=200)
        self.stalled = set()

    def record(self, name, event):
        self.entries.appendleft(f"{time.strftime('%H:%M:%S')}   {name}   ·   {event}")

    def observe(self, pane, now):
        quiet = (pane.state == "running" and pane.output_at
                 and now - max(pane.state_since, pane.output_at) >= 120_000_000)
        if quiet and pane not in self.stalled:
            self.record(pane.name, "No output for 2 min")
            self.stalled.add(pane)
        elif not quiet:
            self.stalled.discard(pane)
