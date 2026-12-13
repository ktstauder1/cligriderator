"""Regression tests for desktop interaction, without a desktop connection."""
import unittest
from unittest.mock import Mock

import cligrid


class SelectionTests(unittest.TestCase):
    def test_deselection_clears_cached_text(self):
        pane = cligrid.Pane.__new__(cligrid.Pane)
        pane._selection = "old"
        term = Mock()
        term.get_has_selection.return_value = False
        pane.on_selection(term)
        self.assertEqual(pane._selection, "")

    def test_old_selection_does_not_swallow_interrupt(self):
        app = cligrid.CliGrid.__new__(cligrid.CliGrid)
        app.prefix_armed = False
        app.keymap = cligrid.DEFAULT_KEYMAP
        app.active = Mock(_selection="old")
        app.active.term.get_has_selection.return_value = False
        app.win = Mock()
        app.win.get_focus.return_value = app.active.term
        event = Mock(keyval=ord("c"), state=cligrid.Gdk.ModifierType.CONTROL_MASK)
        self.assertFalse(app.on_key(None, event))
        app.active.copy_text.assert_not_called()

    def test_paste_never_falls_back_to_raw_input(self):
        term = Mock()
        term.paste_text.side_effect = TypeError("unavailable")
        self.assertFalse(cligrid.paste_into_terminal(term, "echo one\necho two\n"))
        term.feed_child.assert_not_called()

    def test_successful_gtk_copy_does_not_launch_external_process(self):
        runner = Mock()
        self.assertTrue(cligrid.write_clipboard("text", clipboard=Mock(), runner=runner))
        runner.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class HistoryAndBroadcastTests(unittest.TestCase):
    def test_search_covers_old_lines_and_preserves_exact_positions(self):
        from cligrid_interaction import history_matches
        text = "ancient NEEDLE\n" + "normal\n" * 100 + "needle again"
        matches = history_matches([("pane", text)], "needle")
        self.assertEqual([(row[0], row[1]) for row in matches], [("pane", 0), ("pane", 101)])

    def test_broadcast_excludes_changed_or_removed_sessions(self):
        from cligrid_interaction import broadcast_targets
        active = Mock(cmd="old", dead=False, pending_fresh=False, exited=False, spawned=True, generation=1)
        changed = Mock(cmd="new", dead=False, pending_fresh=False, exited=False, spawned=True, generation=1)
        removed = Mock(cmd="old", dead=False)
        rows = [(active, ("old", 1), True), (changed, ("old", 1), True), (removed, ("old", 1), True)]
        self.assertEqual(broadcast_targets(rows, [active, changed]), [active])

    def test_fixed_and_minimum_font_preferences_survive_workspace_switch(self):
        import cligrid_workspace as ws
        cfg = ws.migrate({"font_size": 11})
        cfg, name = ws.add_preset(cfg, "Research", "/tmp")
        selected = cligrid.flatten_config(ws.set_active(cfg, name))
        self.assertFalse(selected["auto_font"])
        self.assertEqual(selected["font_size"], 12)
        self.assertEqual(selected["cwd"], "/tmp")
        self.assertEqual(cligrid.flatten_config(cfg)["font_size"], 11)

    def test_presets_do_not_reuse_sessions(self):
        import cligrid_workspace as ws
        cfg = ws.migrate({})
        cfg, first = ws.add_preset(cfg, "Coding", "/tmp")
        cfg, second = ws.add_preset(cfg, "Coding", "/tmp")
        self.assertNotEqual(first, second)
        commands = [p["cmd"] for w in cfg["workspaces"] for p in w["panes"]]
        self.assertEqual(len(commands), len(set(commands)))


class CommandOutputTests(unittest.TestCase):
    def test_command_capture_accounts_for_scrolled_rows(self):
        from cligrid_output import capture_range
        self.assertEqual(capture_range((50, 20, 0, 1000), (60, 23, 0, 1000)), (10, 22))

    def test_partial_line_is_included(self):
        from cligrid_output import capture_range
        self.assertEqual(capture_range((50, 20, 0, 1000), (50, 20, 5, 1000)), (20, 20))

    def test_empty_command_output(self):
        from cligrid_output import capture_range
        self.assertIsNone(capture_range((50, 20, 0, 1000), (50, 20, 0, 1000)))

    def test_full_history_refuses_to_guess(self):
        from cligrid_output import capture_range
        with self.assertRaises(ValueError):
            capture_range((1000, 20, 0, 1000), (1000, 22, 0, 1000))

    def test_hook_preserves_prompt_command_and_status(self):
        from cligrid_output import bash_hook
        hook = bash_hook()
        self.assertIn('PROMPT_COMMAND=(_cligrid_capture_finish "${PROMPT_COMMAND[@]}")', hook)
        self.assertIn('return "$result"', hook)
        self.assertNotIn("@@RUN@@", hook)
