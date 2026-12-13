"""Desktop clipboard and read-only history. Workers never touch GTK widgets."""
import os
import shutil
import subprocess
import tempfile
import threading

import cligrid_pane as pane_ops
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402


def background(work, done):
    """Deliver one result/error on the main loop, never from the worker."""
    def run():
        try:
            result, error = work(), None
        except Exception as exc:
            result, error = None, str(exc)

        def deliver():
            done(result, error)
            return False
        GLib.idle_add(deliver)
    threading.Thread(target=run, daemon=True).start()


def request_clipboard(done):
    """Read GTK asynchronously; use the optional Wayland helper off-thread."""
    def received(_clip, text, *_data):
        if text is not None:
            done(text)
        elif shutil.which("wl-paste"):
            def read():
                result = subprocess.run(["wl-paste", "--no-newline"], capture_output=True,
                                        text=True, timeout=2, check=True)
                return result.stdout
            background(read, lambda value, error: done(value or ""))
        else:
            done("")
    display = Gdk.Display.get_default()
    if display is None:
        received(None, None)
        return
    Gtk.Clipboard.get_for_display(display, Gdk.SELECTION_CLIPBOARD).request_text(received, None)


def copy_text(text):
    display = Gdk.Display.get_default()
    if display is None:
        return False
    Gtk.Clipboard.get_for_display(display, Gdk.SELECTION_CLIPBOARD).set_text(text, -1)
    return True


def button(label, action, tooltip=None):
    widget = Gtk.Button(label=label)
    widget.connect("clicked", lambda *_: action())
    widget.set_tooltip_text(tooltip or label)
    widget.get_accessible().set_name(label)
    return widget


class HistoryView:
    """An inline tmux-history snapshot with standard selection and a scrollbar.

    Snapshot reads do not enter tmux copy mode, steal input, or alter its mouse
    configuration. A generation prevents a late read from replacing a new view.
    """
    def __init__(self, pane, capture, limit):
        self.pane, self.capture, self.limit = pane, capture, limit
        self.generation = 0
        self.opened = False
        self.text = ""
        self.stack = Gtk.Stack()
        live = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        live.pack_start(pane.term, True, True, 0)
        self.rail_adjustment = Gtk.Adjustment(value=90, lower=0, upper=100,
                                             step_increment=1, page_increment=10, page_size=10)
        rail = Gtk.Scrollbar(orientation=Gtk.Orientation.VERTICAL, adjustment=self.rail_adjustment)
        rail.set_tooltip_text("Drag to browse tmux history; Esc returns to the live terminal")
        rail.get_accessible().set_name("Browse tmux history")
        rail.connect("change-value", self.on_rail)
        live.pack_end(rail, False, False, 0)
        self.stack.add_named(live, "live")
        reader = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        bar = Gtk.Box(spacing=4)
        bar.pack_start(button("Live · Esc", self.close), False, False, 0)
        bar.pack_start(button("Refresh", lambda: self.open()), False, False, 0)
        bar.pack_start(button("Copy", self.copy_selection), False, False, 0)
        bar.pack_start(button("Save…", self.save), False, False, 0)
        bar.pack_start(button("Editor", self.editor), False, False, 0)
        reader.pack_start(bar, False, False, 0)
        self.find = Gtk.SearchEntry()
        self.find.set_placeholder_text("Find in captured history · Enter for next")
        self.find.connect("activate", lambda *_: self.find_next())
        reader.pack_start(self.find, False, False, 0)
        self.status = Gtk.Label(xalign=0)
        self.status.set_ellipsize(3)
        reader.pack_start(self.status, False, False, 0)
        self.view = Gtk.TextView(editable=False, monospace=True, cursor_visible=False)
        self.view.set_wrap_mode(Gtk.WrapMode.NONE)
        self.view.get_accessible().set_name("Terminal history, read only")
        self.view.connect("key-press-event", self.on_key)
        self.find.connect("key-press-event", self.on_key)
        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.ALWAYS)
        self.scroller.add(self.view)
        reader.pack_start(self.scroller, True, True, 0)
        self.stack.add_named(reader, "history")
        self.stack.set_visible_child_name("live")

    def on_rail(self, _rail, _scroll, value):
        self.open(fraction=max(0, min(1, value / 90)))
        return True

    def open(self, fraction=1.0, needle=None, line=None):
        if self.opened:
            # Explicit refresh invalidates the previous read as well.
            self.generation += 1
        self.opened = True
        self.generation += 1
        generation = self.generation
        self.stack.set_visible_child_name("history")
        self.status.set_text("Loading history… terminal keeps running")
        self.view.grab_focus()
        target = self.capture()
        background(target, lambda value, error: self.loaded(
            generation, value, error, fraction, needle, line))

    def loaded(self, generation, value, error, fraction, needle, line):
        if generation != self.generation or self.pane.dead or not self.opened:
            return
        if error:
            self.status.set_text("Could not load history: " + error)
            return
        self.text = value or ""
        buffer = self.view.get_buffer()
        buffer.set_text(self.text)
        count = buffer.get_line_count()
        self.status.set_text("Snapshot · %d lines · limit %d · Live continues" % (count, self.limit))
        row = line if line is not None else round(max(0, count - 1) * fraction)
        iterator = buffer.get_iter_at_line(max(0, min(count - 1, row)))
        buffer.place_cursor(iterator)
        mark = buffer.create_mark(None, iterator, True)

        def position():
            if self.opened and generation == self.generation:
                self.view.scroll_to_mark(mark, 0, True, 0, fraction)
            buffer.delete_mark(mark)
            return False
        GLib.idle_add(position)
        if needle:
            self.find.set_text(needle)
            self.find_next(from_start=line is None)

    def close(self):
        self.opened = False
        self.generation += 1
        self.stack.set_visible_child_name("live")
        if not self.pane.dead:
            self.pane.term.grab_focus()

    def on_key(self, widget, event):
        key = Gdk.keyval_name(event.keyval)
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if key == "Escape":
            self.close()
            return True
        if ctrl and key.lower() == "f":
            self.find.grab_focus()
            return True
        if ctrl and key.lower() == "c":
            self.copy_selection()
            return True
        if widget is self.find:
            return False
        adjustment = self.scroller.get_vadjustment()
        amounts = {"Up": -24, "Down": 24, "Page_Up": -adjustment.get_page_size() * .9,
                   "Page_Down": adjustment.get_page_size() * .9,
                   "Home": -adjustment.get_upper(), "End": adjustment.get_upper()}
        if key in amounts:
            maximum = max(0, adjustment.get_upper() - adjustment.get_page_size())
            adjustment.set_value(max(0, min(maximum, adjustment.get_value() + amounts[key])))
            return True
        return False

    def find_next(self, from_start=False):
        text = self.find.get_text()
        if not text:
            return
        buffer = self.view.get_buffer()
        start = buffer.get_start_iter() if from_start else buffer.get_iter_at_mark(buffer.get_insert())
        flags = Gtk.TextSearchFlags.CASE_INSENSITIVE | Gtk.TextSearchFlags.TEXT_ONLY
        match = start.forward_search(text, flags, None)
        if not match:
            match = buffer.get_start_iter().forward_search(text, flags, None)
        if match:
            buffer.select_range(match[1], match[0])
            self.view.scroll_to_iter(match[0], .1, False, 0, 0)
        else:
            self.status.set_text("No match in this snapshot")

    def copy_selection(self):
        buffer = self.view.get_buffer()
        bounds = buffer.get_selection_bounds()
        text = buffer.get_text(*bounds, True) if bounds else self.text
        if text:
            copy_text(text)
            self.pane.app.toast("Copied selection" if bounds else "Copied history")

    def save(self):
        dialog = Gtk.FileChooserDialog(title="Save terminal output", transient_for=self.pane.app.win,
                                       action=Gtk.FileChooserAction.SAVE)
        dialog.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Save", Gtk.ResponseType.OK)
        dialog.set_current_name("terminal-output.txt")
        dialog.set_do_overwrite_confirmation(True)
        if dialog.run() == Gtk.ResponseType.OK:
            try:
                with open(dialog.get_filename(), "w", encoding="utf-8") as stream:
                    stream.write(self.text)
                self.pane.app.toast("Output saved")
            except OSError as exc:
                self.pane.app.toast("Could not save output", detail=str(exc), kind="error")
        dialog.destroy()

    def editor(self):
        # Private files stay in the app cache so an editor may open them later.
        directory = os.path.join(GLib.get_user_cache_dir(), "cligrid", "exports")
        os.makedirs(directory, mode=0o700, exist_ok=True)
        try:
            fd, path = tempfile.mkstemp(prefix="output-", suffix=".txt", dir=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(self.text)
            Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(path).get_uri(), None)
        except (OSError, GLib.Error) as exc:
            self.pane.app.toast("Could not open editor", detail=str(exc), kind="error")


def broadcast_targets(rows, current):
    """Reject removed, restarted, or workspace-switched targets before sending."""
    return [pane for pane, command, selected in rows
            if selected and pane in current and pane_ops.available(pane)
            and pane_ops.identity(pane) == command]


def show_broadcast(app, paste):
    dialog, body = app.new_dialog(
        "Broadcast composer", "Choose panes. Execute also sends Enter.", width=640)
    targets = []
    target_box = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE)
    for pane in app.order:
        check = Gtk.CheckButton(label="%d · %s" % (app.position_of(pane) + 1, pane.name))
        check.set_active(pane is app.active)
        target_box.add(check)
        targets.append((pane, pane_ops.identity(pane), check))
    groups = Gtk.ComboBoxText()
    groups.append_text("Choose panes manually")
    groups.append_text("All available panes")
    names = [app.config["panes"][p.slot].get("group", "") for p in app.order]
    choices = sorted(set(filter(None, names)))
    for name in choices:
        groups.append_text("Group · " + name)
    groups.set_active(0)

    def select(combo):
        index = combo.get_active()
        if index > 0:
            for (pane, _, check), name in zip(targets, names):
                check.set_active(pane_ops.available(pane) and (index == 1 or name == choices[index - 2]))

    groups.connect("changed", select)
    body.pack_start(groups, False, False, 0)
    body.pack_start(target_box, False, False, 0)
    view = Gtk.TextView(monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
    view.get_accessible().set_name("Text to broadcast")
    scroll = Gtk.ScrolledWindow()
    scroll.set_min_content_height(200)
    scroll.add(view)
    body.pack_start(scroll, True, True, 0)
    status = Gtk.Label(label="Select at least one pane", xalign=0)
    body.pack_start(status, False, False, 0)
    closed = [False]
    dialog.connect("destroy", lambda *_: closed.__setitem__(0, True))

    def from_clipboard():
        request_clipboard(lambda text: None if closed[0] else view.get_buffer().set_text(text))
    body.pack_start(button("Insert clipboard", from_clipboard), False, False, 0)
    dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
    dialog.add_button("Paste only", 1)
    dialog.add_button("Execute…", 2)
    dialog.set_default_response(Gtk.ResponseType.CANCEL)
    dialog.show_all()
    while True:
        response = dialog.run()
        if response not in (1, 2):
            break
        rows = [(p, cmd, check.get_active()) for p, cmd, check in targets]
        chosen = broadcast_targets(rows, app.panes)
        buffer = view.get_buffer()
        text = buffer.get_text(*buffer.get_bounds(), True)
        if not text or not chosen:
            status.set_text("Enter text and select at least one available pane.")
            continue
        if len(chosen) != sum(selected for _p, _c, selected in rows):
            status.set_text("A selected session changed. Close and reopen the composer.")
            continue
        if response == 2:
            confirm, _ = app.new_dialog("Execute in %d panes?" % len(chosen),
                                       "Destinations: " + ", ".join(p.name for p in chosen))
            app.add_actions(confirm, "Execute", default_ok=False)
            if not app.run_dialog(confirm):
                continue
        if chosen != broadcast_targets(rows, app.panes):
            status.set_text("Destinations changed; nothing sent.")
            continue
        errors = pane_ops.deliver(chosen, paste, text, response == 2)
        app.toast("%s in %d of %d panes" % ("Sent Enter" if response == 2 else "Pasted",
                                            len(chosen) - len(errors), len(chosen)),
                  kind="warn" if errors else "success", detail=", ".join(errors))
        break
    dialog.destroy()


def history_matches(snapshots, needle):
    """Keep exact snapshot line numbers so Go resolves the selected match."""
    lowered = needle.casefold()
    if not lowered:
        return []
    return [(pane, number, line) for pane, text in snapshots
            for number, line in enumerate(text.splitlines()) if lowered in line.casefold()]


def show_search(app):
    dialog, body = app.new_dialog("Search every pane", "Search captured history. Enter to search.", width=720)
    entry = Gtk.SearchEntry()
    body.pack_start(entry, False, False, 0)
    summary = Gtk.Label(xalign=0)
    body.pack_start(summary, False, False, 0)
    results = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    scroll = Gtk.ScrolledWindow()
    scroll.set_min_content_height(300)
    scroll.add(results)
    body.pack_start(scroll, True, True, 0)
    generation = [0]
    found = []
    offset = [0]
    snapshots = {}
    identities = {}
    query = [""]

    def go(pane, row, needle):
        if pane not in app.panes or identities.get(pane) != pane_ops.identity(pane):
            summary.set_text("Session changed. Search again.")
            return
        if not pane.dead:
            app.set_active(pane)
            # Keep the searched snapshot: output may have advanced since Search.
            pane.history.opened = True
            pane.history.generation += 1
            pane.history.stack.set_visible_child_name("history")
            pane.history.loaded(pane.history.generation, snapshots[pane], None, .5, needle, row)
            dialog.response(Gtk.ResponseType.CLOSE)

    def page():
        for child in results.get_children():
            results.remove(child)
        for pane, number, line in found[offset[0]:offset[0] + 50]:
            row = Gtk.Box(spacing=8)
            label = Gtk.Label(label="%s : %d  %s" % (pane.name, number + 1, line[:180]), xalign=0)
            label.set_ellipsize(3)
            label.set_selectable(True)
            row.pack_start(label, True, True, 0)
            row.pack_end(button("Go", lambda p=pane, n=number: go(p, n, query[0])), False, False, 0)
            results.pack_start(row, False, False, 0)
        summary.set_text("%d matches · showing %d–%d" % (
            len(found), offset[0] + 1 if found else 0, min(len(found), offset[0] + 50)))
        results.show_all()

    def turn(step):
        offset[0] = max(0, min(max(0, (len(found) - 1) // 50 * 50), offset[0] + step * 50))
        page()
    navigation = Gtk.Box(spacing=8)
    navigation.pack_start(button("Previous", lambda: turn(-1)), False, False, 0)
    navigation.pack_start(button("Next", lambda: turn(1)), False, False, 0)
    navigation.pack_start(button("Copy results", lambda: copy_text("\n".join(
        "%s:%d: %s" % (p.name, n + 1, line) for p, n, line in found))), False, False, 0)
    body.pack_start(navigation, False, False, 0)

    def search(*_):
        generation[0] += 1
        current = generation[0]
        needle = entry.get_text().strip()
        found.clear()
        snapshots.clear()
        offset[0] = 0
        page()
        if not needle:
            return
        query[0] = needle
        identities.update((p, pane_ops.identity(p)) for p in app.order)
        captures = [(p, p.history_capture()) for p in app.order]
        summary.set_text("Searching history…")

        def collect():
            captured = []
            skipped = 0
            for pane, capture in captures:
                if current != generation[0]:
                    return None
                try:
                    captured.append((pane, capture()))
                except (OSError, RuntimeError, subprocess.SubprocessError):
                    skipped += 1
            return captured, history_matches(captured, needle), skipped

        def completed(value, error):
            if current != generation[0]:
                return
            if error:
                summary.set_text("Search failed: " + error)
                return
            snapshots.clear()
            captured, matches, skipped = value
            snapshots.update(captured)
            found[:] = matches
            offset[0] = 0
            page()
            if skipped:
                summary.set_text(summary.get_text() + f" · {skipped} unavailable")
        background(collect, completed)
    entry.connect("activate", search)
    app.add_actions(dialog, "Close", cancel=None)
    dialog.show_all()
    dialog.run()
    generation[0] += 1
    dialog.destroy()


def clipboard_test(app):
    dialog, body = app.new_dialog(
        "Clipboard test", "This test replaces your clipboard with a sample. "
        "Paste it into another desktop app to check interoperability.", width=480)
    result = Gtk.Label(label="Ready", xalign=0)
    result.set_selectable(True)
    body.pack_start(result, False, False, 0)
    closed = [False]
    dialog.connect("destroy", lambda *_: closed.__setitem__(0, True))
    sample = "CLIgriderator clipboard: café → 日本語\nSecond line"

    def run():
        if not copy_text(sample):
            result.set_text("No desktop clipboard available")
            return

        def received(text):
            if not closed[0]:
                result.set_text("Round-trip passed · now try an external app" if text == sample
                                else "Round-trip failed")
        request_clipboard(received)
    body.pack_start(button("Copy sample and test", run), False, False, 0)
    app.add_actions(dialog, "Close", cancel=None)
    app.run_dialog(dialog)


def attach_cells(grid, cells, resolve, dividers):
    """Resizable rows retain the underlying grid's vertical scroll geometry."""
    rows = {}
    for cell in cells:
        pane = resolve(cell)
        if pane is None:
            continue
        if not dividers or any(c.get("rowspan", 1) > 1 for c in cells):
            grid.attach(pane.box, cell["col"], cell["row"], cell["span"], cell.get("rowspan", 1))
        else:
            rows.setdefault(cell["row"], []).append((cell["col"], pane.box))
    for number, row in rows.items():
        boxes = [box for _, box in sorted(row)]
        child = boxes.pop()
        count = 1
        while boxes:
            split = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, wide_handle=True)
            split.pack1(boxes.pop(), True, False)
            split.pack2(child, True, False)
            count += 1
            split.connect("size-allocate", initial_split, count)
            child = split
        grid.attach(child, 0, number, 6, 1)


def initial_split(split, allocation, count):
    if allocation.width > 100 and not split.get_property("position-set"):
        split.set_position(allocation.width // count)


def overview(app, target, store, inventory):
    dialog, body = app.new_dialog("Workspace overview", "Select a pane to focus it.", width=640)
    tabs = Gtk.Notebook()
    body.pack_start(tabs, True, True, 0)
    closed = [False]

    def tab(title):
        scroll = Gtk.ScrolledWindow()
        scroll.set_min_content_height(320)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        scroll.add(box)
        tabs.append_page(scroll, Gtk.Label(label=title))
        return box

    panes = tab("Panes")
    events = tab("Activity")
    sessions = tab("Sessions")

    def focus(pane):
        if pane in app.panes:
            dialog.response(Gtk.ResponseType.CLOSE)
            app.set_active(pane)

    for i, pane in enumerate(app.order, 1):
        group = app.config["panes"][pane.slot].get("group", "")
        label = "   ·   ".join(filter(None, (str(i), pane.name, group, pane.agent, pane.state, pane.usage)))
        panes.pack_start(button(label, lambda p=pane: focus(p)), False, False, 0)
    for event in app.timeline.entries or ["No activity yet"]:
        events.pack_start(Gtk.Label(label=event, xalign=0), False, False, 0)

    known = {target(p["cmd"], p["name"]) for ws in store["workspaces"] for p in ws["panes"]}
    visible = {target(p.cmd, p.name): p for p in app.order}
    status = Gtk.Label(label="Reading tmux sessions…", xalign=0)
    sessions.pack_start(status, False, False, 0)

    def loaded(value, error):
        if closed[0]:
            return
        if error:
            status.set_text(error)
            return
        status.set_text("Unlisted sessions may belong to other applications.")
        for name in sorted((known - {None}) | set(value)):
            clients = value[name][0] if name in value else None
            state = "Missing" if clients is None else ("Detached" if clients == "0" else "Attached")
            if name not in known:
                state += " · Unlisted"
            row = Gtk.Box(spacing=5)
            row.pack_start(Gtk.Label(label=f"{name} · {state}", xalign=0), True, True, 0)
            pane = visible.get(name)
            if pane and pane.exited and not pane.dead:
                row.pack_end(button("Reconnect", lambda p=pane: reconnect(p)), False, False, 0)
            elif clients == "0":
                row.pack_end(button("Copy attach command", lambda n=name: copy_attach(n)), False, False, 0)
            sessions.pack_start(row, False, False, 0)
        sessions.show_all()

    def copy_attach(name):
        import shlex
        copy_text("tmux attach-session -t " + shlex.quote("=" + name))
        status.set_text("Attach command copied")

    def reconnect(pane):
        if pane in app.panes and pane.exited and not pane.dead:
            pane.restart()
            focus(pane)

    background(inventory, loaded)
    app.add_actions(dialog, "Close", cancel=None)
    dialog.show_all()
    dialog.run()
    closed[0] = True
    dialog.destroy()
