"""Linux 4.4 regression checks, including two clients on a private tmux server."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cligrid
from test_cligrid_headless import ROOT, _free_display, _isolated_env


class ReleaseFeatures(unittest.TestCase):
    def test_replacement_not_selected(self):
        pane = SimpleNamespace(cmd="same", generation=1, dead=False, exited=False,
                               pending_fresh=False, spawned=True)
        rows = [(pane, cligrid.pane_ops.identity(pane), True)]
        for flag in ("dead", "exited", "pending_fresh", "spawned"):
            setattr(pane, flag, not getattr(pane, flag))
            self.assertFalse(cligrid.interaction.broadcast_targets(rows, [pane]))
            setattr(pane, flag, not getattr(pane, flag))
        pane.generation += 1
        self.assertFalse(cligrid.interaction.broadcast_targets(rows, [pane]))

    def test_failed_enter(self):
        pane = SimpleNamespace(name="one", term=None, send_text=Mock(return_value=False))
        result = cligrid.pane_ops.deliver([pane], lambda *_: True, "echo ok", True)
        self.assertEqual(result, ["one (Enter)"])

    def test_attention_wrap(self):
        a = SimpleNamespace(state="waiting", mark=None)
        b = SimpleNamespace(state="idle", mark="alert")
        c = SimpleNamespace(state="waiting", mark="activity")
        self.assertIs(cligrid.notifications.next_attention([a, b, c], a), c)
        self.assertIs(cligrid.notifications.next_attention([a, b, c], c), a)

    def test_cache(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, XDG_CACHE_HOME=tmp):
            root = cligrid.output.directory()
            for name in ("21-3.json", "21-4.json", "unrelated.json"):
                (root / name).touch()
            os.utime(root / "21-3.json", (1, 1))
            self.assertEqual(cligrid.output.clear_cache(86400), 1)
            self.assertEqual(cligrid.output.clear_cache(), 1)
            self.assertTrue((root / "unrelated.json").exists())

    def test_agent_and_resources(self):
        self.assertEqual(cligrid.agents.identify("/bin/codex.js"), "Codex")
        self.assertEqual(cligrid.agents.resources((1, 1, 1, 12), (1, 3, 2, 16)), "CPU 50% · 16 MiB")

    def test_snapshot_metadata(self):
        store = cligrid.workspace.migrate({"panes": [{"name": "X", "group": "Dev", "cwd": "/tmp"}]})
        entry = cligrid.flatten_config(store)["panes"][0]
        self.assertEqual(entry["group"], "Dev")
        self.assertEqual(entry["cwd"], "/tmp")


CHECK = r"""
import os, pty, time, subprocess
import cligrid as c
from gi.repository import Gtk, GLib

def pump(condition):
    until = time.monotonic() + 7
    while time.monotonic() < until:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        if condition():
            return
        time.sleep(.025)
    raise AssertionError(c.sessions.inventory())

app = c.CliGrid()
pump(lambda: all(p.spawned for p in app.panes))
app.toggle_view("dividers")
app.toggle_view("minimal")
app.toggle_view("monitor")
pump(lambda: app.panes[0].usage)
assert not app.panes[0].header.get_visible()
assert isinstance(app.panes[0].box.get_parent(), Gtk.Paned)
app.snapshot("snap")
assert "snap" in c.workspace.workspace_names(c.read_store())
master, slave = pty.openpty()
other = subprocess.Popen(["tmux", "attach", "-t", "=g1"], stdin=slave, stdout=slave,
                         stderr=slave, env=dict(os.environ, TERM="xterm"))
def clients(n):
    return c.sessions.inventory().get("g1", [""])[0] == str(n)
pump(lambda: clients(2))
app.create_preset("Research")
pump(lambda: clients(1) and all(p.spawned for p in app.panes))
assert other.poll() is None
app.switch_workspace("snap")
pump(lambda: clients(2) and all(p.spawned for p in app.panes))
assert other.poll() is None
def dismiss():
    for window in Gtk.Window.list_toplevels():
        if isinstance(window, Gtk.Dialog):
            window.response(Gtk.ResponseType.CLOSE)
    return False
for action in (app.overview, app.show_search_all,
               lambda: c.interaction.show_broadcast(app, c.paste_into_terminal)):
    GLib.timeout_add(250, dismiss)
    action()
os.close(master)
os.close(slave)
other.wait(timeout=3)
app.quitting = True
for pane in app.panes:
    c.sessions.retire(pane)
pump(lambda: clients(0))
app.win.disconnect_by_func(app.on_destroy)
app.win.destroy()
while Gtk.events_pending():
    Gtk.main_iteration_do(False)
c.Gdk.Display.get_default().sync()
"""


@unittest.skipUnless(shutil.which("broadwayd") and shutil.which("tmux"), "requires GTK and tmux")
class WorkspaceDesktop(unittest.TestCase):
    def test_external_client_survives(self):
        display = _free_display()
        self.assertIsNotNone(display)
        with tempfile.TemporaryDirectory() as tmp:
            env = _isolated_env(tmp, display, {"pane_count": 2, "banner": False})
            env["PYTHONPATH"] = ROOT
            server = subprocess.Popen(["broadwayd", f":{display}"], env=env, stdout=subprocess.DEVNULL)
            try:
                time.sleep(.3)
                result = subprocess.run([sys.executable, "-B", "-c", CHECK], cwd=tmp, env=env,
                                        timeout=30, capture_output=True, text=True, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn("CRITICAL", result.stderr)
            finally:
                subprocess.run(["tmux", "kill-server"], env=env, capture_output=True, timeout=3, check=False)
                server.terminate()
                server.wait(timeout=3)
