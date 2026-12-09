import json
import stat
import tempfile
import unittest
from pathlib import Path

from install.tui import config as settings


class ConfigTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "data" / "tui.json"

    def test_none_before_the_first_save(self):
        self.assertIsNone(settings.load(self.path))

    def test_save_then_load_keeps_every_key(self):
        config = settings.Config(path=self.path, runtime="installed", port=8123)
        config.profiles = {
            "27b": {
                "--model": "local/qwen3.8-27b",
                "--max-memory": "48G",
                "--no-webui": True,
            },
            "fn": {
                "--model": "ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF:Q2_0",
                "--allowed-origin": ["*"],
            },
        }
        config.last = "fn"
        settings.save(config)
        loaded = settings.load(self.path)
        self.assertEqual(loaded.runtime, "installed")
        self.assertEqual(loaded.port, 8123)
        self.assertEqual(loaded.profiles, config.profiles)
        self.assertEqual(loaded.last, "fn")
        self.assertEqual(loaded.logs, settings.DEFAULT_LOGS)
        self.assertEqual(
            set(json.loads(self.path.read_text())),
            {"version", "runtime", "port", "logs", "profiles", "last"},
        )

    def test_the_file_is_the_owners_alone(self):
        config = settings.Config(path=self.path)
        config.profiles = {"keyed": {"--model": "local/x", "--api-key": "secret"}}
        settings.save(config)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        settings.save(config)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["tui.json"])

    def test_values_at_their_default_are_not_stored(self):
        config = settings.Config(path=self.path)
        config.profiles = {
            "p": {
                "--model": "local/x",
                "--kv-format": "int8",
                "--no-webui": False,
                "--max-request-size": "134217728",
                "--allowed-host": [],
            }
        }
        settings.save(config)
        stored = json.loads(self.path.read_text())["profiles"]["p"]
        self.assertEqual(stored, {"--model": "local/x"})

    def write(self, body):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(body if isinstance(body, str) else json.dumps(body))

    def refused(self, body, words):
        self.write(body)
        before = self.path.read_bytes()
        with self.assertRaises(settings.ConfigError) as refused:
            settings.load(self.path)
        self.assertIn(words, str(refused.exception))
        self.assertIn(str(self.path), str(refused.exception))
        # Refused, never rewritten.
        self.assertEqual(self.path.read_bytes(), before)

    def test_an_unknown_key_is_refused(self):
        self.refused({"version": 1, "theme": "dark"}, "unknown key 'theme'")

    def test_an_unknown_option_of_a_profile_is_refused(self):
        self.refused(
            {"profiles": {"p": {"--max-memroy": "48G"}}},
            "serve takes no option '--max-memroy'",
        )

    def test_a_value_of_the_wrong_kind_is_refused(self):
        self.refused(
            {"profiles": {"p": {"--no-webui": "yes"}}}, "--no-webui takes true or false"
        )
        self.refused({"profiles": {"p": {"--allowed-origin": "*"}}}, "a list of text")

    def test_profiles_name_their_engine(self):
        config = settings.Config(path=self.path)
        config.profiles = {
            "35b": {"engine": "splash", "--model": "local/qwen4-35b-a3b"},
            "27b": {"--model": "local/qwen3.8-27b", "--kv-format": "int8"},
            "chat": {
                "engine": "lmstudio",
                "model": "qwen3.8-27b-abliterated",
                "context": 32768,
                "ttl": 3600,
                "gpu": "max",
            },
        }
        settings.save(config)
        stored = json.loads(self.path.read_text())["profiles"]
        # An LM Studio profile is kept whole; a Splash one keeps its engine
        # where it names it, and loses its options at their default.
        self.assertEqual(stored["chat"], config.profiles["chat"])
        self.assertEqual(stored["35b"], config.profiles["35b"])
        self.assertEqual(stored["27b"], {"--model": "local/qwen3.8-27b"})
        loaded = settings.load(self.path)
        self.assertEqual(settings.engine_of(loaded.profiles["chat"]), "lmstudio")
        self.assertEqual(settings.engine_of(loaded.profiles["27b"]), "splash")

    def test_an_lmstudio_profile_is_checked(self):
        def profile(**values):
            return {"profiles": {"chat": {"engine": "lmstudio", **values}}}

        self.refused(profile(), "needs a model")
        self.refused(profile(model="m", context="32k"), "context is a positive integer")
        self.refused(profile(model="m", ttl=0), "ttl is a positive integer")
        self.refused(profile(model="m", gpu="all"), "gpu is max, off or a ratio")
        self.refused(
            profile(model="m", **{"--max-memory": "48G"}), "takes no --max-memory"
        )
        self.refused(
            {"profiles": {"p": {"engine": "ollama", "model": "m"}}},
            "engine must be splash or lmstudio",
        )

    def test_a_corrupt_file_is_reported(self):
        self.refused('{"version": 1, "profiles": {', "is not JSON")
        self.refused("[]", "not a JSON object")

    def test_other_shapes_are_refused(self):
        self.refused({"runtime": "cloud"}, "runtime must be one of")
        self.refused({"port": 70000}, "port must be")
        self.refused({"last": "gone"}, "last names no profile")
        self.refused({"profiles": {"-x": {}}}, "profile name")
        self.refused({"logs": {"other": "/tmp/x"}}, "logs takes")
        self.refused({"version": 2}, "version 2")


if __name__ == "__main__":
    unittest.main()
