"""The full-screen console, `splash tui`: five screens over one state, drawn
as a Frame (render.py) that curses puts on the terminal and --dump prints.
Keys arrive as names ("up", "enter", "q"), so the console runs the same
under curses, under a test and in a dump.

Nothing it shows is computed twice: the server's state is runtime.state's,
the options form.fields', the command line form.command_line's, and a start
or stop runtime's, the same calls `splash status`, `start` and `stop` make.
Edits change a draft of the profile; only a save writes the settings."""

from __future__ import annotations

import collections
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .. import paths
from . import config as settings
from . import engines, form, inventory, logs, piconfig, render, runtime
from .render import (
    ACCENT,
    ACCENT_STRONG,
    DIM,
    ERROR,
    FOCUS,
    PLAIN,
    SELECTED,
    STRONG,
)

TABS = (
    ("status", "Status"),
    ("options", "Options"),
    ("profiles", "Profiles"),
    ("logs", "Logs"),
    ("models", "Models"),
)
# The smallest terminal every screen fits: 60 columns by 16 rows.
MIN_WIDTH, MIN_HEIGHT = 60, 16
# The lines the log screen keeps, the oldest dropped first: 10000, at most a
# few megabytes.
LOG_LINES = 10000
# Seconds between reads of the server's state, and of the installed models,
# which a start or stop changes.
STATE_SECONDS = 1.0
INVENTORY_SECONDS = 15.0
# Seconds between probes of LM Studio: two runs of `lms` of 0.2 s each, so
# no more often than every 3 s.
ENGINE_SECONDS = 3.0
# The library rows the Models screen shows before space shows them all:
# 3, which leaves the loaded and the profiles in view on 80 by 24.
LIBRARY_PREVIEW = 3
# Seconds a message stays on the rule above the keys.
MESSAGE_SECONDS = 6.0
# The phases of a start, as the serve record names them, and the dot each
# is shown with.
DOTS = {
    "ready": ("●", ACCENT),
    "failed": ("✕", ERROR),
    "stopped": ("○", DIM),
}
STARTING_DOT = ("◐", ACCENT)


def phase_dot(phase):
    return DOTS.get(phase, STARTING_DOT)


def number_text(value, digits=0):
    if value is None:
        return "—"
    return f"{value:,.{digits}f}"


def draft_label(value):
    """A draft as a column shows it: the repository a Hub cache snapshot
    holds, named by its folder (models--OWNER--NAME), else the folder's or
    repository's own name."""
    path = Path(value)
    if path.is_absolute() and path.parent.name == "snapshots":
        folder = path.parent.parent.name
        if folder.startswith("models--"):
            return folder.removeprefix("models--").replace("--", "/")
    return value if not path.is_absolute() else path.name


def copy_to_clipboard(text):
    """Put `text` on the pasteboard; whether it could."""
    if not shutil.which("pbcopy"):
        return False
    try:
        subprocess.run(["pbcopy"], input=text, text=True, timeout=2, check=True)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


# The rows of the Models screen, one model each, of either engine: its
# state, as the STATE column words it.
RESIDENT = "resident"  # Splash's server holds it
LOADED = "loaded"  # LM Studio holds it
PROFILE = "profile"  # a profile names it; nothing holds it
INSTALLED = "installed"  # Splash has it installed; no profile names it
LIBRARY = "library"  # in LM Studio's library; nothing holds it


@dataclass
class Row:
    engine: str
    # The profile's name, or "" where no profile names the model.
    tag: str
    id: str
    state: str
    bytes: int | None = None
    format: str | None = None
    family: str | None = None
    context: int | None = None
    kind: str = "llm"
    # Where it came from: a Splash installation (inventory.installed's
    # dict), an LM Studio library entry, a model held.
    entry: dict | None = None
    model: engines.Model | None = None
    loaded: engines.Loaded | None = None
    # The phase of Splash's server where it holds this row's model.
    phase: str | None = None


def profile_name(key):
    """A profile name for the LM Studio model `key`: its characters a name
    may not hold as '-', cut to 32 (config.NAME)."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", key).strip("-.") or "model"
    return name[:32].rstrip("-.")


# -- modals -------------------------------------------------------------------


class Modal:
    width = 72

    def size(self, frame):
        return min(self.width, frame.width - 4)


class TextModal(Modal):
    """A line of text, committed with enter: `commit(text)` returns an
    error, which keeps the text as typed and says why under it, or None,
    which closes the modal."""

    def __init__(self, title, text, commit, *, help_text="", hint="", masked=False):
        self.title, self.text, self.commit = title, text, commit
        self.help_text, self.hint, self.masked = help_text, hint, masked
        self.cursor = len(text)
        self.error = None

    def key(self, console, key):
        if key == "esc":
            console.modal = None
        elif key == "enter":
            self.error = self.commit(self.text)
            if self.error is None and console.modal is self:
                console.modal = None
        elif key == "backspace":
            if self.cursor:
                self.text = self.text[: self.cursor - 1] + self.text[self.cursor :]
                self.cursor -= 1
        elif key == "delete":
            self.text = self.text[: self.cursor] + self.text[self.cursor + 1 :]
        elif key in ("left", "right"):
            self.cursor = max(
                0, min(len(self.text), self.cursor + (1 if key == "right" else -1))
            )
        elif key in ("home", "ctrl-a"):
            self.cursor = 0
        elif key in ("end", "ctrl-e"):
            self.cursor = len(self.text)
        elif key == "ctrl-u":
            self.text, self.cursor = "", 0
        elif len(key) == 1 and key.isprintable():
            self.text = self.text[: self.cursor] + key + self.text[self.cursor :]
            self.cursor += 1
            self.error = None

    def draw(self, frame):
        width = self.size(frame)
        inner = width - 4
        help_lines = render.wrap(self.help_text, inner)[: max(1, frame.height - 12)]
        error_lines = render.wrap(self.error, inner - 2) if self.error else []
        # Its frame, the help, a blank row, the field and its errors, then a
        # blank row and the hint.
        height = 5 + len(help_lines) + len(error_lines) + (1 if self.hint else 0)
        top = max(1, (frame.height - height) // 2)
        left = (frame.width - width) // 2
        frame.box(top, left, height, width, ACCENT)
        frame.put(top, left + 2, f" {self.title} ", ACCENT_STRONG)
        y = top + 1
        for line in help_lines:
            frame.put(y, left + 2, line, DIM)
            y += 1
        y += 1
        shown = "•" * len(self.text) if self.masked else self.text
        # The field scrolls to keep the cursor in view.
        start = max(0, self.cursor - (inner - 3))
        visible = shown[start : start + inner - 2]
        frame.put(y, left + 2, "›", ACCENT_STRONG)
        frame.put(y, left + 4, " " * (inner - 2), SELECTED)
        frame.put(y, left + 4, visible, SELECTED)
        cursor_x = left + 4 + render.cells(shown[start : self.cursor])
        frame.put(y, cursor_x, (shown[self.cursor : self.cursor + 1] or " "), FOCUS)
        frame.cursor = (y, cursor_x)
        y += 1
        for line in error_lines:
            frame.put(y, left + 2, "✕ " + line, ERROR)
            y += 1
        if self.hint:
            frame.put(top + height - 2, left + 2, self.hint, DIM)


class ChoiceModal(Modal):
    """One of a list: items (label, value, note); `choose(value)`."""

    width = 60

    def __init__(self, title, items, choose, *, selected=None, help_text=""):
        self.title, self.items, self.choose, self.help_text = (
            title,
            items,
            choose,
            help_text,
        )
        values = [value for _, value, _ in items]
        self.index = values.index(selected) if selected in values else 0

    def key(self, console, key):
        if key in ("esc", "q"):
            console.modal = None
        elif key in ("up", "k"):
            self.index = (self.index - 1) % len(self.items)
        elif key in ("down", "j"):
            self.index = (self.index + 1) % len(self.items)
        elif key in ("enter", " "):
            console.modal = None
            self.choose(self.items[self.index][1])

    def draw(self, frame):
        width = self.size(frame)
        inner = width - 4
        help_lines = render.wrap(self.help_text, inner)[:3] if self.help_text else []
        rows = min(len(self.items), frame.height - 8 - len(help_lines))
        height = rows + 4 + len(help_lines) + (1 if help_lines else 0)
        top = max(1, (frame.height - height) // 2)
        left = (frame.width - width) // 2
        frame.box(top, left, height, width, ACCENT)
        frame.put(top, left + 2, f" {self.title} ", ACCENT_STRONG)
        y = top + 1
        for line in help_lines:
            frame.put(y, left + 2, line, DIM)
            y += 1
        if help_lines:
            y += 1
        first = min(max(0, self.index - rows + 1), max(0, len(self.items) - rows))
        for index in range(first, first + rows):
            label, _, note = self.items[index]
            focused = index == self.index
            if focused:
                frame.fill(y, FOCUS, left + 1, width - 2)
            style = FOCUS if focused else PLAIN
            frame.put(
                y, left + 2, ("▸ " if focused else "  ") + label, style, inner - 18
            )
            if note:
                note = render.clip(note, 16)
                frame.put(
                    y,
                    left + width - 2 - render.cells(note),
                    note,
                    FOCUS if focused else DIM,
                )
            y += 1
        frame.put(
            top + height - 2, left + 2, "↑↓ move · enter choose · esc cancel", DIM
        )


class ConfirmModal(Modal):
    width = 64

    def __init__(self, title, text, confirm, *, verb="yes"):
        self.title, self.text, self.confirm, self.verb = title, text, confirm, verb

    def key(self, console, key):
        if key in ("y", "Y"):
            console.modal = None
            self.confirm()
        elif key in ("n", "N", "esc", "q"):
            console.modal = None

    def draw(self, frame):
        width = self.size(frame)
        lines = render.wrap(self.text, width - 4)
        height = len(lines) + 5
        top = max(1, (frame.height - height) // 2)
        left = (frame.width - width) // 2
        frame.box(top, left, height, width, ACCENT)
        frame.put(top, left + 2, f" {self.title} ", ACCENT_STRONG)
        for offset, line in enumerate(lines):
            frame.put(top + 2 + offset, left + 2, line, PLAIN)
        x = frame.put(top + height - 2, left + 2, "y", ACCENT_STRONG)
        x = frame.put(top + height - 2, x, f" {self.verb}   ", DIM)
        x = frame.put(top + height - 2, x, "n", ACCENT_STRONG)
        frame.put(top + height - 2, x, " cancel", DIM)


class PathModal(Modal):
    """A file or folder of this Mac, picked by browsing: enter opens a
    folder or picks a file, space picks the folder shown, backspace goes
    up, / types a path instead."""

    width = 76

    def __init__(self, title, start, choose, *, files, folders, help_text=""):
        self.title, self.choose, self.help_text = title, choose, help_text
        self.files, self.folders = files, folders
        start = Path(start).expanduser() if start else Path.home()
        while not start.is_dir() and start != start.parent:
            start = start.parent
        self.enter(start)

    def enter(self, folder, focus=None):
        self.folder = folder
        try:
            names = sorted(os.listdir(folder), key=str.lower)
        except OSError as error:
            names, self.error = [], str(error)
        else:
            self.error = None
        entries = []
        for name in names:
            if name.startswith("."):
                continue
            path = folder / name
            is_dir = path.is_dir()
            if is_dir or self.files:
                entries.append((name, is_dir))
        entries.sort(key=lambda entry: (not entry[1], entry[0].lower()))
        self.entries = entries
        names = [name for name, _ in entries]
        self.index = names.index(focus) if focus in names else 0

    def key(self, console, key):
        if key == "esc":
            console.modal = None
        elif key in ("up", "k") and self.entries:
            self.index = (self.index - 1) % len(self.entries)
        elif key in ("down", "j") and self.entries:
            self.index = (self.index + 1) % len(self.entries)
        elif key in ("backspace", "left", "h"):
            if self.folder.parent != self.folder:
                self.enter(self.folder.parent, focus=self.folder.name)
        elif key == "~":
            self.enter(Path.home())
        elif key in ("enter", "right", "l") and self.entries:
            name, is_dir = self.entries[self.index]
            if is_dir:
                self.enter(self.folder / name)
            elif self.files and key == "enter":
                console.modal = None
                self.choose(str(self.folder / name))
        elif key == " " and self.folders:
            console.modal = None
            self.choose(str(self.folder))
        elif key in ("/", "tab"):
            console.modal = TextModal(
                self.title,
                str(self.folder) + "/",
                self._typed,
                help_text=self.help_text,
                hint="enter use this path · esc cancel · empty for the default",
            )

    def _typed(self, text):
        return self.choose(text)

    def draw(self, frame):
        width = self.size(frame)
        inner = width - 4
        rows = max(3, min(len(self.entries) or 1, frame.height - 9))
        height = rows + 6
        top = max(1, (frame.height - height) // 2)
        left = (frame.width - width) // 2
        frame.box(top, left, height, width, ACCENT)
        frame.put(top, left + 2, f" {self.title} ", ACCENT_STRONG)
        frame.put(
            top + 1,
            left + 2,
            render.clip_middle(render.home(self.folder) + "/", inner),
            STRONG,
        )
        y = top + 2
        if self.error or not self.entries:
            frame.put(
                y, left + 4, self.error or "(empty)", ERROR if self.error else DIM
            )
        first = min(max(0, self.index - rows + 1), max(0, len(self.entries) - rows))
        for index in range(first, min(len(self.entries), first + rows)):
            name, is_dir = self.entries[index]
            focused = index == self.index
            if focused:
                frame.fill(y, FOCUS, left + 1, width - 2)
            label = name + ("/" if is_dir else "")
            frame.put(
                y,
                left + 2,
                ("▸ " if focused else "  ") + label,
                FOCUS if focused else (PLAIN if is_dir else DIM),
                inner,
            )
            y += 1
        hints = ["enter open"]
        if self.files:
            hints = ["enter open or pick"]
        if self.folders:
            hints.append("space pick this folder")
        hints += ["⌫ up", "/ type", "esc cancel"]
        frame.put(top + height - 2, left + 2, " · ".join(hints), DIM, inner)


class HelpModal(Modal):
    width = 64

    def __init__(self, title, keys):
        self.title, self.keys = title, keys

    def key(self, console, key):
        console.modal = None

    def draw(self, frame):
        width = self.size(frame)
        rows = min(len(self.keys), frame.height - 6)
        height = rows + 5
        top = max(1, (frame.height - height) // 2)
        left = (frame.width - width) // 2
        frame.box(top, left, height, width, ACCENT)
        frame.put(top, left + 2, f" {self.title} ", ACCENT_STRONG)
        for offset, (keys, what) in enumerate(self.keys[:rows]):
            frame.put(top + 2 + offset, left + 3, keys, ACCENT_STRONG, 14)
            frame.put(top + 2 + offset, left + 18, what, PLAIN, width - 20)
        frame.put(top + height - 2, left + 2, "any key closes", DIM)


# -- the console ----------------------------------------------------------------

GLOBAL_KEYS = (
    ("1-5 tab", "switch screen"),
    ("?", "these keys"),
    ("q", "quit"),
)
SCREEN_KEYS = {
    "status": (
        ("s", "start the default profile"),
        ("x", "stop the server"),
        ("r", "restart the server"),
        ("p", "start another profile"),
        ("o", "copy the chat page's URL"),
    ),
    "options": (
        ("↑↓ j k", "move"),
        ("enter", "edit the option"),
        ("space ←→", "toggle a switch, cycle a choice"),
        ("d", "reset the option to its default"),
        ("[ ]", "previous or next profile"),
        ("w", "save the profile"),
        ("u", "undo every unsaved change"),
    ),
    "profiles": (
        ("↑↓ j k", "move"),
        ("enter", "start it (stopping the server first)"),
        ("e", "edit its options"),
        ("*", "make it the default"),
        ("n c", "new profile, copy of this one"),
        ("R D", "rename, delete"),
    ),
    "logs": (
        ("↑↓ PgUp PgDn", "scroll"),
        ("g G", "first line, last line and follow"),
        ("p", "pause or follow"),
        ("/", "filter; esc clears it"),
        ("f", "server log, install log or another file"),
    ),
    "models": (
        ("↑↓ j k", "move"),
        ("enter", "make it resident in its engine (start or load)"),
        ("u", "unload it, or stop Splash's server"),
        ("x", "stop its engine: Splash's server, or LM Studio's models"),
        ("f", "free memory: unload every LM Studio model"),
        ("space", "show or hide the rest of the library"),
        ("e", "edit its profile, made if none"),
        ("y", "copy the command that loads it"),
        ("s", "read both engines again"),
    ),
}
FOOTERS = {
    "status": (
        ("s", "start"),
        ("x", "stop"),
        ("r", "restart"),
        ("p", "profile"),
        ("o", "url"),
    ),
    "options": (
        ("enter", "edit"),
        ("space", "toggle"),
        ("d", "default"),
        ("[ ]", "profile"),
        ("w", "save"),
        ("u", "undo"),
    ),
    "profiles": (
        ("enter", "start"),
        ("e", "edit"),
        ("*", "default"),
        ("n", "new"),
        ("c", "copy"),
        ("R", "rename"),
        ("D", "delete"),
    ),
    "logs": (("/", "filter"), ("p", "pause"), ("g G", "top end"), ("f", "file")),
    "models": (
        ("enter", "load"),
        ("u", "unload"),
        ("x", "stop"),
        ("f", "free"),
        ("space", "library"),
        ("e", "profile"),
        ("p", "pi config"),
        ("s", "refresh"),
    ),
}


class Console:
    def __init__(self, run, config, *, port=None, config_error=None, lmstudio=None):
        self.runtime = run
        # LM Studio, through `lms`; the tests give one that answers from
        # recorded output.
        self.lmstudio = engines.LMStudio() if lmstudio is None else lmstudio
        self.lms_state = None
        self.library = []
        self.engines_at = 0.0
        self.library_open = False
        self.machine_memory = engines.machine_memory()
        self.config = config
        self.config_error = config_error
        self.port = port or config.port
        self.tab = "status"
        self.modal = None
        self.message = None
        self.busy = None
        self.quit = False
        self.lock = threading.RLock()
        self.state = None
        self.memory_free = None
        self.other_ports = []
        self.models = []
        self.drafts = []
        self.inventory_at = 0.0
        # The servers this console started, reaped as they end.
        self.children = []
        # Options: the Splash profile edited, its saved values and the draft.
        self.profile = next(
            (
                name
                for name in (config.last, *config.profiles)
                if name in config.profiles
                and settings.engine_of(config.profiles[name]) == engines.SPLASH
            ),
            None,
        )
        self.load_draft()
        self.option_index = 0
        self.option_scroll = 0
        self.profile_index = 0
        self.model_index = 0
        self.models_scroll = 0
        # Logs.
        self.log_kind = "server"
        self.log_path = config.logs["server"]
        self.log_lines = collections.deque(maxlen=LOG_LINES)
        self.log_tail = None
        self.log_filter = ""
        self.log_paused = False
        self.log_scroll = 0  # lines up from the end while paused
        self.log_unseen = 0
        self.open_log(self.log_path, "server")

    # -- data ---------------------------------------------------------------

    def refresh(self, *, inventory_too=False):
        """Read the server's state, and the installed models when due."""
        state = runtime.state(self.runtime, self.port)
        memory_free = runtime.system_memory_free()
        others = []
        for port in runtime.ports(self.runtime):
            if port != self.port:
                other = (
                    runtime.state(self.runtime, port) if port != self.port else state
                )
                others.append((port, other["phase"]))
        with self.lock:
            self.state, self.memory_free, self.other_ports = state, memory_free, others
        inventory_due = (
            inventory_too or time.monotonic() - self.inventory_at > INVENTORY_SECONDS
        )
        if inventory_due:
            installed = inventory.installed(self.runtime.models)
            drafts = (
                inventory.drafts() if not self.drafts or inventory_too else self.drafts
            )
            with self.lock:
                self.models, self.drafts = installed, drafts
                self.inventory_at = time.monotonic()
        if inventory_too or time.monotonic() - self.engines_at > ENGINE_SECONDS:
            self.refresh_lmstudio(library=inventory_due or not self.library)

    def refresh_lmstudio(self, *, library=False):
        """Probe LM Studio, and read its library where asked."""
        state = self.lmstudio.probe()
        listed = self.lmstudio.library() if library else self.library
        with self.lock:
            self.lms_state, self.library = state, listed
            self.engines_at = time.monotonic()

    def engine_states(self):
        """Both engines now, Splash first."""
        lms = self.lms_state or engines.EngineState(
            engines.LMSTUDIO, False, failure="reading"
        )
        return [engines.splash_state(self.state or {}, self.models, self.port), lms]

    def poll_logs(self):
        with self.lock:
            lines = self.log_tail.poll() if self.log_tail is not None else []
            if lines:
                self.log_lines.extend(lines)
                if self.log_paused:
                    self.log_scroll += len(lines)
                    self.log_unseen += len(lines)
            self.children = [child for child in self.children if child.poll() is None]

    def open_log(self, path, kind):
        with self.lock:
            if self.log_tail is not None:
                self.log_tail.close()
            self.log_path, self.log_kind = str(Path(path).expanduser()), kind
            self.log_tail = logs.Tail(self.log_path)
            self.log_lines.clear()
            self.log_lines.extend(self.log_tail.start(LOG_LINES))
            self.log_scroll = self.log_unseen = 0

    def close(self):
        """Close the log, and reap the servers this console started that
        have ended; those still serving run on, in sessions of their own."""
        with self.lock:
            if self.log_tail is not None:
                self.log_tail.close()
                self.log_tail = None
            self.children = [child for child in self.children if child.poll() is None]

    def say(self, text, style=ACCENT):
        self.message = (text, style, time.monotonic() + MESSAGE_SECONDS)

    def load_draft(self):
        values = self.config.profiles.get(self.profile, {}) if self.profile else {}
        self.saved = dict(values)
        self.draft = dict(values)

    def changes(self):
        flags = set(self.saved) | set(self.draft)
        return sorted(
            flag for flag in flags if self.saved.get(flag) != self.draft.get(flag)
        )

    def profile_port(self, values):
        text = values.get("--port")
        return int(text) if text else self.config.port

    def serving(self, values):
        """Whether the server on the console's port serves `values`, or LM
        Studio holds the model of an LM Studio profile."""
        if settings.engine_of(values) == engines.LMSTUDIO:
            return self.lms_loaded(values) is not None
        state = self.state or {}
        return (
            state.get("phase") not in (None, "stopped", "failed")
            and state.get("model") == values.get("--model")
            and self.profile_port(values) == self.port
        )

    def lms_loaded(self, values):
        """What LM Studio holds of an LM Studio profile: the model loaded
        under its identifier, or its model loaded under its own key."""
        identifier = values.get("identifier") or values.get("model")
        for each in self.lms_state.loaded if self.lms_state else []:
            if each.id == identifier:
                return each
        return None

    def model_rows(self):
        """The Models screen's rows: Splash's profiles, then the
        installations no profile names; LM Studio's models held, its
        profiles, then its library. Each model once, by its profile where
        one names it."""
        state = self.state or {}
        rows = []
        named = set()
        by_id = {entry["id"]: entry for entry in self.models}
        for name, values in self.config.profiles.items():
            if settings.engine_of(values) != engines.SPLASH:
                continue
            entry = by_id.get(values.get("--model"))
            named.add(values.get("--model"))
            serving = self.serving(values)
            context = values.get("--max-context")
            rows.append(
                Row(
                    engines.SPLASH,
                    name,
                    values.get("--model") or "(no --model)",
                    RESIDENT if serving else PROFILE,
                    bytes=(entry or {}).get("bytes"),
                    format=(entry or {}).get("format"),
                    family=(entry or {}).get("family"),
                    context=int(context)
                    if context and context.isdigit()
                    else (state.get("context") or {}).get("limit")
                    if serving
                    else None,
                    entry=entry,
                    phase=state.get("phase") if serving else None,
                )
            )
        served = state.get("model") if state.get("pid") else None
        for entry in self.models:
            if entry["id"] in named:
                continue
            held = entry["resident"] or entry["id"] == served
            rows.append(
                Row(
                    engines.SPLASH,
                    "",
                    entry["id"],
                    RESIDENT if held else INSTALLED,
                    bytes=entry["bytes"],
                    format=entry["format"],
                    family=entry["family"],
                    entry=entry,
                    phase=state.get("phase") if held else None,
                )
            )
        library = {model.id: model for model in self.library}
        profiles = {
            name: values
            for name, values in self.config.profiles.items()
            if settings.engine_of(values) == engines.LMSTUDIO
        }
        shown = set()
        loaded = self.lms_state.loaded if self.lms_state else []
        for each in loaded:
            model = library.get(each.model)
            tag = next(
                (
                    name
                    for name, values in profiles.items()
                    if (values.get("identifier") or values["model"]) == each.id
                ),
                "",
            )
            shown.add(each.model)
            rows.append(self._lms_row(tag, each.model, LOADED, model, each))
        for name, values in profiles.items():
            if self.lms_loaded(values) is not None:
                continue
            shown.add(values["model"])
            model = library.get(values["model"])
            row = self._lms_row(name, values["model"], PROFILE, model, None)
            row.context = values.get("context") or row.context
            rows.append(row)
        rest = [model for model in self.library if model.id not in shown]
        # Language models first, larger first; embeddings after them.
        rest.sort(key=lambda m: (m.kind == engines.EMBEDDING, -(m.bytes or 0), m.id))
        for model in rest:
            rows.append(self._lms_row("", model.id, LIBRARY, model, None))
        return rows

    def _lms_row(self, tag, key, state, model, loaded):
        # The model column names the model by its key; the name column a
        # profile, else the identifier it was loaded under where that is
        # not its key.
        if not tag and loaded is not None and loaded.id != key:
            tag = loaded.id
        return Row(
            engines.LMSTUDIO,
            tag,
            key,
            state,
            bytes=(model.bytes if model else None)
            or (loaded.bytes if loaded else None),
            format=model.format if model else None,
            family=model.family if model else None,
            context=loaded.context if loaded else (model.context if model else None),
            kind=(model or loaded).kind if (model or loaded) else "llm",
            model=model,
            loaded=loaded,
        )

    def visible_rows(self):
        """The rows the Models screen lists: the library past its first
        LIBRARY_PREVIEW hidden until space shows it. (rows, hidden)."""
        rows = self.model_rows()
        if self.library_open:
            return rows, 0
        library = [row for row in rows if row.state == LIBRARY]
        hidden = set(map(id, library[LIBRARY_PREVIEW:]))
        return [row for row in rows if id(row) not in hidden], len(hidden)

    # -- actions ---------------------------------------------------------------

    def save_config(self):
        if self.config_error:
            self.say(f"not saved: {self.config_error}", ERROR)
            return False
        try:
            settings.save(self.config)
        except OSError as error:
            self.say(f"not saved: {error}", ERROR)
            return False
        return True

    def run_in_background(self, what, work):
        if self.busy:
            self.say(f"wait: {self.busy}", ERROR)
            return

        def run():
            try:
                work()
            except Exception as error:  # shown, never a traceback over the screen
                self.say(f"{what} failed: {error}", ERROR)
            finally:
                self.busy = None

        self.busy = what
        threading.Thread(target=run, daemon=True).start()

    def start_profile(self, name, leaving=()):
        values = self.config.profiles.get(name)
        if values is None:
            self.say(f"no profile {name}", ERROR)
            return
        argv, environment = form.command_line(
            {k: v for k, v in values.items() if k != "--port"}
        )
        port = self.profile_port(values)
        refused = form.refusal([*argv, f"--port={port}"])
        if refused:
            self.say(f"{name}: {refused}", ERROR)
            return

        def work():
            if not self.free(leaving):
                return
            if runtime.holder(self.runtime, port) is not None:
                self.busy = f"stopping the server on :{port}"
                stopped, owner = runtime.stop(self.runtime, port)
                if not stopped:
                    self.say(
                        f"the server on :{port} did not stop; not starting {name}",
                        ERROR,
                    )
                    return
            self.busy = f"starting {name} on :{port}"
            self.port = port
            self.config.last = name
            self.save_config()
            child, _ = runtime.launch(
                self.runtime,
                [*argv, f"--port={port}"],
                environment,
                self.config.logs["server"],
                model=values.get("--model"),
                profile=name,
            )
            self.children.append(child)
            if self.log_kind != "server":
                self.open_log(self.config.logs["server"], "server")

            def progress(phase, warmup):
                steps = f" {warmup['steps_done']}/{warmup['steps']}" if warmup else ""
                self.busy = f"{name}: {phase}{steps}"

            ready, failure = runtime.follow_start(
                self.runtime, port, child, progress=progress
            )
            if ready:
                self.say(f"{name} is ready at {runtime.launcher._base_url(port)}")
            elif failure is not None:
                self.say(
                    f"{name} failed: {failure.get('message', failure.get('kind'))}",
                    ERROR,
                )
            else:
                self.say(f"{name} ended before it was ready; see the log (4)", ERROR)

        self.run_in_background(f"starting {name}", work)

    def confirm_start(self, name):
        """Start the profile `name` in its engine, after one question where
        something must leave first: the server on its port, which serves
        one model, and every large model the memory rule says must go."""
        values = self.config.profiles.get(name, {})
        if settings.engine_of(values) == engines.LMSTUDIO:
            self.confirm_load(values["model"], profile=name)
            return
        port = self.profile_port(values)
        owner = runtime.holder(self.runtime, port)
        entry = next(
            (each for each in self.models if each["id"] == values.get("--model")),
            None,
        )
        splash = self.engine_states()[0]
        keeping = (
            {(engines.SPLASH, each.id) for each in splash.loaded}
            if port == self.port
            else set()
        )
        leaving = engines.conflicts(
            self.engine_states(),
            engines.SPLASH,
            "llm",
            (entry or {}).get("bytes"),
            keeping=keeping,
        )
        if owner is None and not leaving:
            self.start_profile(name)
            return
        actions = []
        if owner is not None:
            actions.append(
                f"stop {owner.get('model', 'the server')} (pid {owner.get('PID')}) on :{port}"
            )
        self.modal = ConfirmModal(
            "Start " + name,
            self.question(owner is not None, leaving, actions, f"start {name}"),
            lambda: self.start_profile(name, leaving),
            verb="yes, " + ("free it and start" if leaving else "stop it and start"),
        )

    def question(self, one_per_port, leaving, actions, then):
        """The one question before a start or load: why, what leaves, what
        comes: "One large model fits in 64 GB at a time: unload chat (16.2
        GB) from LM Studio, then start 35b?"
        """
        reasons = []
        if one_per_port:
            reasons.append("Splash serves one model on a port")
        if leaving:
            reasons.append(
                f"one large model fits in {render.memory_text(self.machine_memory)} at a time"
                if self.machine_memory
                else "one large model fits at a time"
            )
        for each in leaving:
            size = render.memory_text(each.bytes)
            actions.append(
                f"stop Splash's {each.id} ({size}) on :{self.port}"
                if each.engine == engines.SPLASH
                else f"unload {each.id} ({size}) from LM Studio"
            )
        reason = " and ".join(reasons)
        return (
            f"{reason[:1].upper()}{reason[1:]}: {' and '.join(actions)}, then {then}?"
        )

    def free(self, leaving):
        """Take `leaving` out of memory, each from its engine: whether all
        left. Runs in the background."""
        for each in leaving:
            if each.engine == engines.SPLASH:
                self.busy = f"stopping {each.id} on :{self.port}"
                stopped, _ = runtime.stop(self.runtime, self.port)
                if not stopped:
                    self.say(f"{each.id} on :{self.port} did not stop", ERROR)
                    return False
            else:
                self.busy = f"unloading {each.id} from LM Studio"
                done, said = self.lmstudio.unload(each.id)
                if not done:
                    self.say(f"could not unload {each.id}: {said}", ERROR)
                    return False
        if any(each.engine == engines.LMSTUDIO for each in leaving):
            self.refresh_lmstudio()
        return True

    def confirm_load(self, key, *, profile=None):
        """Load `key` in LM Studio, as the LM Studio profile `profile`
        builds it where named, after the memory rule's question where a
        large model must leave first. Refused while LM Studio is
        unavailable, with its reason."""
        lms = self.lms_state
        if lms is None or not lms.available:
            reason = lms.failure if lms else "not read yet"
            self.say(f"LM Studio is unavailable: {reason}", ERROR)
            return
        values = self.config.profiles[profile] if profile else {"model": key}
        identifier = values.get("identifier") or key
        if any(each.id == identifier for each in lms.loaded):
            self.say(f"LM Studio holds {identifier} already", DIM)
            return
        try:
            argv = engines.profile_argv(values)
        except ValueError as error:
            self.say(f"{profile or key}: {error}", ERROR)
            return
        model = next((each for each in self.library if each.id == key), None)
        leaving = engines.conflicts(
            self.engine_states(),
            engines.LMSTUDIO,
            model.kind if model else "llm",
            model.bytes if model else None,
        )

        def work():
            if not self.free(leaving):
                return
            self.busy = f"loading {identifier} in LM Studio"
            done, said = self.lmstudio.load(argv)
            self.refresh_lmstudio()
            if done:
                self.say(
                    f"loaded {identifier} in LM Studio; it answers as {identifier}"
                )
            else:
                self.say(f"{identifier} did not load: {said}", ERROR)

        def load():
            self.run_in_background(f"loading {identifier}", work)

        if not leaving:
            load()
            return
        self.modal = ConfirmModal(
            "Load " + identifier,
            self.question(False, leaving, [], f"load {identifier}"),
            load,
            verb="yes, free it and load",
        )

    def unload(self, loaded):
        def work():
            self.busy = f"unloading {loaded.id} from LM Studio"
            done, said = self.lmstudio.unload(loaded.id)
            self.refresh_lmstudio()
            self.say(
                f"unloaded {loaded.id}" if done else f"could not unload: {said}",
                ACCENT if done else ERROR,
            )

        self.run_in_background(f"unloading {loaded.id}", work)

    def confirm_free(self):
        """`lms unload --all`, after a question where anything is loaded."""
        lms = self.lms_state
        if lms is None or not lms.available:
            reason = lms.failure if lms else "not read yet"
            self.say(f"LM Studio is unavailable: {reason}", ERROR)
            return
        if not lms.loaded:
            self.say("LM Studio holds nothing", DIM)
            return

        def work():
            self.busy = "unloading every model from LM Studio"
            done, said = self.lmstudio.unload_all()
            self.refresh_lmstudio()
            self.say(
                f"LM Studio freed {render.memory_text(lms.bytes)}"
                if done
                else f"could not unload: {said}",
                ACCENT if done else ERROR,
            )

        names = ", ".join(each.id for each in lms.loaded)
        self.modal = ConfirmModal(
            "Free LM Studio",
            f"Unload {names} ({render.memory_text(lms.bytes)}) from LM Studio? "
            "Its server stays up and loads again on request.",
            lambda: self.run_in_background("freeing LM Studio", work),
            verb="unload them",
        )

    def confirm_stop(self):
        owner = runtime.holder(self.runtime, self.port)
        if owner is None:
            self.say(f"nothing serves on :{self.port}", DIM)
            return
        port = self.port

        def work():
            self.busy = f"stopping the server on :{port}"
            stopped, _ = runtime.stop(self.runtime, port)
            if stopped:
                self.say(f"stopped the server on :{port}")
            else:
                self.say(
                    f"the server on :{port} still holds its lock after {runtime.STOP_SECONDS:.0f} s",
                    ERROR,
                )

        self.modal = ConfirmModal(
            "Stop",
            f"Stop {owner.get('model', 'the server')} (pid {owner.get('PID')}) on :{port}? "
            "Requests in flight end.",
            lambda: self.run_in_background("stopping", work),
            verb="stop it",
        )

    def choose_profile_to_start(self):
        if not self.config.profiles:
            self.say("no profiles yet: see 3 Profiles", ERROR)
            return
        items = [
            (
                name,
                name,
                (
                    "loaded"
                    if settings.engine_of(values) == engines.LMSTUDIO
                    else "serving"
                )
                if self.serving(values)
                else values.get("--model") or values.get("model", ""),
            )
            for name, values in self.config.profiles.items()
        ]
        self.modal = ChoiceModal(
            "Start a profile", items, self.confirm_start, selected=self.config.last
        )

    # -- keys ---------------------------------------------------------------------

    def key(self, key):
        if self.modal is not None:
            self.modal.key(self, key)
            return
        if key in ("q", "ctrl-c"):
            if self.changes():
                self.modal = ConfirmModal(
                    "Quit",
                    f"Profile {self.profile} has {len(self.changes())} unsaved "
                    "changes. Quit without saving them?",
                    self.stop_running,
                    verb="quit, discard them",
                )
            else:
                self.quit = True
            return
        if key == "?":
            self.modal = HelpModal(
                f"Keys · {dict(TABS)[self.tab]}", [*SCREEN_KEYS[self.tab], *GLOBAL_KEYS]
            )
            return
        if key in ("1", "2", "3", "4", "5"):
            self.tab = TABS[int(key) - 1][0]
            return
        if key in ("tab", "btab"):
            names = [name for name, _ in TABS]
            step = 1 if key == "tab" else -1
            self.tab = names[(names.index(self.tab) + step) % len(names)]
            return
        getattr(self, f"key_{self.tab}")(key)

    def stop_running(self):
        self.quit = True

    def key_status(self, key):
        if key == "s":
            if self.config.last:
                self.confirm_start(self.config.last)
            else:
                self.choose_profile_to_start()
        elif key == "x":
            self.confirm_stop()
        elif key == "r":
            name = self.profile_serving() or self.config.last
            if name:
                self.confirm_start(name)
            else:
                self.say("no profile serves here to restart; p starts one", ERROR)
        elif key == "p":
            self.choose_profile_to_start()
        elif key == "o":
            url = (self.state or {}).get("url") or runtime.launcher._base_url(self.port)
            copied = copy_to_clipboard(url)
            self.say(f"{url}" + ("  (copied)" if copied else ""))

    def profile_serving(self):
        for name, values in self.config.profiles.items():
            if self.serving(values):
                return name
        return None

    # Options

    def option_rows(self):
        """The option screen's rows: a group's title (None, key), then its
        fields (field, None)."""
        rows, group = [], None
        for each in form.fields():
            if each.group != group:
                group = each.group
                rows.append((None, group))
            rows.append((each, None))
        return rows

    def focused_field(self):
        return form.fields()[self.option_index]

    def set_value(self, each, value):
        if value is None or each.is_default(value):
            self.draft.pop(each.flag, None)
        else:
            self.draft[each.flag] = value

    def key_options(self, key):
        fields = form.fields()
        each = fields[self.option_index]
        if key in ("down", "j"):
            self.option_index = min(len(fields) - 1, self.option_index + 1)
        elif key in ("up", "k"):
            self.option_index = max(0, self.option_index - 1)
        elif key == "pgdn":
            self.option_index = min(len(fields) - 1, self.option_index + 10)
        elif key == "pgup":
            self.option_index = max(0, self.option_index - 10)
        elif key in ("home", "g"):
            self.option_index = 0
        elif key in ("end", "G"):
            self.option_index = len(fields) - 1
        elif key in ("[", "]"):
            self.switch_profile(-1 if key == "[" else 1)
        elif key in ("d", "delete"):
            self.draft.pop(each.flag, None)
        elif key == "u":
            self.load_draft()
            self.say("unsaved changes undone", DIM)
        elif key == "w":
            self.save_profile()
        elif each.kind == form.SWITCH and key in (" ", "enter"):
            self.set_value(each, not self.draft.get(each.flag, bool(each.default)))
        elif each.kind == form.CHOICE and key in (" ", "right", "left"):
            # The choices, and serve's own default where it is none of them
            # (--activations: the model's).
            choices = (
                list(each.choices)
                if each.default in each.choices
                else [None, *each.choices]
            )
            current = self.draft.get(each.flag, each.default)
            step = -1 if key == "left" else 1
            self.set_value(
                each, choices[(choices.index(current) + step) % len(choices)]
            )
        elif key == "enter":
            self.edit(each)

    def switch_profile(self, step):
        names = [
            name
            for name, values in self.config.profiles.items()
            if settings.engine_of(values) == engines.SPLASH
        ]
        if not names:
            return
        if self.changes():
            self.say(f"save (w) or undo (u) the changes to {self.profile} first", ERROR)
            return
        index = names.index(self.profile) if self.profile in names else 0
        self.profile = names[(index + step) % len(names)]
        self.load_draft()

    def help_text(self, each):
        return each.help[:1].upper() + each.help[1:] + "."

    def edit(self, each):
        title = f"{each.flag} {each.metavar or ''}".strip()
        if each.kind == form.CHOICE:
            items = [(f"default ({each.default_text()})", None, "")] + [
                (choice, choice, "") for choice in each.choices
            ]
            self.modal = ChoiceModal(
                title,
                items,
                lambda value: self.set_value(each, value),
                selected=self.draft.get(each.flag),
                help_text=self.help_text(each),
            )
            return

        def commit(text):
            text = text.strip()
            if not text:
                self.draft.pop(each.flag, None)
                return None
            value = (
                [item.strip() for item in text.split(",") if item.strip()]
                if each.kind == form.LIST
                else text
            )
            try:
                each.parse(value)
            except form.FieldError as error:
                return str(error)
            self.set_value(each, value)
            return None

        current = self.draft.get(each.flag)
        text = ", ".join(current) if isinstance(current, list) else (current or "")
        if each.kind == form.PATH:
            files = each.metavar in ("PATH", "FILE")
            folders = each.metavar in ("PATH", "FOLDER", "DIRECTORY")
            self.modal = PathModal(
                title,
                Path(text).parent if text and Path(text).is_file() else (text or None),
                commit,
                files=files,
                folders=folders,
                help_text=self.help_text(each),
            )
            return
        hint = "enter set · esc cancel · empty for the default"
        if each.kind == form.LIST:
            hint = "items separated by commas · " + hint
        self.modal = TextModal(
            title,
            text,
            commit,
            help_text=self.help_text(each),
            hint=hint,
            masked=each.kind == form.SECRET,
        )

    def save_profile(self):
        if self.profile is None:
            self.modal = TextModal(
                "Name the profile",
                "",
                self.name_and_save,
                help_text="The name `splash start NAME` takes.",
                hint="enter save · esc cancel",
            )
            return
        argv, _ = form.command_line(self.draft)
        refused = form.refusal(argv)
        if refused:
            self.say(f"not saved: {refused}", ERROR)
            return
        previous = self.config.profiles.get(self.profile)
        self.config.profiles[self.profile] = settings.stored(self.draft)
        if self.save_config():
            self.load_draft()
            self.say(f"saved {self.profile} to {render.home(self.config.path)}")
        elif previous is not None:
            self.config.profiles[self.profile] = previous

    def name_and_save(self, text):
        try:
            name = settings.check_name(text.strip())
        except settings.ConfigError as error:
            return str(error)
        if name in self.config.profiles:
            return f"a profile is called {name} already"
        self.profile = name
        self.save_profile()
        return None

    # Profiles

    def profile_names(self):
        return list(self.config.profiles)

    def key_profiles(self, key):
        names = self.profile_names()
        if key == "n":
            self.modal = TextModal(
                "New profile",
                "",
                lambda text: self.add_profile(text, {}),
                help_text="A profile of serve's defaults; give it a --model in 2 Options.",
                hint="enter create · esc cancel",
            )
            return
        if not names:
            return
        self.profile_index = min(self.profile_index, len(names) - 1)
        name = names[self.profile_index]
        if key in ("down", "j"):
            self.profile_index = min(len(names) - 1, self.profile_index + 1)
        elif key in ("up", "k"):
            self.profile_index = max(0, self.profile_index - 1)
        elif key == "enter":
            self.confirm_start(name)
        elif key == "e":
            self.edit_profile(name)
        elif key == "*":
            self.config.last = name
            if self.save_config():
                self.say(f"{name} is the default profile")
        elif key == "c":
            self.modal = TextModal(
                f"Copy {name}",
                f"{name}-copy",
                lambda text: self.add_profile(text, dict(self.config.profiles[name])),
                hint="enter copy · esc cancel",
            )
        elif key == "R":
            self.modal = TextModal(
                f"Rename {name}",
                name,
                lambda text: self.rename_profile(name, text),
                hint="enter rename · esc cancel",
            )
        elif key == "D":
            self.modal = ConfirmModal(
                "Delete " + name,
                f"Delete the profile {name}? Its model stays installed.",
                lambda: self.delete_profile(name),
                verb="delete it",
            )

    def edit_profile(self, name):
        if settings.engine_of(self.config.profiles[name]) == engines.LMSTUDIO:
            self.edit_lmstudio(name)
            return
        if name != self.profile and self.changes():
            self.say(f"save (w) or undo (u) the changes to {self.profile} first", ERROR)
            return
        self.profile = name
        self.load_draft()
        self.tab = "options"

    def add_profile(self, text, values):
        try:
            name = settings.check_name(text.strip())
        except settings.ConfigError as error:
            return str(error)
        if name in self.config.profiles:
            return f"a profile is called {name} already"
        self.config.profiles[name] = values
        if not self.save_config():
            del self.config.profiles[name]
            return "not saved"
        self.profile_index = self.profile_names().index(name)
        self.say(f"created {name}")
        return None

    def rename_profile(self, old, text):
        try:
            name = settings.check_name(text.strip())
        except settings.ConfigError as error:
            return str(error)
        if name == old:
            return None
        if name in self.config.profiles:
            return f"a profile is called {name} already"
        self.config.profiles = {
            (name if key == old else key): value
            for key, value in self.config.profiles.items()
        }
        if self.config.last == old:
            self.config.last = name
        if self.profile == old:
            self.profile = name
        self.save_config()
        return None

    def delete_profile(self, name):
        del self.config.profiles[name]
        if self.config.last == name:
            self.config.last = next(iter(self.config.profiles), None)
        if self.profile == name:
            self.profile = self.config.last
            self.load_draft()
        self.profile_index = max(
            0, min(self.profile_index, len(self.config.profiles) - 1)
        )
        if self.save_config():
            self.say(f"deleted {name}")

    # Logs

    def visible_log(self):
        if not self.log_filter:
            return list(self.log_lines)
        needle = self.log_filter.lower()
        return [
            line
            for line in self.log_lines
            if line.number is None or needle in line.text.lower()
        ]

    def key_logs(self, key):
        page = 10
        if key in ("up", "k"):
            self.log_paused, self.log_scroll = True, self.log_scroll + 1
        elif key in ("down", "j"):
            self.log_scroll = max(0, self.log_scroll - 1)
        elif key == "pgup":
            self.log_paused, self.log_scroll = True, self.log_scroll + page
        elif key == "pgdn":
            self.log_scroll = max(0, self.log_scroll - page)
        elif key == "g":
            self.log_paused, self.log_scroll = True, len(self.visible_log())
        elif key == "G":
            self.log_paused, self.log_scroll, self.log_unseen = False, 0, 0
        elif key == "p":
            self.log_paused = not self.log_paused
            if not self.log_paused:
                self.log_scroll = self.log_unseen = 0
        elif key == "/":
            self.modal = TextModal(
                "Filter the log",
                self.log_filter,
                self.set_filter,
                help_text="Lines that hold this text, in any case; the reader's own notes stay.",
                hint="enter filter · esc cancel · empty shows every line",
            )
        elif key == "esc":
            self.log_filter = ""
        elif key == "f":
            items = [
                (
                    "server log",
                    ("server", self.config.logs["server"]),
                    render.home(self.config.logs["server"]),
                ),
                (
                    "install log",
                    ("install", self.config.logs["install"]),
                    render.home(self.config.logs["install"]),
                ),
                ("another file…", ("other", None), ""),
            ]
            self.modal = ChoiceModal("Follow", items, self.choose_log)

    def set_filter(self, text):
        self.log_filter = text.strip()
        self.log_scroll = 0
        return None

    def choose_log(self, choice):
        kind, path = choice
        if path is None:
            self.modal = PathModal(
                "Follow a file",
                Path(self.log_path).parent,
                lambda chosen: self.open_log(chosen, "file"),
                files=True,
                folders=False,
            )
            return
        self.open_log(path, kind)

    # Models

    def focused_row(self):
        rows, _ = self.visible_rows()
        if not rows:
            return None
        self.model_index = min(self.model_index, len(rows) - 1)
        return rows[self.model_index]

    def key_models(self, key):
        rows, _ = self.visible_rows()
        row = self.focused_row()
        if key in ("down", "j"):
            self.model_index = min(max(0, len(rows) - 1), self.model_index + 1)
        elif key in ("up", "k"):
            self.model_index = max(0, self.model_index - 1)
        elif key == " ":
            self.library_open = not self.library_open
            if row is not None:
                # The focus stays on its row, wherever the library moved it.
                rows, _ = self.visible_rows()
                ids = [(each.engine, each.id) for each in rows]
                key_of = (row.engine, row.id)
                self.model_index = ids.index(key_of) if key_of in ids else 0
        elif key == "s":
            self.run_in_background(
                "reading both engines", lambda: self.refresh(inventory_too=True)
            )
        elif key == "f":
            self.confirm_free()
        elif key == "p":
            self.sync_pi()
        elif row is None:
            return
        elif key == "enter":
            self.activate(row)
        elif key == "u":
            if row.state == LOADED:
                self.unload(row.loaded)
            elif row.state == RESIDENT:
                self.confirm_stop()
            else:
                self.say(f"{row.id} is not in memory", DIM)
        elif key == "x":
            if row.engine == engines.SPLASH:
                self.confirm_stop()
            else:
                self.confirm_free()
        elif key == "e":
            name = row.tag or self.profile_for(row)
            if name:
                self.edit_profile(name)
        elif key == "y":
            command = self.row_command(row)
            if command is None:
                self.say("no command starts this row", ERROR)
                return
            self.say(
                "command line copied"
                if copy_to_clipboard(command)
                else "pbcopy is not available",
                ACCENT if shutil.which("pbcopy") else ERROR,
            )

    def sync_pi(self):
        """p: write pi's models.json from the engines, which is the one place
        the file comes from (piconfig): the ids, windows and names this Mac
        can serve, and nothing hand-kept to drift."""

        def work():
            path = piconfig.models_path()
            existing = piconfig.read(path)
            sources = piconfig.gather(
                self.runtime, self.config, self.library, existing
            )
            result = piconfig.run(sources, path, write_file=True)
            self.say(result.summary(), ACCENT)
            if result.warning:
                self.say(result.warning, ERROR)

        self.run_in_background("writing pi's models.json", work)

    def activate(self, row):
        """enter on a row: make its model resident in its engine. A profile
        starts; an installation gets a profile, then starts; a library
        model loads as LM Studio's defaults have it."""
        if row.state in (RESIDENT, LOADED):
            self.say(
                f"{row.id} is in memory already; u unloads it, x stops its engine",
                DIM,
            )
            return
        if row.engine == engines.LMSTUDIO:
            self.confirm_load(
                row.model.id if row.model else row.id, profile=row.tag or None
            )
            return
        name = row.tag or self.profile_for(row)
        if name:
            self.confirm_start(name)

    def profile_for(self, row):
        """The profile of a row no profile names, made now: an installed
        model's serve options, or an LM Studio model's key; its name, or
        None where none could be made."""
        if row.engine == engines.LMSTUDIO:
            key = row.model.id if row.model else row.id
            base, values = profile_name(key), {"engine": engines.LMSTUDIO, "model": key}
        else:
            entry = row.entry
            if entry is None or entry["options"] is None:
                self.say("no serve options select this installation", ERROR)
                return None
            for name, values in self.config.profiles.items():
                if all(
                    values.get(flag) == value
                    for flag, value in entry["options"].items()
                ):
                    return name
            seeded = inventory.profiles([entry])
            base = next(iter(seeded))
            values = seeded[base]
        name, number = base, 2
        while name in self.config.profiles:
            name, number = f"{base[:29]}-{number}", number + 1
        return name if self.add_profile(name, values) is None else None

    def row_command(self, row):
        """The command line that makes the row's model resident: its
        profile's, else what enter would run."""
        values = self.config.profiles.get(row.tag) if row.tag else None
        if row.engine == engines.LMSTUDIO:
            values = values or {"model": row.model.id if row.model else row.id}
            try:
                return shlex.join(["lms", *engines.profile_argv(values)])
            except ValueError:
                return None
        if values is None:
            values = (row.entry or {}).get("options")
        if values is None:
            return None
        argv, environment = form.command_line(values)
        return form.shown(argv, environment)

    def edit_lmstudio(self, name):
        """An LM Studio profile's keys, each edited on its own and saved as
        it is set."""
        values = self.config.profiles[name]
        helps = {
            "model": "The key `lms ls` lists the model by.",
            "identifier": "The id it answers to on /v1/models; empty for its key.",
            "context": "Tokens of context (-c); empty for LM Studio's default.",
            "ttl": "Seconds idle before LM Studio unloads it; empty for never.",
            "gpu": "Offload: max, off or a ratio from 0 to 1; empty for LM Studio's choice.",
        }
        items = [
            (key, key, str(values[key]) if key in values else "default")
            for key in settings.LMSTUDIO_KEYS[1:]
        ]
        self.modal = ChoiceModal(
            f"{name} · LM Studio",
            items,
            lambda key: self.edit_lmstudio_key(name, key, helps[key]),
            help_text="What `lms load` takes. enter edits one; each is saved as it is set.",
        )

    def edit_lmstudio_key(self, name, key, help_text):
        values = self.config.profiles[name]

        def commit(text):
            text = text.strip()
            changed = dict(values)
            if not text:
                if key == "model":
                    return "an LM Studio profile needs a model"
                changed.pop(key, None)
            elif key in ("context", "ttl"):
                if not text.isdigit():
                    return f"{key} is a positive integer"
                changed[key] = int(text)
            else:
                changed[key] = text
            try:
                settings.check_lmstudio(name, changed)
            except settings.ConfigError as error:
                return str(error).removeprefix(f"profile {name!r}: ")
            self.config.profiles[name] = changed
            if not self.save_config():
                self.config.profiles[name] = values
                return "not saved"
            self.say(f"saved {name}")
            self.edit_lmstudio(name)
            return None

        self.modal = TextModal(
            f"{name} · {key}",
            str(values.get(key, "")),
            commit,
            help_text=help_text,
            hint="enter set · esc cancel",
        )

    # -- drawing --------------------------------------------------------------------

    def render(self, width, height):
        frame = render.Frame(width, height)
        if width < MIN_WIDTH or height < MIN_HEIGHT:
            frame.put(
                0,
                0,
                f"Splash needs {MIN_WIDTH}x{MIN_HEIGHT}; this terminal is {width}x{height}.",
                ERROR,
            )
            frame.put(1, 0, "Enlarge it, or q to quit.", DIM)
            return frame
        with self.lock:
            self.draw_chrome(frame)
            body = (3, height - 2)
            getattr(self, f"draw_{self.tab}")(frame, *body)
            self.draw_footer(frame)
            if self.modal is not None:
                self.modal.draw(frame)
        return frame

    def draw_chrome(self, frame):
        x = frame.put(0, 1, "◆ Splash", ACCENT_STRONG)
        x = frame.put(0, x + 1, self.runtime.version, PLAIN)
        frame.put(0, x + 1, f"· {self.runtime.kind} runtime", DIM)
        state = self.state or {}
        dot, style = phase_dot(state.get("phase"))
        right = [
            (dot + " ", style),
            (
                state.get("phase") or "reading",
                STRONG if state.get("phase") == "ready" else PLAIN,
            ),
        ]
        if state.get("model"):
            right += [
                ("  ", PLAIN),
                (render.clip_middle(state["model"], max(10, frame.width // 3)), PLAIN),
            ]
        right += [(f"  :{self.port} ", DIM)]
        length = sum(render.cells(text) for text, _ in right)
        frame.spans(0, max(x + 2, frame.width - length), right)
        x = 1
        for number, (name, title) in enumerate(TABS, 1):
            label = f" {number} {title} "
            if name == self.tab:
                x = frame.put(1, x, label, FOCUS)
            else:
                frame.put(1, x, f" {number}", DIM)
                x = frame.put(1, x + 2, f" {title} ", PLAIN)
            x += 1
        if self.busy:
            busy = f"◐ {self.busy}"
            frame.put(1, max(x + 1, frame.width - render.cells(busy) - 1), busy, ACCENT)
        frame.rule(2)

    def draw_footer(self, frame):
        y = frame.height - 2
        frame.rule(y)
        if self.message and self.message[2] < time.monotonic():
            self.message = None
        room = frame.width - 4
        if frame.note:
            note = f" {frame.note} "
            frame.put(y, frame.width - render.cells(note) - 2, note, DIM)
            room -= render.cells(note) + 2
        if self.config_error:
            frame.put(y, 1, f" {render.clip(self.config_error, room)} ", ERROR)
        elif self.message:
            text, style, _ = self.message
            frame.put(y, 1, f" {render.clip(text, room)} ", style)
        y = frame.height - 1
        end = [
            ("?", ACCENT_STRONG),
            (" keys  ", DIM),
            ("q", ACCENT_STRONG),
            (" quit ", DIM),
        ]
        length = sum(render.cells(text) for text, _ in end)
        # The screen's keys that fit before ? and q, which always show; ?
        # lists the rest.
        hints = list(FOOTERS[self.tab])
        while (
            hints
            and 1
            + sum(render.cells(keys) + render.cells(label) + 3 for keys, label in hints)
            + length
            > frame.width
        ):
            hints.pop()
        x = 1
        for keys, label in hints:
            x = frame.put(y, x, keys, ACCENT_STRONG)
            x = frame.put(y, x + 1, label, DIM) + 2
        frame.spans(y, frame.width - length, end)

    def pairs(self, frame, y, x, width, rows, label_width=11, bottom=None):
        """Draw label / value rows; a value is (text, style) spans. The row
        after them."""
        for label, spans in rows:
            if bottom is not None and y >= bottom:
                break
            frame.put(y, x + 2, label, DIM, label_width)
            frame.spans(y, x + 3 + label_width, spans, width - label_width - 3)
            y += 1
        return y

    def status_sections(self, width):
        """The status screen's sections: (title, rows of label and spans)."""
        state = self.state or {}
        phase = state.get("phase") or "reading"
        dot, style = phase_dot(phase)
        phase_spans = [
            (f"{dot} ", style),
            (phase, STRONG if phase == "ready" else style),
        ]
        if state.get("warmup"):
            warmup = state["warmup"]
            done, steps = warmup.get("steps_done", 0), warmup.get("steps") or 1
            phase_spans += [
                ("  ", PLAIN),
                (render.bar(done / steps, 12), ACCENT),
                (f" {done}/{steps}", DIM),
            ]
        if self.busy:
            phase_spans += [("   ", PLAIN), (self.busy, ACCENT)]
        serving = self.profile_serving()
        server = [("Phase", phase_spans)]
        if failure := state.get("failure"):
            text = f"{failure.get('kind', '')}: {failure.get('message', '')}"
            server += [
                ("Failure" if index == 0 else "", [(line, ERROR)])
                for index, line in enumerate(render.wrap(text, width - 16)[:3])
            ]
        server += [
            (
                "Model",
                [(state.get("model") or "—", PLAIN if state.get("model") else DIM)],
            ),
            (
                "Address",
                [(state.get("url"), ACCENT)]
                if state.get("url")
                else [(f"nothing listens on :{self.port}", DIM)],
            ),
            (
                "Process",
                [
                    (f"pid {state['pid']}", PLAIN),
                    ("  ·  up ", DIM),
                    (render.duration_text(state.get("uptime_seconds")), PLAIN),
                ]
                if state.get("pid")
                else [("—", DIM)],
            ),
            (
                "Profile",
                ([(serving, PLAIN)] if serving else [("none serving", DIM)])
                + (
                    [("  ·  default ", DIM), (self.config.last, PLAIN)]
                    if self.config.last
                    else []
                ),
            ),
        ]
        if state.get("ready") or state.get("context", {}).get("limit"):
            context = state.get("context") or {}
            speed = state.get("tokens_per_second") or {}
            requests = state.get("requests") or {}
            memory = state.get("memory") or {}
            used, limit = memory.get("used_bytes"), memory.get("limit_bytes")
            memory_spans = (
                [(render.memory_text(used), PLAIN)]
                if used is not None
                else [("—", DIM)]
            )
            if used is not None and limit:
                memory_spans += [
                    (f" of {render.memory_text(limit)}  ", DIM),
                    (render.bar(used / limit, 12), ACCENT),
                ]
            acceptance = state.get("draft_acceptance")
            fill = (
                (context.get("used") or 0) / context["limit"]
                if context.get("limit")
                else 0
            )
            engine = [
                (
                    "Context",
                    [
                        (number_text(context.get("used")), PLAIN),
                        (" of ", DIM),
                        (number_text(context.get("limit")), PLAIN),
                        ("  ", PLAIN),
                        (render.bar(fill, 12), ACCENT),
                    ],
                ),
                (
                    "Requests",
                    [
                        (number_text(requests.get("in_flight")), PLAIN),
                        (" in flight  ", DIM),
                        (number_text(requests.get("completed")), PLAIN),
                        (" done", DIM),
                    ],
                ),
                (
                    "Decode",
                    [
                        (number_text(speed.get("decode"), 1), PLAIN),
                        (" tok/s", DIM),
                        ("   prefill ", DIM),
                        (number_text(speed.get("prefill")), PLAIN),
                        (" tok/s", DIM),
                    ],
                ),
                (
                    "Drafts",
                    [(f"{acceptance:.0%}", PLAIN), (" accepted", DIM)]
                    if acceptance is not None
                    else [("—", DIM)],
                ),
                ("Memory", memory_spans),
                (
                    "Pressure",
                    [
                        (memory.get("pressure") or "—", PLAIN),
                        ("  ·  thermal ", DIM),
                        (state.get("thermal_state") or "—", PLAIN),
                        ("  ·  ", DIM),
                        (
                            f"{self.memory_free}%"
                            if self.memory_free is not None
                            else "—",
                            PLAIN,
                        ),
                        (" free", DIM),
                    ],
                ),
            ]
        else:
            engine = [
                ("", [(f"nothing answers on :{self.port}", DIM)]),
                (
                    "System",
                    [
                        (
                            f"{self.memory_free}%"
                            if self.memory_free is not None
                            else "—",
                            PLAIN,
                        ),
                        (" of memory free", DIM),
                    ],
                ),
            ]
        ports = []
        for port, other in self.other_ports:
            other_dot, other_style = phase_dot(other)
            ports += [
                (f":{port} ", PLAIN),
                (f"{other_dot} {other}", other_style),
                ("   ", PLAIN),
            ]
        about = [
            (
                "Runtime",
                [(f"{self.runtime.kind} ", PLAIN), (self.runtime.version, DIM)],
            ),
            (
                "Records",
                [
                    (
                        render.clip_middle(
                            render.home(self.runtime.records), width - 16
                        ),
                        DIM,
                    )
                ],
            ),
            ("Ports", ports or [("no other port has a record", DIM)]),
        ]
        return [
            ("server", server),
            ("engine", engine),
            ("runtime", about),
            ("models in memory", self.engine_rows(width)),
        ]

    def engine_rows(self, width):
        """Each engine's line on the Status screen: the ids its models
        answer to on its endpoint, what every client's configuration names,
        and the memory line under them."""
        rows = []
        for state in self.engine_states():
            if not state.available:
                spans = [("○ ", DIM), (state.failure or "unavailable", DIM)]
            elif not state.loaded:
                spans = [("○ ", DIM), ("nothing loaded", DIM)]
            else:
                ids = ", ".join(each.id for each in state.loaded)
                spans = [
                    ("● ", ACCENT),
                    (render.clip_middle(ids, max(12, width - 40)), STRONG),
                    (f"  {render.memory_text(state.bytes)}", DIM),
                ]
            if state.endpoint and state.available:
                spans.append((f"  http://{state.endpoint}/v1", DIM))
            rows.append((state.title, spans))
        rows.append(("Memory", self.memory_spans(width)))
        return rows

    def draw_sections(self, frame, y, x, width, sections, bottom):
        for index, (title, rows) in enumerate(sections):
            if index:
                y += 1
            if y >= bottom:
                break
            frame.put(y, x, title.upper(), ACCENT_STRONG)
            frame.rule(y, DIM, x + len(title) + 1, width - len(title) - 1)
            y = self.pairs(frame, y + 1, x, width, rows, bottom=bottom)
        return y

    def draw_status(self, frame, top, bottom):
        width = frame.width - 2
        if frame.width >= 110:
            half = (frame.width - 3) // 2
            server, engine, about, _ = self.status_sections(half)
            held = ("models in memory", self.engine_rows(width))
            left = self.draw_sections(frame, top, 1, half, [server, about], bottom)
            right = self.draw_sections(
                frame, top, 2 + half, frame.width - 3 - half, [engine], bottom
            )
            y = self.draw_sections(
                frame, max(left, right) + 1, 1, width, [held], bottom
            )
        else:
            server, engine, about, held = self.status_sections(width)
            # Both engines' models right under the server: on 80 by 24 the
            # runtime is what gives way.
            y = self.draw_sections(
                frame, top, 1, width, [server, held, engine, about], bottom
            )
        # The log's last lines in the rows the sections leave, 3 at least.
        if bottom - y >= 4:
            self.draw_sections(frame, y + 1, 1, width, [("log", [])], bottom)
            frame.put(y + 1, 6, f" {render.home(self.log_path)} ", DIM)
            lines = [line for line in self.log_lines][-(bottom - y - 2) :]
            for offset, line in enumerate(lines):
                style = ACCENT if line.number is None else DIM
                frame.put(y + 2 + offset, 3, line.text, style, width - 3)

    def draw_options(self, frame, top, bottom):
        fields = form.fields()
        changes = self.changes()
        name = self.profile or "(new profile)"
        x = frame.put(top, 1, "Profile ", DIM)
        x = frame.put(top, x, name, ACCENT_STRONG)
        if changes:
            frame.put(
                top,
                x + 2,
                f"● {len(changes)} unsaved change{'s' if len(changes) != 1 else ''}",
                ACCENT,
            )
        else:
            frame.put(top, x + 2, "saved", DIM)
        profiles = list(self.config.profiles)
        if len(profiles) > 1:
            hint = f"[ ] {profiles.index(self.profile) + 1 if self.profile in profiles else '-'}/{len(profiles)}"
            frame.put(top, frame.width - render.cells(hint) - 1, hint, DIM)
        # The help pane takes the lines the focused option's help needs, at
        # most a third of the screen; the list the rest.
        help_lines = render.wrap(
            self.help_text(fields[self.option_index]), frame.width - 4
        )
        help_height = min(len(help_lines), max(3, (bottom - top) // 3)) + 2
        list_top, list_bottom = top + 1, bottom - help_height
        rows = self.option_rows()
        focus = next(
            index
            for index, (each, _) in enumerate(rows)
            if each is fields[self.option_index]
        )
        visible = list_bottom - list_top
        if focus - 1 < self.option_scroll:
            self.option_scroll = max(0, focus - 1)
        elif focus >= self.option_scroll + visible:
            self.option_scroll = focus - visible + 1
        flag_width = min(28, max(len(each.flag) for each in fields) + 2)
        for offset, (each, group) in enumerate(
            rows[self.option_scroll : self.option_scroll + visible]
        ):
            y = list_top + offset
            if each is None:
                title = form.group_title(group).upper()
                frame.put(y, 1, title, ACCENT)
                frame.rule(y, DIM, 2 + len(title), frame.width - 3 - len(title))
                continue
            focused = each is fields[self.option_index]
            if focused:
                frame.fill(y, FOCUS, 1, frame.width - 2)
            changed = each.flag in changes
            frame.put(
                y,
                1,
                "▸" if focused else "●" if changed else " ",
                FOCUS if focused else ACCENT,
            )
            frame.put(y, 3, each.flag, FOCUS if focused else PLAIN, flag_width)
            value_x = 3 + flag_width + 1
            text, style = self.value_text(each)
            if focused:
                style = FOCUS
            text = (
                render.clip_middle(text, frame.width - value_x - 2)
                if each.kind == form.PATH
                else text
            )
            frame.put(y, value_x, text, style, frame.width - value_x - 2)
        self.draw_option_help(frame, list_bottom, bottom, fields[self.option_index])
        frame.note = f"{self.option_index + 1} of {len(fields)} options"

    def value_text(self, each):
        value = self.draft.get(each.flag)
        if each.kind == form.SWITCH:
            on = bool(value) if value is not None else bool(each.default)
            return ("■ on" if on else "□ off"), (ACCENT if value is not None else DIM)
        if each.kind == form.SECRET:
            if value:
                return "•••••••• set here", ACCENT
            set_in = each.environment and os.environ.get(each.environment)
            return (f"from {each.environment}" if set_in else "none"), DIM
        if value is None or value == []:
            return each.default_text(), DIM
        if isinstance(value, list):
            return ", ".join(value), ACCENT
        return value, ACCENT

    def draw_option_help(self, frame, y, bottom, each):
        frame.rule(y)
        x = frame.put(y, 2, f" {each.flag} ", ACCENT_STRONG)
        if each.metavar:
            x = frame.put(y, x, f"{each.metavar} ", DIM)
        kind = {
            form.SWITCH: "switch",
            form.CHOICE: "choice",
            form.TEXT: "value",
            form.LIST: "list",
            form.PATH: "path",
            form.SECRET: "secret",
        }[each.kind]
        tag = f" {form.group_title(each.group)} · {kind} "
        frame.put(y, frame.width - render.cells(tag) - 2, tag, DIM)
        width = frame.width - 4
        lines = render.wrap(self.help_text(each), width)
        room = bottom - y - 2
        if len(lines) > room:
            lines = lines[: room - 1] + [
                render.clip(lines[room - 1] + " " + render.ELLIPSIS, width)
            ]
        for offset, line in enumerate(lines):
            frame.put(y + 1 + offset, 2, line, PLAIN)
        facts = []
        if each.default not in (None, []):
            facts += [("default ", DIM), (each.default_text(), PLAIN), ("  ·  ", DIM)]
        if each.environment:
            facts += [
                ("env ", DIM),
                (each.environment, PLAIN),
                (" set" if os.environ.get(each.environment) else " unset", DIM),
                ("  ·  ", DIM),
            ]
        facts += [
            ("acts on ", DIM),
            (
                f"models with {each.needs.replace('_', ' ')}"
                if each.needs
                else "every model",
                PLAIN,
            ),
        ]
        frame.spans(bottom - 1, 2, facts, width)

    def draw_profiles(self, frame, top, bottom):
        names = self.profile_names()
        if not names:
            frame.put(top + 1, 2, "No profiles yet.", PLAIN)
            frame.put(
                top + 2,
                2,
                "n makes one; 5 Models makes one of an installed model (enter).",
                DIM,
            )
            return
        self.profile_index = min(self.profile_index, len(names) - 1)
        # PROFILE and a space at least, however short the names.
        name_width = min(22, max(9, *(len(name) + 4 for name in names)))
        small = frame.width < 100
        columns = [("CONTEXT", "--max-context", 9), ("MEMORY", "--max-memory", 8)]
        if not small:
            columns += [("PORT", "--port", 6), ("DRAFT", "--draft-model", 24)]
        # The model takes what the other columns and STATE's 10 leave.
        fixed = sum(width + 1 for _, _, width in columns) + 10
        model_width = max(16, frame.width - 5 - name_width - fixed)
        frame.put(top, 3, "PROFILE", DIM, name_width)
        frame.put(top, 3 + name_width, "MODEL", DIM)
        column_x = 3 + name_width + model_width + 1
        for title, _, width in columns:
            frame.put(top, column_x, title, DIM)
            column_x += width + 1
        frame.put(top, column_x, "STATE", DIM)
        detail_height = 6
        list_bottom = bottom - detail_height
        for offset, name in enumerate(names[: list_bottom - top - 1]):
            y = top + 1 + offset
            values = self.config.profiles[name]
            focused = offset == self.profile_index
            if focused:
                frame.fill(y, FOCUS, 1, frame.width - 2)
            base = FOCUS if focused else PLAIN
            frame.put(y, 1, "▸" if focused else " ", base)
            label = name + (" ★" if name == self.config.last else "")
            frame.put(
                y,
                3,
                label,
                FOCUS
                if focused
                else (ACCENT_STRONG if name == self.config.last else PLAIN),
                name_width - 1,
            )
            lmstudio = settings.engine_of(values) == engines.LMSTUDIO
            model = values.get("model") if lmstudio else values.get("--model")
            frame.put(
                y,
                3 + name_width,
                render.clip_middle(
                    (f"{model}  ·  LM Studio" if lmstudio else model) or "(no --model)",
                    model_width - 1,
                ),
                base if model else (FOCUS if focused else ERROR),
            )
            column_x = 3 + name_width + model_width + 1
            for _, flag, width in columns:
                value = values.get(flag)
                if lmstudio:
                    value = {
                        "--max-context": values.get("context")
                        and render.tokens_text(values["context"]),
                        "--port": "1234",
                    }.get(flag)
                if flag == "--draft-model" and value:
                    value = render.clip_middle(draft_label(value), width)
                empty = "auto" if flag in ("--max-context", "--max-memory") else "—"
                frame.put(
                    y,
                    column_x,
                    value or empty,
                    base if value else (FOCUS if focused else DIM),
                    width,
                )
                column_x += width + 1
            if lmstudio and self.serving(values):
                frame.put(y, column_x, "● loaded", FOCUS if focused else ACCENT)
            elif self.serving(values):
                dot, style = phase_dot((self.state or {}).get("phase"))
                frame.put(
                    y,
                    column_x,
                    f"{dot} {(self.state or {}).get('phase')}",
                    FOCUS if focused else style,
                )
        name = names[self.profile_index]
        values = self.config.profiles[name]
        y = min(list_bottom, top + len(names) + 2)
        frame.rule(y)
        frame.put(y, 2, f" {name} ", ACCENT_STRONG)
        y += 1
        if settings.engine_of(values) == engines.LMSTUDIO:
            self.draw_lmstudio_profile(frame, y, bottom, values)
            return
        shown_flags = ("--model", "--model-dir", "--draft-model")
        for flag in shown_flags:
            if values.get(flag):
                frame.put(y, 3, flag.removeprefix("--"), DIM)
                frame.put(
                    y,
                    17,
                    render.clip_middle(render.home(values[flag]), frame.width - 19),
                    PLAIN,
                )
                y += 1
        others = [flag for flag in values if flag not in shown_flags]
        if others:
            frame.put(y, 3, "options", DIM)
            frame.put(
                y,
                17,
                render.clip(
                    ", ".join(f.removeprefix("--") for f in others), frame.width - 19
                ),
                PLAIN,
            )
            y += 1
        argv, environment = form.command_line(
            {k: v for k, v in values.items() if k != "--port"}
        )
        argv.append(f"--port={self.profile_port(values)}")
        refused = form.refusal(argv)
        lines = render.wrap("$ " + form.shown(argv, environment), frame.width - 6)
        room = bottom - y - 2
        if room > 0:
            if len(lines) > room:
                lines = lines[: room - 1] + [
                    render.clip(lines[room - 1] + " …", frame.width - 6)
                ]
            for offset, line in enumerate(lines):
                frame.put(y + 1 + offset, 3, line, PLAIN)
            y += len(lines) + 1
        if y < bottom:
            if refused:
                frame.put(y, 3, "✕ " + refused, ERROR)
            else:
                frame.put(y, 3, "✓ serve takes this command line", DIM)

    def draw_lmstudio_profile(self, frame, y, bottom, values):
        """The pane under the profiles for an LM Studio one: its keys and
        the `lms load` it runs."""
        for key in settings.LMSTUDIO_KEYS:
            if key in values and y < bottom:
                frame.put(y, 3, key, DIM)
                frame.put(y, 17, str(values[key]), PLAIN, frame.width - 19)
                y += 1
        argv = shlex.join(["lms", *engines.profile_argv(values)])
        for line in render.wrap("$ " + argv, frame.width - 6):
            if y + 1 >= bottom:
                break
            frame.put(y + 1, 3, line, PLAIN)
            y += 1
        lms = self.lms_state
        if y + 2 < bottom:
            if lms is not None and not lms.available:
                frame.put(y + 2, 3, f"✕ LM Studio is unavailable: {lms.failure}", ERROR)
            else:
                frame.put(y + 2, 3, "✓ enter loads it in LM Studio; e edits it", DIM)

    def draw_logs(self, frame, top, bottom):
        lines = self.visible_log()
        x = frame.put(
            top,
            1,
            {"server": "server log", "install": "install log"}.get(
                self.log_kind, "file"
            ),
            ACCENT_STRONG,
        )
        state_text = (
            f"paused · {self.log_unseen} new"
            if self.log_paused and self.log_unseen
            else "paused"
            if self.log_paused
            else "following"
        )
        right = [
            (state_text, ACCENT if not self.log_paused else PLAIN),
            (f" · {len(lines):,} lines", DIM),
        ]
        if self.log_filter:
            right += [(" · filter ", DIM), (self.log_filter, ACCENT)]
        length = sum(render.cells(text) for text, _ in right)
        frame.put(
            top,
            x + 2,
            render.clip_middle(
                render.home(self.log_path), max(10, frame.width - x - length - 6)
            ),
            DIM,
        )
        frame.spans(top, frame.width - length - 1, right)
        height = bottom - top - 1
        self.log_scroll = min(self.log_scroll, max(0, len(lines) - height))
        end = len(lines) - self.log_scroll
        window = lines[max(0, end - height) : end]
        pending = (
            self.log_tail.pending() if self.log_tail and not self.log_scroll else None
        )
        if pending is not None and len(window) == height:
            window = window[1:]
        number_width = max(5, len(f"{(lines[-1].number or 0) if lines else 0:,}") + 1)
        needle = self.log_filter.lower()
        y = top + 1
        for line in window:
            if line.number is None:
                frame.put(y, 1, "›".rjust(number_width), ACCENT)
                frame.put(
                    y,
                    number_width + 3,
                    line.text,
                    ACCENT,
                    frame.width - number_width - 4,
                )
            else:
                frame.put(y, 1, f"{line.number:>{number_width}}", DIM)
                self.put_highlighted(
                    frame,
                    y,
                    number_width + 3,
                    line.text,
                    needle,
                    frame.width - number_width - 4,
                )
            y += 1
        if pending is not None:
            frame.put(y, 1, " " * number_width, DIM)
            frame.put(y, number_width + 3, pending, DIM, frame.width - number_width - 4)
        if not window and pending is None:
            frame.put(
                top + 2,
                4,
                "(no lines"
                + (f" hold {self.log_filter!r})" if self.log_filter else ")"),
                DIM,
            )

    def put_highlighted(self, frame, y, x, text, needle, width):
        text = render.clip(text, width)
        if not needle:
            frame.put(y, x, text, PLAIN, width)
            return
        lower, start = text.lower(), 0
        while (found := lower.find(needle, start)) != -1:
            x = frame.put(y, x, text[start:found], PLAIN)
            x = frame.put(y, x, text[found : found + len(needle)], ACCENT_STRONG)
            start = found + len(needle)
        frame.put(y, x, text[start:], PLAIN)

    def memory_spans(self, width):
        """The memory line: what both engines hold, as one number against
        this Mac's memory, each engine's share and the rule's verdict."""
        states = self.engine_states()
        total = sum(state.bytes for state in states)
        machine = self.machine_memory
        large = [each for state in states for each in state.loaded if each.large]
        spans = [(render.memory_text(total), STRONG)]
        if machine:
            spans += [
                (f" of {render.memory_text(machine)}  ", DIM),
                (render.bar(total / machine, 16 if width >= 100 else 10), ACCENT),
            ]
        spans.append(("  ", PLAIN))
        for index, state in enumerate(states):
            if index:
                spans.append((" · ", DIM))
            spans += [
                (f"{state.title} ", DIM),
                (render.memory_text(state.bytes), PLAIN),
            ]
        if width >= 100:
            spans.append(("   ", PLAIN))
            spans.append(
                ("✓ one large model", DIM)
                if len(large) <= 1
                else (f"✕ {len(large)} large models in memory", ERROR)
            )
        return spans

    def engine_header(self, state, width):
        """An engine's line above its rows: endpoint, health, what it
        holds, the id it answers to."""
        spans = [(state.title.upper().ljust(11), ACCENT_STRONG)]
        if state.engine == engines.SPLASH:
            server = self.state or {}
            phase = server.get("phase") or "reading"
            dot, style = phase_dot(phase)
            spans += [
                (f"{state.endpoint:<17}", DIM),
                (f"{dot} {phase}", STRONG if phase == "ready" else style),
            ]
            if state.loaded:
                held = state.loaded[0]
                limit = (server.get("memory") or {}).get("limit_bytes")
                spans += [
                    ("  ", PLAIN),
                    (render.clip_middle(held.id, max(12, width // 4)), PLAIN),
                    (f"  ctx {render.tokens_text(held.context)}", DIM),
                ]
                if limit and width >= 100:
                    spans.append((f" · budget {render.memory_text(limit)}", DIM))
            elif server.get("failure"):
                spans.append((f"  {server['failure'].get('message', '')}", ERROR))
            return spans
        if not state.available:
            spans += [
                (f"{state.endpoint or '127.0.0.1:1234':<17}", DIM),
                ("○ unavailable", DIM),
                (f"  {state.failure}", DIM),
            ]
            return spans
        count = len(state.loaded)
        spans += [
            (f"{state.endpoint:<17}", DIM),
            ("● up", STRONG),
            (f" · {count} loaded" if count else " · nothing loaded", DIM),
            (f" · {len(self.library)} in the library", DIM),
        ]
        return spans

    def model_columns(self, width):
        """The columns both engines' rows share: (title, width, align),
        the model's the width the others leave."""
        if width >= 100:
            fixed = (
                ("NAME", 10, "<"),
                ("SIZE", 9, ">"),
                ("", 2, "<"),
                ("FORMAT", 7, "<"),
                ("ARCH", 14, "<"),
                ("CONTEXT", 7, ">"),
                ("", 2, "<"),
                ("STATE", 22, "<"),
            )
        else:
            fixed = (
                ("NAME", 8, "<"),
                ("SIZE", 9, ">"),
                ("", 2, "<"),
                ("CONTEXT", 7, ">"),
                ("", 2, "<"),
                ("STATE", 13, "<"),
            )
        model = max(16, width - 2 - sum(each for _, each, _ in fixed))
        return [fixed[0], ("MODEL", model, "<"), *fixed[1:]]

    def row_cells(self, row, columns):
        """A row's cells in `columns`, each (text, style)."""
        if row.state == RESIDENT:
            phase = row.phase or "ready"
            dot, style = phase_dot(phase)
            state = (
                (f"{dot} resident", ACCENT)
                if phase == "ready"
                else (f"{dot} {phase}", style)
            )
        elif row.state == LOADED:
            words = ["● loaded"]
            if row.loaded and row.loaded.status and row.loaded.status != "idle":
                words.append(row.loaded.status)
            if row.loaded and row.loaded.ttl_seconds:
                words.append(f"ttl {render.duration_text(row.loaded.ttl_seconds)}")
            state = (" · ".join(words), ACCENT)
        else:
            state = (f"○ {row.state}", DIM)
        values = {
            "NAME": (row.tag or "·", PLAIN if row.tag else DIM),
            "MODEL": (row.id, PLAIN),
            # In the memory line's unit, so that the rows add up to it.
            "SIZE": (render.memory_text(row.bytes) if row.bytes else "—", PLAIN),
            "FORMAT": (
                "embed" if row.kind == engines.EMBEDDING else (row.format or "—"),
                DIM,
            ),
            "ARCH": ((row.family or "—").lower(), DIM),
            "CONTEXT": (render.tokens_text(row.context), DIM),
            "STATE": state,
            "": ("", PLAIN),
        }
        cells = []
        for title, width, align in columns:
            text, style = values[title]
            text = (
                render.clip_middle(text, width - 1)
                if title == "MODEL"
                else render.clip(text, width - (title != "STATE"))
            )
            pad = " " * max(0, width - render.cells(text))
            cells.append((pad + text if align == ">" else text + pad, style))
        return cells

    def answers_as(self, row):
        """The id the row's engine answers on /v1/models with: the loaded
        model's, else the one its next start would take -- a profile's
        `--served-model-name`, since a Hub-served model otherwise reports its
        repository id and every client set to the short name 404s."""
        if row.loaded is not None:
            return row.loaded.id
        values = self.config.profiles.get(row.tag) if row.tag else None
        if row.engine == engines.LMSTUDIO:
            if values and values.get("identifier"):
                return values["identifier"]
            return row.model.id if row.model else row.id
        values = values or (row.entry or {}).get("options") or {}
        names = values.get("--served-model-name") or []
        names = [names] if isinstance(names, str) else names
        return names[-1] if names else (values.get("--model") or row.id)

    def row_detail(self, row, width):
        """The lines about the focused row: where it lives, what it is,
        the id it answers to, the command that loads it."""
        lines = []
        title = f"{row.tag or row.id} · {engines.TITLES[row.engine]}"
        lines.append(([(title, ACCENT_STRONG)], False))
        pairs = []
        if row.model is not None:
            model = row.model
            what = [model.display]
            if model.params:
                what.append(model.params)
            if model.vision:
                what.append("vision")
            if model.kind == engines.EMBEDDING:
                what.append("embedding")
            what.append(f"up to {render.tokens_text(model.context)} context")
            pairs.append(("Model", " · ".join(what)))
            if model.path:
                pairs.append(("File", model.path))
        elif row.entry is not None:
            pairs.append(("Model", f"{row.entry['family']} · {row.entry['format']}"))
            if row.entry.get("path"):
                pairs.append(("File", render.home(row.entry["path"])))
            if row.entry.get("draft"):
                pairs.append(("Draft", draft_label(row.entry["draft"])))
        answers = self.answers_as(row)
        if answers:
            endpoint = (
                f"127.0.0.1:{self.port}"
                if row.engine == engines.SPLASH
                else (self.lms_state.endpoint if self.lms_state else "")
            )
            pairs.append(
                (
                    "Answers as" if row.state in (RESIDENT, LOADED) else "Would serve",
                    f"{answers} on http://{endpoint}/v1" if endpoint else answers,
                )
            )
            # What a client types for this row. pi sends the model id its
            # picker names and nothing else, so an id the running server does
            # not report is a 404 however the profile is set.
            provider = "splash" if row.engine == engines.SPLASH else "lmstudio"
            pairs.append(
                ("From pi", f"pi --provider {provider} --model {answers}")
            )
        large = engines.is_large(row.kind, row.bytes)
        pairs.append(
            (
                "Memory",
                "counts as the one large model"
                if large
                else "exempt from the one-large-model rule",
            )
        )
        for label, value in pairs:
            lines.append(
                (
                    [
                        ("  ", PLAIN),
                        (label.ljust(12), DIM),
                        (render.clip_middle(value, width - 15), PLAIN),
                    ],
                    False,
                )
            )
        command = self.row_command(row)
        if command:
            for line in render.wrap("$ " + command, width - 4):
                lines.append(([("  ", PLAIN), (line, PLAIN)], False))
        return lines

    def draw_models(self, frame, top, bottom):
        width = frame.width - 2
        rows, hidden = self.visible_rows()
        self.model_index = min(self.model_index, max(0, len(rows) - 1))
        columns = self.model_columns(width)
        lines = []  # (spans, focus)
        lines.append(
            ([("MEMORY".ljust(11), ACCENT_STRONG), *self.memory_spans(width)], False)
        )
        lines.append(([], False))
        header = [("  ", PLAIN)]
        for title, each, align in columns:
            header.append(
                (title.rjust(each) if align == ">" else title.ljust(each), DIM)
            )
        lines.append((header, False))
        splash, lms = self.engine_states()
        index = 0
        for state in (splash, lms):
            lines.append((self.engine_header(state, width), False))
            group = [row for row in rows if row.engine == state.engine]
            for row in group:
                lines.append(
                    (
                        [("  ", PLAIN), *self.row_cells(row, columns)],
                        index == self.model_index,
                    )
                )
                index += 1
            if state.engine == engines.SPLASH and not group:
                lines.append(
                    (
                        [("  none: splash serve --model OWNER/REPO installs one", DIM)],
                        False,
                    )
                )
            if state.engine == engines.LMSTUDIO:
                if hidden:
                    lines.append(
                        (
                            [
                                ("  … ", DIM),
                                (f"{hidden} more in the library", PLAIN),
                                (" (space shows them)", DIM),
                            ],
                            False,
                        )
                    )
                elif self.library_open and len(self.library) > LIBRARY_PREVIEW:
                    lines.append(([("  space hides the library", DIM)], False))
        row = rows[self.model_index] if rows else None
        if row is not None:
            lines.append(([], False))
            lines.extend(self.row_detail(row, width))
        lines.append(([], False))
        lines.append(
            (
                [
                    ("DRAFTS", ACCENT_STRONG),
                    (f"  DFlash2, in {render.home(inventory.hub_cache())}", DIM),
                ],
                False,
            )
        )
        model_width = columns[1][1]
        for draft in self.drafts or []:
            lines.append(
                (
                    [
                        ("  ", PLAIN),
                        (" " * columns[0][1], PLAIN),
                        (
                            render.clip_middle(draft["repo"], model_width - 1).ljust(
                                model_width
                            ),
                            PLAIN,
                        ),
                        (render.memory_text(draft["bytes"]).rjust(9), PLAIN),
                    ],
                    False,
                )
            )
        if not self.drafts:
            lines.append(([("  none", DIM)], False))
        lines.append(([], False))
        lines.append(([("ABOUT", ACCENT_STRONG)], False))
        about = [
            ("Runtime", f"{self.runtime.kind} · {self.runtime.version}"),
            ("Release", render.home(self.runtime.root)),
            ("Models", render.home(self.runtime.models)),
            (
                "LM Studio",
                render.home(self.lmstudio.binary or engines.LMS)
                + (f" · {lms.version}" if lms.version else ""),
            ),
            (
                "Console",
                f"Python {sys.version.split()[0]} · {render.home(sys.executable)}",
            ),
            ("Settings", render.home(self.config.path)),
            ("Checkout", render.home(paths.ROOT)),
        ]
        for label, value in about:
            lines.append(
                (
                    [
                        ("  ", PLAIN),
                        (label.ljust(12), DIM),
                        (render.clip_middle(value, width - 15), PLAIN),
                    ],
                    False,
                )
            )
        height = bottom - top
        focus_line = next((index for index, (_, focus) in enumerate(lines) if focus), 0)
        if focus_line < self.models_scroll:
            self.models_scroll = focus_line
        self.models_scroll = max(0, min(self.models_scroll, len(lines) - height))
        if focus_line >= self.models_scroll + height:
            self.models_scroll = focus_line - height + 1
        for offset, (spans, focus) in enumerate(
            lines[self.models_scroll : self.models_scroll + height]
        ):
            y = top + offset
            if focus:
                frame.fill(y, FOCUS, 1, frame.width - 2)
                spans = [(text, FOCUS) for text, _ in spans]
            frame.spans(y, 1, spans, width)
            if focus:
                frame.put(y, 1, "▸", FOCUS)
        if len(lines) > height:
            more = "↓" if self.models_scroll + height < len(lines) else "↑"
            frame.note = f"lines {self.models_scroll + 1}–{min(len(lines), self.models_scroll + height)} of {len(lines)} {more}"


# -- curses -----------------------------------------------------------------------

KEY_NAMES = {
    "KEY_UP": "up",
    "KEY_DOWN": "down",
    "KEY_LEFT": "left",
    "KEY_RIGHT": "right",
    "KEY_PPAGE": "pgup",
    "KEY_NPAGE": "pgdn",
    "KEY_HOME": "home",
    "KEY_END": "end",
    "KEY_BACKSPACE": "backspace",
    "KEY_DC": "delete",
    "KEY_BTAB": "btab",
    "KEY_ENTER": "enter",
    "KEY_RESIZE": "resize",
    "\n": "enter",
    "\r": "enter",
    "\t": "tab",
    "\x1b": "esc",
    "\x7f": "backspace",
    "\x08": "backspace",
    "\x01": "ctrl-a",
    "\x05": "ctrl-e",
    "\x15": "ctrl-u",
    "\x03": "ctrl-c",
    "\x0c": "ctrl-l",
}


def key_name(key):
    """The console's name of a key curses read (get_wch)."""
    if isinstance(key, int):
        import curses

        return KEY_NAMES.get(curses.keyname(key).decode(errors="replace"), None)
    return KEY_NAMES.get(key, key)


def _attributes(curses):
    """The attribute of each style: the accent cyan (a turquoise where the
    terminal has 256 colours), dim grey, red for errors."""
    plain = curses.A_NORMAL
    attributes = dict.fromkeys(render.STYLES, plain)
    attributes[render.STRONG] = curses.A_BOLD
    attributes[render.DIM] = curses.A_DIM
    attributes[render.FOCUS] = curses.A_REVERSE
    attributes[render.SELECTED] = curses.A_UNDERLINE
    attributes[render.ACCENT] = curses.A_BOLD
    attributes[render.ACCENT_STRONG] = curses.A_BOLD
    attributes[render.ERROR] = curses.A_BOLD
    if curses.has_colors():
        curses.start_color()
        try:
            curses.use_default_colors()
            background = -1
        except curses.error:
            background = curses.COLOR_BLACK
        rich = curses.COLORS >= 256
        accent = 80 if rich else curses.COLOR_CYAN
        grey = 245 if rich else curses.COLOR_WHITE
        curses.init_pair(1, accent, background)
        curses.init_pair(2, curses.COLOR_RED, background)
        curses.init_pair(3, curses.COLOR_BLACK if not rich else 16, accent)
        curses.init_pair(4, grey, background)
        attributes[render.ACCENT] = curses.color_pair(1)
        attributes[render.ACCENT_STRONG] = curses.color_pair(1) | curses.A_BOLD
        attributes[render.ERROR] = curses.color_pair(2) | curses.A_BOLD
        attributes[render.FOCUS] = curses.color_pair(3)
        attributes[render.DIM] = curses.color_pair(4) if rich else curses.A_DIM
        attributes[render.SELECTED] = curses.A_REVERSE
    return attributes


def draw(screen, frame, attributes, curses):
    screen.erase()
    for y in range(frame.height):
        for x, text, style in frame.runs(y):
            text = text.replace("\0", "")
            if y == frame.height - 1 and x + render.cells(text) >= frame.width:
                # The last cell of the screen: writing it would scroll.
                text = text[:-1]
            try:
                screen.addstr(y, x, text, attributes[style])
            except curses.error:
                pass
    if frame.cursor is not None:
        try:
            curses.curs_set(1)
            screen.move(*frame.cursor)
        except curses.error:
            pass
    else:
        try:
            curses.curs_set(0)
        except curses.error:
            pass
    screen.noutrefresh()
    curses.doupdate()


def run(console):
    """Run the console in the terminal until q; the terminal restored however
    it ends."""
    import curses

    os.environ.setdefault("ESCDELAY", "25")

    def main(screen):
        attributes = _attributes(curses)
        screen.keypad(True)
        screen.timeout(200)
        stop = threading.Event()

        def poll():
            while not stop.is_set():
                try:
                    console.refresh()
                except Exception as error:  # shown on the screen, never raised over it
                    console.say(f"cannot read the server's state: {error}", ERROR)
                stop.wait(STATE_SECONDS)

        threading.Thread(target=poll, daemon=True).start()
        try:
            while not console.quit:
                console.poll_logs()
                height, width = screen.getmaxyx()
                draw(screen, console.render(width, height), attributes, curses)
                try:
                    key = screen.get_wch()
                except curses.error:
                    continue
                name = key_name(key)
                if name == "resize":
                    curses.update_lines_cols()
                    screen.clear()
                    continue
                if name == "ctrl-l":
                    screen.clear()
                    continue
                if name:
                    console.key(name)
        finally:
            stop.set()

    try:
        curses.wrapper(main)
    finally:
        console.close()
