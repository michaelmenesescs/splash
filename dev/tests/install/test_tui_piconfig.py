"""pi's models.json, derived from the engines: the ids, windows and names
each engine implies, what a write keeps, and what it refuses."""

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from install.tui import engines, piconfig

# Two installations, as inventory.installed gives them: the options whose
# selection link is theirs, and the record's family, window, reasoning and
# vision.
QWEN4 = {
    "id": "local/qwen4-35b-a3b",
    "family": "Qwen4-35B-A3B",
    "format": "gguf",
    "path": "/models/qwen4.gguf",
    "bytes": 26_700_000_000,
    "draft": "RadixArk/Qwen4-35B-A3B-Dflash2",
    "resident": True,
    "options": {"--model": "local/qwen4-35b-a3b", "--model-dir": "/models/qwen4.gguf"},
    "context": 262144,
    "reasoning": True,
    "vision": False,
}
FLASH = {
    "id": "ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF:Q2_0",
    "family": "Qwen3.8-Flash-Next",
    "format": "gguf",
    "path": "/models/fn",
    "bytes": 66_400_000_000,
    "draft": "incoai/Qwen3.8-Flash-Next-DFlash2",
    "resident": False,
    "options": {
        "--model": "ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF:Q2_0",
        "--draft-model": "incoai/Qwen3.8-Flash-Next-DFlash2",
    },
    "context": 262144,
    "reasoning": True,
    "vision": False,
}

PROFILES = {
    "35b": {
        "--model": "local/qwen4-35b-a3b",
        "--model-dir": "/models/qwen4.gguf",
        "--max-memory": "48G",
        "--max-context": "131072",
    },
    "fn": {
        "--model": "ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF:Q2_0",
        "--draft-model": "incoai/Qwen3.8-Flash-Next-DFlash2",
        "--max-context": "131072",
        "--served-model-name": ["qwen3.8-flash-next"],
        "--announce-served-name": True,
    },
    # A profile for a model whose installation is not on this Mac yet.
    "27b-cyber": {
        "--model": "local/qwen3.8-27b-cyber",
        "--model-dir": "/models/cyber.gguf",
        "--max-memory": "48G",
        "--max-context": "65536",
    },
    "embed": {"engine": "lmstudio", "model": "nomic", "context": 2048, "ttl": 900},
}


def library():
    """What `lms ls --json` says: a language model, a vision one, a small
    variant and an embedding."""
    common = dict(engine=engines.LMSTUDIO, format="gguf", family="qwen4exp")
    return [
        engines.Model(
            id="qwen4-35b-a3b",
            display="Qwen4 35B A3B",
            kind="llm",
            bytes=27_350_000_000,
            context=1048576,
            path="/lms/qwen4.gguf",
            vision=True,
            **common,
        ),
        engines.Model(
            id="inkling-2-mini",
            display="Inkling 2 Mini",
            kind="llm",
            bytes=11_630_000_000,
            context=262144,
            path="/lms/inkling.gguf",
            **common,
        ),
        engines.Model(
            id="nomic",
            display="Nomic Embed",
            kind=engines.EMBEDDING,
            bytes=84_000_000,
            context=2048,
            path="/lms/nomic.gguf",
            **common,
        ),
    ]


def sources(installed=None, profiles=None, live=None):
    return piconfig.Sources(
        installed=[QWEN4, FLASH] if installed is None else installed,
        profiles=dict(PROFILES if profiles is None else profiles),
        live=live,
        library=library(),
    )


class SplashEntries(unittest.TestCase):
    def entries(self, generated):
        return {entry["id"]: entry for entry in generated[piconfig.SPLASH]}

    def test_profile_ids_and_windows(self):
        found = self.entries(piconfig.generate(sources()))
        # The profile's --served-model-name is the id, with its window.
        self.assertEqual(
            found["qwen3.8-flash-next"]["contextWindow"], 131072, found.keys()
        )
        # The model's own id is the id where no profile renames it.
        self.assertEqual(found["local/qwen4-35b-a3b"]["contextWindow"], 131072)
        self.assertEqual(found["qwen3.8-flash-next"]["name"], "Qwen3.8-Flash-Next (Splash)")
        self.assertEqual(found["local/qwen4-35b-a3b"]["maxTokens"], 16384)
        self.assertEqual(found["local/qwen4-35b-a3b"]["input"], ["text"])

    def test_a_profile_without_an_installation_still_names_its_id(self):
        # `splash start 27b-cyber` installs it; dropping the id first would
        # make the picker lose a model the user has on disk.
        found = self.entries(piconfig.generate(sources(installed=[QWEN4])))
        self.assertIn("local/qwen3.8-27b-cyber", found)
        self.assertEqual(found["local/qwen3.8-27b-cyber"]["contextWindow"], 65536)

    def test_the_native_window_is_the_fallback(self):
        found = self.entries(
            piconfig.generate(sources(installed=[FLASH], profiles={}))
        )
        self.assertEqual(
            found["ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF:Q2_0"]["contextWindow"],
            262144,
        )

    def test_the_live_id_is_added(self):
        live = {
            "data": [
                {"id": "local/qwen4-35b-a3b", "owned_by": "splash"},
                {"id": "ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF:Q2_0",
                 "owned_by": "splash", "context_length": 131072},
            ]
        }
        found = self.entries(piconfig.generate(sources(installed=[QWEN4], profiles={}, live=live)))
        self.assertEqual(
            found["ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF:Q2_0"]["contextWindow"],
            131072,
        )


class LMStudioEntries(unittest.TestCase):
    def entries(self):
        generated = piconfig.generate(sources())
        return {entry["id"]: entry for entry in generated[piconfig.LMSTUDIO]}

    def test_ids_are_the_model_keys_and_names_the_display_names(self):
        found = self.entries()
        self.assertEqual(sorted(found), ["inkling-2-mini", "qwen4-35b-a3b"])
        self.assertEqual(found["qwen4-35b-a3b"]["name"], "Qwen4 35B A3B (LM Studio)")
        self.assertEqual(found["qwen4-35b-a3b"]["input"], ["text", "image"])

    def test_embeddings_are_left_out(self):
        self.assertNotIn("nomic", self.entries())

    def test_the_window_is_what_it_loads_with(self):
        # pi's default where no profile sets one, never above capacity.
        self.assertEqual(self.entries()["inkling-2-mini"]["contextWindow"], 128000)
        # A profile's -c wins, and capacity still caps it.
        profiles = {"embed": PROFILES["embed"], "nomic": {"engine": "lmstudio", "model": "nomic", "context": 4096}}
        library_with_nomic = [
            each for each in library() if each.kind != engines.EMBEDDING
        ] + [
            engines.Model(
                id="nomic", display="Nomic", kind="llm", engine=engines.LMSTUDIO,
                family=None, bytes=None, format="gguf", context=2048, path=None,
            )
        ]
        found = piconfig.lmstudio_models(library_with_nomic, profiles)
        windows = {entry["id"]: entry["contextWindow"] for entry in found}
        self.assertEqual(windows["nomic"], 2048)


class TheFile(unittest.TestCase):
    def setUp(self):
        self.directory = Path(tempfile.mkdtemp())
        self.path = self.directory / "models.json"

    def test_a_hand_kept_file_keeps_what_the_generator_does_not_own(self):
        self.path.write_text(
            json.dumps(
                {
                    "theme": "dark",
                    "providers": {
                        "other": {"baseUrl": "http://elsewhere", "models": []},
                        "splash": {
                            "baseUrl": "http://127.0.0.1:9000/v1",
                            "apiKey": "from-file",
                            "models": [
                                {
                                    "id": "local/qwen4-35b-a3b",
                                    "reasoning": False,
                                    "name": "mine",
                                    "thinkingLevelMap": {"off": "none"},
                                    "compat": {"supportsMidConvoSystemMessages": True},
                                }
                            ],
                        },
                    },
                }
            )
        )
        body = piconfig.merged(piconfig.read(self.path), piconfig.generate(sources()))
        self.assertEqual(body["theme"], "dark")
        self.assertIn("other", body["providers"])
        splash = body["providers"]["splash"]
        self.assertEqual(splash["baseUrl"], "http://127.0.0.1:9000/v1")
        self.assertEqual(splash["apiKey"], "from-file")
        qwen4 = next(
            each for each in splash["models"] if each["id"] == "local/qwen4-35b-a3b"
        )
        self.assertIs(qwen4["reasoning"], False)
        self.assertEqual(qwen4["thinkingLevelMap"], {"off": "none"})
        self.assertTrue(qwen4["compat"]["supportsMidConvoSystemMessages"])
        # The generator's own keys are regenerated, the hand name is not kept.
        self.assertEqual(qwen4["name"], "Qwen4-35B-A3B (Splash)")
        self.assertEqual(splash["api"], "openai-completions")

    def test_a_file_with_comments_is_refused(self):
        self.path.write_text('{ "providers": {} } // mine\n')
        with self.assertRaises(piconfig.PiConfigError) as refused:
            piconfig.read(self.path)
        self.assertIn("plain JSON", str(refused.exception))

    def test_write_keeps_one_generation_and_a_private_mode(self):
        self.path.write_text(json.dumps({"providers": {}}))
        os.chmod(self.path, 0o644)
        piconfig.run(sources(), self.path, write_file=True)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        backup = self.path.with_name("models.json.bak")
        self.assertEqual(json.loads(backup.read_text()), {"providers": {}})
        written = json.loads(self.path.read_text())
        ids = {
            provider: [each["id"] for each in written["providers"][provider]["models"]]
            for provider in ("splash", "lmstudio")
        }
        self.assertEqual(
            sorted(ids["splash"]),
            ["local/qwen3.8-27b-cyber", "local/qwen4-35b-a3b", "qwen3.8-flash-next"],
        )
        self.assertEqual(sorted(ids["lmstudio"]), ["inkling-2-mini", "qwen4-35b-a3b"])

    def test_a_write_through_a_symlink_keeps_the_link(self):
        real = self.directory / "dotfiles" / "models.json"
        real.parent.mkdir()
        real.write_text(json.dumps({"providers": {}}))
        link = self.directory / "models.json"
        link.symlink_to(real)
        piconfig.run(sources(), link, write_file=True)
        self.assertTrue(link.is_symlink())
        self.assertIn("providers", json.loads(real.read_text()))

    def test_a_file_in_step_is_not_rewritten(self):
        piconfig.run(sources(), self.path, write_file=True)
        before = self.path.stat().st_mtime_ns
        result = piconfig.run(sources(), self.path, write_file=True)
        self.assertEqual(result.changes, [])
        self.assertEqual(self.path.stat().st_mtime_ns, before)


class Differences(unittest.TestCase):
    def test_order_alone_is_no_difference(self):
        body = piconfig.merged({}, piconfig.generate(sources()))
        reversed_body = json.loads(json.dumps(body))
        for provider in reversed_body["providers"].values():
            provider["models"].reverse()
        self.assertEqual(piconfig.differences(body, reversed_body), [])

    def test_a_line_per_added_removed_and_changed_id(self):
        body = piconfig.merged({}, piconfig.generate(sources()))
        other = json.loads(json.dumps(body))
        models = other["providers"]["splash"]["models"]
        models.pop()
        models.append({"id": "local/added", "contextWindow": 1})
        models[0]["contextWindow"] = 4096
        lines = piconfig.differences(body, other)
        self.assertTrue(any(line.startswith("+ splash local/added") for line in lines), lines)
        self.assertTrue(any(line.startswith("- splash ") for line in lines), lines)
        self.assertTrue(any(line.startswith("~ splash ") and "contextWindow" in line for line in lines), lines)


class Settings(unittest.TestCase):
    def test_a_default_that_the_new_set_lacks_is_named(self):
        directory = Path(tempfile.mkdtemp())
        path = directory / "models.json"
        (directory / "settings.json").write_text(
            json.dumps({"defaultProvider": "splash", "defaultModel": "gone"})
        )
        body = piconfig.merged({}, piconfig.generate(sources()))
        warning = piconfig.default_warning(path, body)
        self.assertIn("splash/gone", warning)
        self.assertFalse(os.path.exists(path))

    def test_a_default_in_the_set_says_nothing(self):
        directory = Path(tempfile.mkdtemp())
        path = directory / "models.json"
        (directory / "settings.json").write_text(
            json.dumps({"defaultProvider": "splash", "defaultModel": "local/qwen4-35b-a3b"})
        )
        self.assertIsNone(
            piconfig.default_warning(path, piconfig.merged({}, piconfig.generate(sources())))
        )


if __name__ == "__main__":
    unittest.main()
