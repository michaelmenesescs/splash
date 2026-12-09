import unittest

from install.tui import engines

from .tui_fake_lms import FakeLMS, fixture, missing

GB = 10**9


class LibraryTests(unittest.TestCase):
    """`lms ls --json` as recorded on this Mac (fixtures/lms-ls.json)."""

    def setUp(self):
        self.models = {
            model.id: model for model in engines.parse_library(fixture("lms-ls.json"))
        }

    def test_every_row_with_a_key_is_a_model(self):
        self.assertEqual(len(self.models), 9)
        self.assertTrue(
            all(model.engine == engines.LMSTUDIO for model in self.models.values())
        )

    def test_a_vision_row(self):
        model = self.models["qwen3.8-27b-uncensored-cyber"]
        self.assertTrue(model.vision)
        self.assertEqual(model.kind, "llm")
        self.assertEqual(model.bytes, 19905017056)
        self.assertEqual(model.family, "qwen35")
        self.assertEqual(model.format, "gguf")
        self.assertEqual(model.context, 262144)
        self.assertEqual(model.display, "Qwen3.8 27B Uncensored Cyber")

    def test_an_embedding_row(self):
        model = self.models["text-embedding-nomic-embed-text-v1.5"]
        self.assertEqual(model.kind, engines.EMBEDDING)
        self.assertFalse(model.vision)
        self.assertEqual(model.family, "nomic-bert")
        self.assertIsNone(model.params)
        self.assertFalse(engines.is_large(model.kind, model.bytes))

    def test_a_key_with_a_variant(self):
        # LM Studio names a file of a multi-file repository KEY@VARIANT.
        self.assertIn(
            "qwen4-35b-a3b-val-apex-miniplus-v3-abliterated@q4_0", self.models
        )

    def test_what_is_not_an_array_of_rows_is_no_model(self):
        for text in ("", "null", "{}", '[1, "x", {"type": "llm"}]', "not json"):
            with self.subTest(text=text):
                self.assertEqual(engines.parse_library(text), [])


class LoadedTests(unittest.TestCase):
    def test_nothing_loaded(self):
        self.assertEqual(fixture("lms-ps-empty.json").strip(), "[]")
        self.assertEqual(engines.parse_loaded(fixture("lms-ps-empty.json")), [])

    def test_a_loaded_embedding_by_its_identifier(self):
        (loaded,) = engines.parse_loaded(fixture("lms-ps-embedding.json"))
        self.assertEqual(loaded.id, "splash-fixture-embed")
        self.assertEqual(loaded.model, "text-embedding-nomic-embed-text-v1.5")
        self.assertEqual(loaded.kind, engines.EMBEDDING)
        self.assertEqual(loaded.bytes, 84106624)
        self.assertEqual(loaded.context, 2048)
        self.assertEqual(loaded.ttl_seconds, 120)
        self.assertEqual(loaded.status, "idle")
        self.assertFalse(loaded.large)

    def test_a_large_model_beside_it(self):
        chat, embed = engines.parse_loaded(fixture("lms-ps-large.json"))
        self.assertEqual((chat.id, chat.model), ("chat", "qwen3.8-27b-abliterated"))
        self.assertTrue(chat.large)
        self.assertEqual(chat.context, 32768)
        self.assertEqual(chat.ttl_seconds, 3600)
        self.assertFalse(embed.large)


class ServerTests(unittest.TestCase):
    def test_up_on_its_port(self):
        self.assertEqual(
            engines.parse_server(fixture("lms-server-status.json")), (True, 1234)
        )

    def test_down(self):
        self.assertEqual(
            engines.parse_server(fixture("lms-server-status-down.json")), (False, None)
        )
        self.assertEqual(engines.parse_server(""), (False, None))


class ProbeTests(unittest.TestCase):
    def test_up_with_an_embedding_loaded(self):
        lms = FakeLMS(ps="lms-ps-embedding.json")
        state = lms.adapter().probe()
        self.assertTrue(state.available)
        self.assertEqual(state.endpoint, "127.0.0.1:1234")
        self.assertEqual(state.version, "f2451dc")
        self.assertEqual([each.id for each in state.loaded], ["splash-fixture-embed"])
        self.assertEqual(state.bytes, 84106624)

    def test_server_down_is_a_state_not_an_error(self):
        lms = FakeLMS(up=False)
        state = lms.adapter().probe()
        self.assertFalse(state.available)
        self.assertEqual(state.failure, "server down: lms server start")
        self.assertEqual(state.loaded, [])
        # ps is never asked of a server that is down.
        self.assertNotIn(["ps", "--json"], lms.calls)

    def test_a_server_that_does_not_answer(self):
        state = FakeLMS(answers=False).adapter().probe()
        self.assertFalse(state.available)
        self.assertIn("nothing answers 127.0.0.1:1234", state.failure)

    def test_missing_lms(self):
        lms = missing()
        state = lms.probe()
        self.assertFalse(state.available)
        self.assertIn("lms not found", state.failure)
        self.assertEqual(lms.library(), [])
        self.assertEqual(lms.load(["load", "x", "-y"]), (False, lms.missing()))


class LoadArgvTests(unittest.TestCase):
    def test_a_profile_builds_the_exact_argv(self):
        values = {
            "engine": "lmstudio",
            "model": "qwen3.8-27b-abliterated",
            "context": 32768,
            "ttl": 3600,
            "gpu": "max",
        }
        self.assertEqual(
            engines.profile_argv(values),
            [
                "load",
                "qwen3.8-27b-abliterated",
                "--identifier",
                "qwen3.8-27b-abliterated",
                "-c",
                "32768",
                "--ttl",
                "3600",
                "--gpu",
                "max",
                "-y",
            ],
        )
        self.assertEqual(
            engines.profile_argv({"model": "m", "identifier": "chat", "gpu": "0.5"}),
            ["load", "m", "--identifier", "chat", "--gpu", "0.5", "-y"],
        )

    def test_gpu_takes_max_off_or_a_ratio(self):
        for good in ("max", "off", "0", "0.5", "1"):
            self.assertEqual(engines.check_gpu(good), good)
        for bad in ("all", "1.5", "-0.1", ""):
            with self.subTest(gpu=bad), self.assertRaises(ValueError):
                engines.check_gpu(bad)


def loaded(engine, ident, kind="llm", count=27 * GB):
    return engines.Loaded(ident, ident, engine, kind, count)


class ArbiterTests(unittest.TestCase):
    """One large model in memory at a time; embeddings and models under
    2 GB excepted."""

    def states(self, splash=(), lmstudio=()):
        return [
            engines.EngineState(engines.SPLASH, True, loaded=list(splash)),
            engines.EngineState(engines.LMSTUDIO, True, loaded=list(lmstudio)),
        ]

    def test_two_large_models_conflict(self):
        held = loaded(engines.LMSTUDIO, "qwen3.8-27b-abliterated", count=17 * GB)
        states = self.states(lmstudio=[held])
        self.assertEqual(
            engines.conflicts(states, engines.SPLASH, "llm", 27 * GB), [held]
        )

    def test_an_embedding_beside_a_large_model_does_not(self):
        embed = loaded(engines.LMSTUDIO, "nomic", engines.EMBEDDING, 84_106_624)
        splash = loaded(engines.SPLASH, "local/qwen4-35b-a3b")
        # A large model in, the embedding stays.
        self.assertEqual(
            engines.conflicts(
                self.states(lmstudio=[embed]), engines.SPLASH, "llm", 27 * GB
            ),
            [],
        )
        # The embedding in, the large model stays.
        self.assertEqual(
            engines.conflicts(
                self.states(splash=[splash]),
                engines.LMSTUDIO,
                engines.EMBEDDING,
                84_106_624,
            ),
            [],
        )

    def test_a_small_model_is_exempt(self):
        splash = loaded(engines.SPLASH, "local/qwen4-35b-a3b")
        self.assertEqual(
            engines.conflicts(
                self.states(splash=[splash]), engines.LMSTUDIO, "llm", 1_815_178_144
            ),
            [],
        )

    def test_a_size_not_known_counts_as_large(self):
        splash = loaded(engines.SPLASH, "local/x")
        self.assertTrue(engines.is_large("llm", None))
        self.assertEqual(
            engines.conflicts(
                self.states(splash=[splash]), engines.LMSTUDIO, "llm", None
            ),
            [splash],
        )

    def test_the_model_a_start_replaces_is_kept_out(self):
        splash = loaded(engines.SPLASH, "local/a")
        lms = loaded(engines.LMSTUDIO, "chat")
        self.assertEqual(
            engines.conflicts(
                self.states([splash], [lms]),
                engines.SPLASH,
                "llm",
                27 * GB,
                keeping={(engines.SPLASH, "local/a")},
            ),
            [lms],
        )


class SplashStateTests(unittest.TestCase):
    def test_a_ready_server_holds_its_model(self):
        state = {
            "phase": "ready",
            "model": "local/qwen4-35b-a3b",
            "memory": {"used_bytes": 18820939776},
            "context": {"limit": 131072},
        }
        engine = engines.splash_state(state, [], 8000)
        (held,) = engine.loaded
        self.assertEqual(
            (held.id, held.bytes, held.context),
            ("local/qwen4-35b-a3b", 18820939776, 131072),
        )
        self.assertTrue(held.large)
        # Its weights weigh it where it is installed: /status counts the
        # allocations alone (1.97 GB beside a 26.7 GB model, live).
        state["memory"]["used_bytes"] = 1969930240
        installed = [{"id": "local/qwen4-35b-a3b", "bytes": 26_736_000_000}]
        (held,) = engines.splash_state(state, installed, 8000).loaded
        self.assertEqual(held.bytes, 26_736_000_000)

    def test_a_stopped_server_holds_none(self):
        engine = engines.splash_state({"phase": "stopped", "model": None}, [], 8000)
        self.assertEqual(engine.loaded, [])
        self.assertTrue(engine.available)


if __name__ == "__main__":
    unittest.main()
