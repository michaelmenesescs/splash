"""A screen as cells: rows of styled text, clipped to the terminal's width
by display cells, never wrapped by the terminal. The full-screen console
draws a Frame with curses; --dump prints it as text, so what a test or a
reader of the dump sees is what the terminal shows."""

from __future__ import annotations

import os
import textwrap
import unicodedata

# The styles a cell takes. One accent colour against plain and dim text:
# the accent marks what is active (the tab, a set value, a ready server,
# a key), error what failed, focus the row the keys act on.
PLAIN = "plain"
DIM = "dim"
STRONG = "strong"
ACCENT = "accent"
ACCENT_STRONG = "accent_strong"
ERROR = "error"
FOCUS = "focus"
SELECTED = "selected"
STYLES = (PLAIN, DIM, STRONG, ACCENT, ACCENT_STRONG, ERROR, FOCUS, SELECTED)

ELLIPSIS = "…"
HOME = os.path.expanduser("~")


def cells(text):
    """The display cells `text` takes: two for a wide character, none for
    a combining one."""
    total = 0
    for character in text:
        if unicodedata.combining(character):
            continue
        total += 2 if unicodedata.east_asian_width(character) in "WF" else 1
    return total


def clip(text, width, ellipsis=True):
    """`text` in at most `width` cells, its end replaced by an ellipsis where
    it is cut; control characters, which would move the cursor, shown as
    U+FFFD."""
    text = "".join("�" if unicodedata.category(c) == "Cc" else c for c in text)
    if width <= 0:
        return ""
    if cells(text) <= width:
        return text
    limit = width - 1 if ellipsis else width
    kept, used = [], 0
    for character in text:
        size = 0 if unicodedata.combining(character) else cells(character)
        if used + size > limit:
            break
        kept.append(character)
        used += size
    return "".join(kept) + (ELLIPSIS if ellipsis else "")


def clip_middle(text, width):
    """`text` in at most `width` cells, cut in its middle: a path keeps its
    root and its file's name."""
    if cells(text) <= width:
        return text
    if width < 5:
        return clip(text, width)
    head = (width - 1) // 2
    tail = width - 1 - head
    return text[:head] + ELLIPSIS + text[len(text) - tail :]


def home(path):
    """`path` with the home folder as ~."""
    path = str(path)
    return (
        "~" + path[len(HOME) :] if path == HOME or path.startswith(HOME + "/") else path
    )


def wrap(text, width):
    """`text` as lines of at most `width` cells, its words kept whole where
    they fit."""
    if width <= 0:
        return []
    lines = []
    for paragraph in text.splitlines() or [""]:
        lines.extend(textwrap.wrap(paragraph, width, break_on_hyphens=False) or [""])
    return lines


def size_text(count):
    """A byte count in decimal units, as Finder and the release notes give
    model sizes: 26.7 GB."""
    if count is None:
        return "—"
    for unit, scale in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if count >= scale:
            return f"{count / scale:.1f} {unit}"
    return f"{count} B"


def memory_text(count):
    """Bytes of memory as About This Mac counts them, in units of 2^30 it
    calls GB: this Mac's 68,719,476,736 bytes are its 64 GB. The Models
    screen weighs each model in it too, so that its rows add up to its
    memory line: a 26.7 GB file in Finder is 24.9 GB there."""
    if count is None:
        return "—"
    value = count / 2**30
    return (
        f"{value:.0f} GB" if value >= 10 and value == int(value) else f"{value:.1f} GB"
    )


def tokens_text(count):
    """A context in tokens as a column shows it: 32k, 131k, 1M."""
    if not count:
        return "—"
    if count >= 2**20 and count % 2**20 == 0:
        return f"{count // 2**20}M"
    return f"{round(count / 1024)}k" if count >= 1024 else str(count)


def duration_text(seconds):
    if seconds is None:
        return "—"
    seconds = int(seconds)
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {seconds:02d}s"
    return f"{seconds}s"


def bar(fraction, width):
    """A meter of `width` cells, `fraction` of it full."""
    fraction = min(max(fraction or 0.0, 0.0), 1.0)
    full = round(fraction * width)
    return "█" * full + "░" * (width - full)


class Frame:
    """`height` rows of `width` cells, each a character and its style; a
    wide character's second cell holds nothing."""

    def __init__(self, width, height):
        self.width, self.height = width, height
        self.grid = [[(" ", PLAIN)] * width for _ in range(height)]
        # Where the terminal's cursor goes, (row, column), or None to hide it.
        self.cursor = None
        # A screen's note of its position, which the rule above the keys
        # shows at its right: "12 of 57 options".
        self.note = None

    def put(self, y, x, text, style=PLAIN, width=None):
        """Draw `text` at row y, column x, clipped to `width` cells and the
        frame's edge; the column after it."""
        if not 0 <= y < self.height or not 0 <= x < self.width:
            return x
        room = self.width - x if width is None else min(width, self.width - x)
        row = self.grid[y]
        for character in clip(text, room):
            size = cells(character)
            if size == 0:
                continue
            row[x] = (character, style)
            if size == 2:
                row[x + 1] = ("", style)
            x += size
        return x

    def spans(self, y, x, spans, width=None):
        """Draw (text, style) pairs one after another; the column after
        them."""
        end = self.width if width is None else min(self.width, x + width)
        for text, style in spans:
            if x >= end:
                break
            x = self.put(y, x, text, style, end - x)
        return x

    def fill(self, y, style, x=0, width=None):
        """Give the cells of row y from x the style `style`, blank ones too."""
        if not 0 <= y < self.height:
            return
        end = self.width if width is None else min(self.width, x + width)
        row = self.grid[y]
        for column in range(max(x, 0), end):
            row[column] = (row[column][0], style)

    def rule(self, y, style=DIM, x=0, width=None):
        width = self.width - x if width is None else width
        self.put(y, x, "─" * width, style)

    def box(self, top, left, height, width, style=DIM):
        """Clear the cells of a box and draw its frame."""
        for y in range(top, top + height):
            self.put(y, left, " " * width, PLAIN)
        self.put(top, left, "╭" + "─" * (width - 2) + "╮", style)
        for y in range(top + 1, top + height - 1):
            self.put(y, left, "│", style)
            self.put(y, left + width - 1, "│", style)
        self.put(top + height - 1, left, "╰" + "─" * (width - 2) + "╯", style)

    def runs(self, y):
        """Row y as (column, text, style) runs of one style each."""
        runs, row = [], self.grid[y]
        start, text, style = 0, [], row[0][1] if row else PLAIN
        for column, (character, each) in enumerate(row):
            if each != style:
                runs.append((start, "".join(text), style))
                start, text, style = column, [], each
            text.append(character)
        if text:
            runs.append((start, "".join(text), style))
        return runs

    def text(self):
        """The frame as lines of text, trailing blanks dropped."""
        return [
            "".join(character for character, _ in row).rstrip() for row in self.grid
        ]
