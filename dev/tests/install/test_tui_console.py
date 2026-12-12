import json
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path

from install.tui import app, form, render, runtime
from install.tui import config as settings

from .tui_fake_lms import FakeLMS

SIZES = ((80, 24), (120, 40))


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class ConsoleTests(unittest.TestCase):
    """The full-screen console, driven by key names and read as the text
    its frames hold: what --dump prints and curses draws."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        run = runtime.Runtime(
            kind="installed",
            root=self.root,
            command=(sys.executable, "-c", "pass"),
            records=self.root / "records",
            models=self.root / "models",
            version="9.9.9",
            python=sys.executable,
        )
        config = settings.Config(path=self.root / "tui.json", port=free_port())
        config.logs = {
            "server": str(self.root / "server.log"),
            "install": str(self.root / "install.log"),
        }
        config.profiles = {
            "27b": {"--model": "local/qwen3.8-27b"},
            "fn": {"--model": "owner/repo:Q2_0"},
        }
        config.last = "27b"
        settings.save(config)
        Path(config.logs["server"]).write_text(
            "starting\nmodel ready\nserving requests\n"
        )
        self.lms = FakeLMS()
        self.console = app.Console(run, config, lmstudio=self.lms.adapter())
        self.addCleanup(self.console.close)
        self.console.refresh(inventory_too=True)

    def keys(self, *names):
        for name in names:
            self.console.key(name)

    def type(self, text):
        self.keys(*text)

    def screen(self, width=80, height=24):
        frame = self.console.render(width, height)
        lines = frame.text()
        self.assertEqual(len(lines), height)
        for line in lines:
            self.assertLessEqual(render.cells(line), width, line)
        return "\n".join(lines)

    def focus(self, flag):
        self.console.tab = "options"
        self.console.option_index = [f.flag for f in form.fields()].index(flag)

    def test_every_screen_draws_at_both_sizes(self):
        for name, title in app.TABS:
            for width, height in SIZES:
                with self.subTest(screen=name, size=(width, height)):
                    self.console.tab = name
                    text = self.screen(width, height)
                    lines = text.splitlines()
                    self.assertIn("◆ Splash 9.9.9", lines[0])
                    self.assertIn(f"{TABS_NUMBER[name]} {title}", lines[1])
                    self.assertIn("? keys", lines[-1])

    def test_the_header_names_the_runtime_and_its_version(self):
        # The version the header shows is the runtime's own: a source
        # checkout's tag, a release's release.json, never a placeholder
        # repeated beside the kind that says it ("source · source
        # checkout" was the header before the version came from the tree).
        lines = self.screen().splitlines()
        self.assertIn("◆ Splash 9.9.9 · installed runtime", lines[0])
        self.console.runtime = runtime.Runtime(
            kind="source",
            root=self.root,
            command=(sys.executable, "-c", "pass"),
            records=self.root / "records",
            models=self.root / "models",
            version="1.8.0-m1-63-ga00e2d2e",
            python=sys.executable,
        )
        lines = self.screen().splitlines()
        self.assertIn("◆ Splash 1.8.0-m1-63-ga00e2d2e · source runtime", lines[0])

    def test_a_terminal_too_small_is_said(self):
        text = self.screen(50, 10)
        self.assertIn("needs 60x16", text)

    def test_tabs_switch_by_number_and_tab(self):
        self.keys("3")
        self.assertEqual(self.console.tab, "profiles")
        self.keys("tab", "tab")
        self.assertEqual(self.console.tab, "models")
        self.keys("btab")
        self.assertEqual(self.console.tab, "logs")

    def test_a_bad_value_stays_with_the_parsers_words_until_fixed(self):
        self.focus("--max-memory")
        self.keys("enter")
        self.type("lots")
        self.keys("enter")
        self.assertIsInstance(self.console.modal, app.TextModal)
        text = self.screen()
        self.assertIn("› lots", text)
        self.assertIn("✕ must be 'auto' or a positive byte count", text)
        self.assertIn("Metal memory budget", text)
        self.keys("ctrl-u")
        self.type("48G")
        self.keys("enter")
        self.assertIsNone(self.console.modal)
        self.assertEqual(self.console.draft["--max-memory"], "48G")
        self.assertIn("● 1 unsaved change", self.screen())
        self.assertNotIn(
            "--max-memory",
            json.loads(self.console.config.path.read_text())["profiles"]["27b"],
        )
        self.keys("w")
        stored = json.loads(self.console.config.path.read_text())["profiles"]["27b"]
        self.assertEqual(
            stored, {"--model": "local/qwen3.8-27b", "--max-memory": "48G"}
        )
        self.assertIn("saved", self.screen())

    def test_switches_toggle_and_reset(self):
        self.focus("--no-webui")
        self.keys(" ")
        self.assertIs(self.console.draft["--no-webui"], True)
        self.keys("d")
        self.assertNotIn("--no-webui", self.console.draft)

    def test_a_choice_cycles_through_its_default(self):
        # --kv-format's choices since 1.8: the int8 default (kept out of the
        # profile), then bf16, then the 4-bit nvfp4, then the default again.
        self.focus("--kv-format")
        self.keys(" ")
        self.assertEqual(self.console.draft["--kv-format"], "bf16")
        self.keys(" ")
        self.assertEqual(self.console.draft["--kv-format"], "nvfp4")
        self.keys(" ")
        self.assertNotIn("--kv-format", self.console.draft)

    def test_a_list_takes_items_separated_by_commas(self):
        self.focus("--allowed-origin")
        self.keys("enter")
        self.type("*, tauri://localhost")
        self.keys("enter")
        self.assertEqual(
            self.console.draft["--allowed-origin"], ["*", "tauri://localhost"]
        )

    def test_a_secret_is_never_drawn(self):
        self.focus("--api-key")
        self.keys("enter")
        self.type("hunter2-key")
        self.assertNotIn("hunter2", self.screen())
        self.keys("enter")
        text = self.screen()
        self.assertNotIn("hunter2", text)
        self.assertIn("set here", text)

    def test_serves_refusal_keeps_the_profile_unsaved(self):
        before = self.console.config.path.read_text()
        self.focus("--cache-dir")
        self.keys("enter", "/", "ctrl-u")
        self.type(str(self.root))
        self.keys("enter")
        self.assertEqual(self.console.draft["--cache-dir"], str(self.root))
        self.keys("w")
        self.assertIn("--cache-dir needs --persistent-cache", self.screen())
        self.assertEqual(self.console.config.path.read_text(), before)

    def test_the_path_picker_browses_folders(self):
        (self.root / "cache folder").mkdir()
        self.focus("--cache-dir")
        self.console.draft["--cache-dir"] = str(self.root)
        self.keys("enter")
        modal = self.console.modal
        self.assertIsInstance(modal, app.PathModal)
        self.assertEqual(modal.folder, self.root)
        self.assertIn("cache folder/", self.screen())
        modal.index = [name for name, _ in modal.entries].index("cache folder")
        self.keys("enter", " ")
        self.assertEqual(
            self.console.draft["--cache-dir"], str(self.root / "cache folder")
        )

    def test_changes_survive_only_a_save(self):
        self.focus("--max-context")
        self.console.draft["--max-context"] = "64K"
        self.keys("q")
        self.assertIsInstance(self.console.modal, app.ConfirmModal)
        self.assertIn("unsaved", self.screen())
        self.keys("n")
        self.assertFalse(self.console.quit)
        self.keys("u")
        self.assertEqual(self.console.changes(), [])
        self.keys("q")
        self.assertTrue(self.console.quit)

    def test_profiles_are_made_renamed_and_deleted(self):
        self.keys("3", "c", "ctrl-u")
        self.type("fast")
        self.keys("enter")
        self.assertIn("fast", self.console.config.profiles)
        self.keys("R", "ctrl-u")
        self.type("quick")
        self.keys("enter")
        stored = json.loads(self.console.config.path.read_text())["profiles"]
        self.assertIn("quick", stored)
        self.assertNotIn("fast", stored)
        self.keys("D", "y")
        self.assertNotIn(
            "quick", json.loads(self.console.config.path.read_text())["profiles"]
        )

    def test_a_profile_name_is_checked(self):
        self.keys("3", "n")
        self.type("-bad")
        self.keys("enter")
        self.assertIn("profile name", self.screen())

    def test_the_log_filters_and_pauses(self):
        self.keys("4")
        self.assertIn("serving requests", self.screen())
        self.keys("/")
        self.type("ready")
        self.keys("enter")
        text = self.screen()
        self.assertIn("model ready", text)
        self.assertNotIn("serving requests", text)
        self.keys("esc", "p")
        with open(self.console.config.logs["server"], "a") as log:
            log.write("one more\n")
        self.console.poll_logs()
        self.assertIn("paused · 1 new", self.screen())
        self.keys("G")
        self.assertIn("one more", self.screen())

    def test_status_shows_a_stopped_port_and_the_default_profile(self):
        text = self.screen()
        self.assertIn("○ stopped", text)
        self.assertIn("default 27b", text)

    def test_the_models_screen_shows_the_profiles_command(self):
        self.keys("5")
        text = self.screen(120, 40)
        self.assertIn("splash serve --model=local/qwen3.8-27b", text)


STUB = Path(__file__).with_name("tui_stub_engine.py")


class ConsoleStartTests(unittest.TestCase):
    """Start, restart and stop from the console's keys, against a stand-in
    for serve (tui_stub_engine.py)."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        records = self.root / "records"
        self.run_ = runtime.Runtime(
            kind="installed",
            root=self.root,
            command=(sys.executable, str(STUB)),
            records=records,
            models=self.root / "models",
            version="stub",
            python=sys.executable,
            environment={"STUB_RECORDS": str(records)},
        )
        self.port = free_port()
        config = settings.Config(path=self.root / "tui.json", port=self.port)
        config.logs = {
            "server": str(self.root / "server.log"),
            "install": str(self.root / "install.log"),
        }
        config.profiles = {"a": {"--model": "local/a"}, "b": {"--model": "local/b"}}
        settings.save(config)
        self.lms = FakeLMS()
        self.console = app.Console(self.run_, config, lmstudio=self.lms.adapter())
        self.addCleanup(self.console.close)
        self.addCleanup(runtime.stop, self.run_, self.port, seconds=5)

    def settle(self):
        deadline = time.monotonic() + 15
        while self.console.busy and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIsNone(self.console.busy)
        self.console.refresh()

    def test_start_switch_and_stop_from_the_keys(self):
        self.console.key("3")
        self.console.key("enter")
        self.settle()
        self.assertEqual(self.console.state["phase"], "ready")
        self.assertEqual(self.console.state["model"], "local/a")
        self.assertEqual(self.console.config.last, "a")
        first = self.console.state["pid"]
        text = "\n".join(self.console.render(80, 24).text())
        self.assertIn("● ready", text)
        # Another profile stops the server first: one model at a time.
        self.console.key("j")
        self.console.key("enter")
        self.assertIsInstance(self.console.modal, app.ConfirmModal)
        self.assertIn("stop local/a", "\n".join(self.console.render(80, 24).text()))
        self.console.key("y")
        self.settle()
        self.assertEqual(self.console.state["model"], "local/b")
        self.assertNotEqual(self.console.state["pid"], first)
        # Restart: the profile serving, again.
        self.console.key("1")
        self.console.key("r")
        self.console.key("y")
        self.settle()
        self.assertEqual(self.console.state["model"], "local/b")
        self.console.key("x")
        self.console.key("y")
        self.settle()
        self.assertEqual(self.console.state["phase"], "stopped")
        log = Path(self.console.config.logs["server"]).read_text()
        self.assertEqual(log.count("── Starting"), 3)

    def test_a_failed_start_is_said(self):
        self.run_.environment["STUB_MODE"] = "fail"
        self.console.key("3")
        self.console.key("enter")
        self.settle()
        self.assertIn("a failed: stub: the model does not fit", self.console.message[0])
        self.assertIn("✕ failed", "\n".join(self.console.render(80, 24).text()))


TABS_NUMBER = {name: number for number, (name, _) in enumerate(app.TABS, 1)}


if __name__ == "__main__":
    unittest.main()
