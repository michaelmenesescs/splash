import socket
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path

from install.tui import app, engines, runtime
from install.tui import config as settings

from .tui_fake_lms import FakeLMS, missing

STUB = Path(__file__).with_name("tui_stub_engine.py")
CHAT = {
    "engine": "lmstudio",
    "model": "qwen3.8-27b-abliterated",
    "identifier": "chat",
    "context": 32768,
    "ttl": 3600,
    "gpu": "max",
}


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class ModelsScreenTests(unittest.TestCase):
    """The Models screen over both engines: Splash's profiles against a
    stand-in for serve (tui_stub_engine.py), LM Studio's recorded `lms`
    output (tui_fake_lms.py)."""

    def setUp(self):
        # A server the console started and the memory rule then stopped is
        # reaped by the console's next poll, which a test does not wait for.
        self.enterContext(warnings.catch_warnings())
        warnings.filterwarnings(
            "ignore", "subprocess .* is still running", ResourceWarning
        )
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
        self.addCleanup(runtime.stop, self.run_, self.port, seconds=5)

    def console(self, lms, profiles=None):
        config = settings.Config(path=self.root / "tui.json", port=self.port)
        config.logs = {
            "server": str(self.root / "server.log"),
            "install": str(self.root / "install.log"),
        }
        config.profiles = profiles or {"a": {"--model": "local/a"}, "chat": dict(CHAT)}
        settings.save(config)
        console = app.Console(self.run_, config, lmstudio=lms.adapter())
        # A 64 GB Mac, whatever this one is.
        console.machine_memory = 64 * 2**30
        self.addCleanup(console.close)
        console.refresh(inventory_too=True)
        console.tab = "models"
        return console

    def screen(self, console, width=120, height=40):
        frame = console.render(width, height)
        return "\n".join(frame.text())

    def settle(self, console):
        deadline = time.monotonic() + 15
        while console.busy and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIsNone(console.busy)
        console.refresh(inventory_too=True)

    def focus(self, console, row_id):
        rows, _ = console.visible_rows()
        console.model_index = [row.id for row in rows].index(row_id)

    def start_splash(self, console):
        console.start_profile("a")
        self.settle(console)
        self.assertEqual(console.state["phase"], "ready")

    def test_both_engines_in_aligned_columns(self):
        console = self.console(FakeLMS(ps="lms-ps-embedding.json"))
        for width, height in ((80, 24), (120, 40)):
            with self.subTest(size=(width, height)):
                lines = self.screen(console, width, height).splitlines()
                text = "\n".join(lines)
                self.assertIn("SPLASH", text)
                self.assertIn("LM STUDIO  127.0.0.1:1234", text)
                self.assertIn("● up · 1 loaded · 9 in the library", text)
                # Each row by what of it survives a narrow model column.
                rows = {
                    name: next(line for line in lines if f" {part}" in line)
                    for name, part in (
                        ("local/a", "local/a "),
                        ("text-embedding-nomic-embed-text-v1.5", "text-embedding-"),
                        ("qwen3.8-27b-abliterated", "qwen3.8-27b-abliterated "),
                    )
                }
                # SIZE ends in one column, the state starts in one, whatever
                # the engine.
                header = next(line for line in lines if " SIZE " in line)
                end = header.index("SIZE") + 4
                state = header.index("STATE")
                self.assertEqual(
                    rows["text-embedding-nomic-embed-text-v1.5"][end - 6 : end],
                    "0.1 GB",
                )
                for name, line in rows.items():
                    self.assertIn(line[state], "●○", (name, line))
                self.assertEqual(
                    rows["qwen3.8-27b-abliterated"][end - 7 : end], "16.2 GB"
                )
                self.assertEqual(rows["local/a"][state:].strip(), "○ profile")
                self.assertTrue(
                    rows["text-embedding-nomic-embed-text-v1.5"][state:].startswith(
                        "● loaded"
                    )
                )
                self.assertEqual(
                    rows["qwen3.8-27b-abliterated"][state:].strip(), "○ profile"
                )

    def test_the_library_folds_and_space_shows_it(self):
        console = self.console(FakeLMS(), profiles={"a": {"--model": "local/a"}})
        text = self.screen(console)
        self.assertIn("… 6 more in the library (space shows them)", text)
        self.assertNotIn("text-embedding-nomic-embed-text-v1.5", text)
        console.key(" ")
        text = self.screen(console)
        self.assertIn("text-embedding-nomic-embed-text-v1.5", text)
        self.assertIn("space hides the library", text)
        # Embeddings come last, as embed in the format column.
        line = next(each for each in text.splitlines() if "nomic-embed" in each)
        self.assertIn(" embed ", line)

    def test_the_memory_line_is_one_number_against_the_mac(self):
        console = self.console(FakeLMS(ps="lms-ps-large.json"))
        line = next(
            each for each in self.screen(console).splitlines() if "MEMORY" in each
        )
        # chat's 17,378,626,464 bytes and the embedding's 84,106,624.
        self.assertIn("16.3 GB of 64 GB", line)
        self.assertIn("Splash 0.0 GB · LM Studio 16.3 GB", line)
        self.assertIn("✓ one large model", line)

    def test_a_splash_start_asks_to_unload_a_large_lm_studio_model(self):
        lms = FakeLMS(ps="lms-ps-large.json")
        console = self.console(lms)
        self.focus(console, "local/a")
        console.key("enter")
        self.assertIsInstance(console.modal, app.ConfirmModal)
        self.assertEqual(
            console.modal.text,
            "One large model fits in 64 GB at a time: unload chat (16.2 GB) "
            "from LM Studio, then start a?",
        )
        self.assertIn("y yes, free it and start", self.screen(console))
        console.key("y")
        self.settle(console)
        self.assertEqual(lms.actions(), [["unload", "chat"]])
        self.assertEqual(console.state["model"], "local/a")

    def test_no_and_nothing_happens(self):
        lms = FakeLMS(ps="lms-ps-large.json")
        console = self.console(lms)
        self.focus(console, "local/a")
        console.key("enter")
        console.key("n")
        self.assertIsNone(console.modal)
        self.assertIsNone(console.busy)
        self.assertEqual(lms.actions(), [])
        self.assertIsNone(runtime.holder(self.run_, self.port))

    def test_an_embedding_beside_it_asks_nothing(self):
        lms = FakeLMS(ps="lms-ps-embedding.json")
        console = self.console(lms)
        self.focus(console, "local/a")
        console.key("enter")
        self.assertIsNone(console.modal)
        self.settle(console)
        self.assertEqual(lms.actions(), [])
        self.assertEqual(console.state["model"], "local/a")

    def test_an_lm_studio_load_asks_to_stop_splash(self):
        lms = FakeLMS()
        console = self.console(lms)
        self.start_splash(console)
        self.focus(console, "qwen3.8-27b-abliterated")
        console.key("enter")
        self.assertIsInstance(console.modal, app.ConfirmModal)
        self.assertRegex(
            console.modal.text,
            r"^One large model fits in 64 GB at a time: stop Splash's local/a "
            r"\(\d+\.\d GB\) on :\d+, then load chat\?$",
        )
        console.key("y")
        self.settle(console)
        self.assertIsNone(runtime.holder(self.run_, self.port))
        self.assertEqual(
            lms.actions(),
            [
                [
                    "load",
                    "qwen3.8-27b-abliterated",
                    "--identifier",
                    "chat",
                    "-c",
                    "32768",
                    "--ttl",
                    "3600",
                    "--gpu",
                    "max",
                    "-y",
                ]
            ],
        )

    def test_an_embedding_loads_beside_splash_without_a_question(self):
        lms = FakeLMS()
        console = self.console(lms)
        self.start_splash(console)
        console.key(" ")
        self.focus(console, "text-embedding-nomic-embed-text-v1.5")
        console.key("enter")
        self.assertIsNone(console.modal)
        self.settle(console)
        self.assertEqual(
            lms.actions(),
            [
                [
                    "load",
                    "text-embedding-nomic-embed-text-v1.5",
                    "--identifier",
                    "text-embedding-nomic-embed-text-v1.5",
                    "-y",
                ]
            ],
        )
        self.assertEqual(console.state["phase"], "ready")

    def test_a_load_is_refused_while_lm_studio_is_unavailable(self):
        for lms, reason in (
            (FakeLMS(up=False), "server down: lms server start"),
            (None, "lms not found"),
        ):
            with self.subTest(reason=reason):
                fake = lms
                adapter = fake.adapter() if fake else missing()
                console = self.console(FakeLMS())
                console.lmstudio = adapter
                console.refresh(inventory_too=True)
                text = self.screen(console)
                self.assertIn("○ unavailable", text)
                self.assertIn(reason, text)
                console.confirm_start("chat")
                self.assertIsNone(console.modal)
                self.assertIn(f"LM Studio is unavailable: {reason}", console.message[0])
                if fake:
                    self.assertEqual(fake.actions(), [])

    def test_unload_and_free(self):
        lms = FakeLMS(ps="lms-ps-large.json")
        console = self.console(lms)
        self.focus(console, "qwen3.8-27b-abliterated")
        console.key("u")
        self.settle(console)
        console.key("f")
        self.assertTrue(
            console.modal.text.startswith("Unload chat, splash-fixture-embed (16.3 GB)")
        )
        console.key("y")
        self.settle(console)
        self.assertEqual(lms.actions(), [["unload", "chat"], ["unload", "--all"]])

    def test_the_status_screen_names_what_each_engine_answers_as(self):
        console = self.console(FakeLMS(ps="lms-ps-large.json"))
        console.tab = "status"
        text = self.screen(console)
        self.assertIn("MODELS IN MEMORY", text)
        self.assertIn("chat, splash-fixture-embed", text)
        self.assertIn("http://127.0.0.1:1234/v1", text)

    def test_an_lm_studio_profile_is_edited_key_by_key(self):
        console = self.console(FakeLMS())
        console.tab = "profiles"
        console.profile_index = list(console.config.profiles).index("chat")
        console.key("e")
        self.assertIsInstance(console.modal, app.ChoiceModal)
        console.key("j")
        console.key("j")  # context
        console.key("enter")
        console.key("ctrl-u")
        for character in "32k":
            console.key(character)
        console.key("enter")
        self.assertIn("context is a positive integer", self.screen(console))
        console.key("ctrl-u")
        for character in "65536":
            console.key(character)
        console.key("enter")
        self.assertIsInstance(console.modal, app.ChoiceModal)
        self.assertEqual(
            settings.load(console.config.path).profiles["chat"]["context"], 65536
        )

    def test_a_library_model_becomes_a_profile(self):
        console = self.console(FakeLMS(), profiles={"a": {"--model": "local/a"}})
        self.focus(console, "qwen4-35b-a3b-val-apex-miniplus-v3-abliterated@?")
        console.key("e")
        stored = settings.load(console.config.path).profiles
        self.assertEqual(
            # '@?' is no part of a name, and a name is 32 characters.
            stored["qwen4-35b-a3b-val-apex-miniplus"],
            {
                "engine": engines.LMSTUDIO,
                "model": "qwen4-35b-a3b-val-apex-miniplus-v3-abliterated@?",
            },
        )


if __name__ == "__main__":
    unittest.main()
