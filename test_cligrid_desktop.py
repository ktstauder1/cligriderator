"""Real GTK history interaction and Bash capture on private Broadway/tmux sockets."""
import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_cligrid_headless import ROOT, _free_display, _isolated_env

CHECK = r'''
import os
import time
from types import SimpleNamespace
import cligrid
import cligrid_interaction as interaction
import cligrid_output as output
from gi.repository import Gdk, GLib, Gtk, Vte

def pump(until=lambda: False, seconds=3):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        if until():
            return
        time.sleep(.01)

output.run_tmux('new-session', '-d', '-s', 'audit', 'bash --noprofile --norc')
def send(text):
    output.run_tmux('send-keys', '-t', '=audit:', '-l', text)
    output.run_tmux('send-keys', '-t', '=audit:', 'Enter')
send("printf 'ancient-needle\\n'; seq 1 300")
pump(seconds=.5)
term = Vte.Terminal()
pane = SimpleNamespace(term=term, dead=False, app=SimpleNamespace(toast=lambda *a, **k: None))
history = interaction.HistoryView(pane, lambda: lambda: cligrid.tmux_capture('audit', 1000), 1000)
window = Gtk.Window()
pane.app.win = window
window.set_default_size(800, 500)
window.add(history.stack)
window.show_all()
history.on_rail(None, None, 0)
pump(lambda: 'ancient-needle' in history.text)
assert 'ancient-needle' in history.text, history.status.get_text()
pump(seconds=.3)
assert history.stack.get_visible_child_name() == 'history'
adj = history.scroller.get_vadjustment()
assert adj.get_upper() > adj.get_page_size(), (adj.get_upper(), adj.get_page_size())
history.on_key(history.view, SimpleNamespace(keyval=Gdk.KEY_End, state=0))
assert adj.get_value() > 0
history.on_key(history.view, SimpleNamespace(keyval=Gdk.KEY_Home, state=0))
assert adj.get_value() == 0
history.find.set_text('ancient-needle')
history.find_next(from_start=True)
assert history.view.get_buffer().get_selection_bounds()
history.on_key(history.view, SimpleNamespace(keyval=Gdk.KEY_Escape, state=0))
assert not history.opened
assert history.stack.get_visible_child_name() == 'live'
# Late responses cannot resurrect a closed snapshot.
history.loaded(history.generation - 1, 'late', None, 0, None, None)
assert history.stack.get_visible_child_name() == 'live'

# Real shell hook: command echo and next prompt must not leak into its output.
send(output.setup_command())
pump(seconds=.5)
send("printf 'captured-command-output\\n'")
pump(seconds=1)
try:
    text = output.last_output('audit')
except Exception:
    print(cligrid.tmux_capture('audit', 1000))
    raise
assert text.strip() == 'captured-command-output', repr(text)
send('false')
pump(seconds=.7)
assert output.last_output('audit') == ''
window.destroy()
print('GTK history scrollbar/keys/search/late-read and Bash output capture passed')
'''


@unittest.skipUnless(importlib.util.find_spec("gi"), "requires PyGObject")
@unittest.skipUnless(shutil.which("broadwayd") and shutil.which("tmux"), "GTK/tmux tools unavailable")
class DesktopInteractionTests(unittest.TestCase):
    def test_history_and_shell_capture(self):
        display = _free_display()
        self.assertIsNotNone(display, "No local Broadway port available")
        with tempfile.TemporaryDirectory(prefix="cligrid-interaction-") as tmp:
            env = _isolated_env(tmp, display)
            env["PYTHONPATH"] = ROOT
            server = subprocess.Popen(["broadwayd", ":%d" % display], env=env,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                import time
                time.sleep(.3)
                result = subprocess.run([sys.executable, "-c", CHECK], env=env, cwd=tmp,
                                        capture_output=True, text=True, timeout=25, check=False)
            finally:
                subprocess.run(["tmux", "kill-server"], env=env, capture_output=True,
                               timeout=3, check=False)
                server.terminate()
                server.wait(timeout=3)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
