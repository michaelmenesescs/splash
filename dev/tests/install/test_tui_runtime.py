import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

from install import models as model_artifacts
from install.tui import cli, inventory, runtime
from install.tui import config as settings

from .tui_fake_lms import FakeLMS, missing

STUB = Path(__file__).with_name("tui_stub_engine.py")


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def install_model(models_root, folder, family="Qwen3.8-27B"):
    """A local model's installation, as local.py publishes one: its
    assembly's record and the selection link serve computes for it."""
    target = folder / "weights" / "model.gguf"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"GGUF" + bytes(4096))
    draft = folder / "draft"
    draft.mkdir()
    (draft / "config.json").write_text("{}")
    digest = "0" * 64

    def entry(path):
        status = path.stat()
        return {
            "path": str(path),
            "bytes": status.st_size,
            "mtime_ns": status.st_mtime_ns,
            "ctime_ns": status.st_ctime_ns,
            "digest": digest,
        }

    record = {
        "version": 1,
        "model": str(target),
        "family": family,
        "target_format": "gguf",
        "vision_format": "none",
        "metadata": digest,
        "sources": {
            "target": {"repo": str(target), "revision": None},
            "draft": {"repo": str(draft), "revision": None},
        },
        "files": {
            "target/model.gguf": entry(target),
            "draft/config.json": entry(draft / "config.json"),
        },
    }
    assembly = models_root / ".resolved" / ("a" * 64)
    assembly.mkdir(parents=True)
    (assembly / "model.json").write_text(json.dumps(record))
    link = model_artifacts.local_selection_link(models_root, target, draft, None, True)
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(assembly)
    return target, draft


class StubRuntimeTests(unittest.TestCase):
    """start, status and stop through the console's commands against a
    stand-in for serve (tui_stub_engine.py)."""

    def setUp(self):
        # A start returns while the server it started runs on, as it must:
        # Python's word for the process handle it drops is no leak here.
        self.enterContext(warnings.catch_warnings())
        warnings.filterwarnings(
            "ignore", "subprocess .* is still running", ResourceWarning
        )
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.records = self.root / "records"
        self.models = self.root / "models"
        self.models.mkdir()
        self.port = free_port()
        self.runtime = runtime.Runtime(
            kind="installed",
            root=self.root,
            command=(sys.executable, str(STUB)),
            records=self.records,
            models=self.models,
            version="stub",
            python=sys.executable,
            environment={
                "STUB_RECORDS": str(self.records),
                "STUB_ARGV": str(self.root / "argv"),
            },
        )
        config = settings.Config(path=self.root / "tui.json", port=self.port)
        config.logs = {
            "server": str(self.root / "logs/server.log"),
            "install": str(self.root / "logs/install.log"),
        }
        config.profiles = {
            "stub": {
                "--model": "local/stub",
                "--max-memory": "48G",
                "--allowed-origin": ["*", "tauri://localhost"],
            }
        }
        config.last = "stub"
        settings.save(config)
        self.lms = FakeLMS()
        self.context = cli.Context(self.runtime, config, lmstudio=self.lms.adapter())
        self.addCleanup(self.stop_quietly)

    def stop_quietly(self):
        runtime.stop(self.runtime, self.port, seconds=5)

    def run_command(self, command, *arguments):
        parser = cli._parser(command)
        if command == "start":
            args, rest = parser.parse_known_args(list(arguments))
        else:
            args, rest = parser.parse_args(list(arguments)), []
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            if command == "start":
                status = cli.start(args, rest, self.context)
            else:
                status = getattr(
                    cli,
                    {"status": "status", "stop": "stop", "models": "models"}[command],
                )(args, self.context)
        return status, out.getvalue(), err.getvalue()

    def status_json(self):
        status, out, _ = self.run_command("status", "--json")
        return status, json.loads(out)

    def test_status_of_a_port_nothing_serves(self):
        status, state = self.status_json()
        self.assertEqual(status, 0)
        self.assertEqual(state["phase"], "stopped")
        self.assertFalse(state["ready"])
        self.assertEqual(tuple(state), cli.STATUS_KEYS)

    def test_start_waits_for_ready_detached_then_stop_frees_the_port(self):
        status, out, err = self.run_command("start")
        self.assertEqual(status, 0, err)
        self.assertIn(f"Ready · http://127.0.0.1:{self.port}", out)
        self.assertRegex(out, r"warming [0-2]/2")
        argv = (self.root / "argv").read_text().split()
        self.assertEqual(argv[0], "serve")
        self.assertIn("--max-memory=48G", argv)
        self.assertEqual(
            argv.count("--allowed-origin=*")
            + argv.count("--allowed-origin=tauri://localhost"),
            2,
        )
        self.assertIn(f"--port={self.port}", argv)
        # Detached: a session of its own, so the terminal's Ctrl+C and
        # hangup never reach it.
        holder = runtime.holder(self.runtime, self.port)
        self.assertEqual(os.getsid(holder["PID"]), holder["PID"])
        status, state = self.status_json()
        self.assertTrue(state["ready"])
        self.assertEqual(state["phase"], "ready")
        self.assertEqual(state["model"], "local/stub")
        self.assertEqual(state["url"], f"http://127.0.0.1:{self.port}")
        self.assertEqual(state["context"], {"limit": 131072, "used": 1234})
        self.assertEqual(state["tokens_per_second"]["decode"], 51.7)
        log = Path(self.context.config.logs["server"]).read_text()
        self.assertIn("── Starting local/stub · profile stub,", log)
        self.assertIn("$ splash serve --model=local/stub", log)
        self.assertIn("stub: ready", log)
        status, out, _ = self.run_command("stop")
        self.assertEqual(status, 0)
        self.assertIn(f"Stopped local/stub (pid {holder['PID']})", out)
        self.assertIsNone(runtime.holder(self.runtime, self.port))
        self.assertEqual(self.status_json()[1]["phase"], "stopped")

    def test_a_second_start_is_refused_in_the_launchers_words(self):
        self.assertEqual(self.run_command("start")[0], 0)
        status, _, err = self.run_command("start", "--model", "local/other")
        self.assertEqual(status, 1)
        self.assertIn("Splash is already serving (PID", err)
        self.assertIn("model local/stub", err)

    def test_a_failed_start_prints_the_records_failure(self):
        self.runtime.environment["STUB_MODE"] = "fail"
        status, _, err = self.run_command("start")
        self.assertEqual(status, 1)
        self.assertIn("error: stub: the model does not fit in memory", err)
        state = self.status_json()[1]
        self.assertEqual(state["phase"], "failed")
        self.assertEqual(state["failure"]["kind"], "model")

    def test_a_start_that_ends_before_its_record_prints_its_lines(self):
        self.runtime.environment["STUB_MODE"] = "exit"
        status, _, err = self.run_command("start")
        self.assertEqual(status, 1)
        self.assertIn("stub: ended before its record", err)
        self.assertIn("status 3", err)

    def test_serve_options_in_place_of_a_profile(self):
        status, _, err = self.run_command(
            "start", "--model", "local/given", "--no-webui", "--port", str(self.port)
        )
        self.assertEqual(status, 0, err)
        argv = (self.root / "argv").read_text().split()
        self.assertIn("--no-webui", argv)
        self.assertEqual(self.status_json()[1]["model"], "local/given")

    def test_serves_refusal_comes_before_any_start(self):
        status, _, err = self.run_command(
            "start", "--model", "local/x", "--cache-dir", "/tmp"
        )
        self.assertEqual(status, 2)
        self.assertIn("--cache-dir needs --persistent-cache", err)
        self.assertFalse((self.root / "argv").exists())

    def test_stop_with_nothing_serving(self):
        status, out, _ = self.run_command("stop")
        self.assertEqual(status, 0)
        self.assertIn("Nothing serves", out)

    def test_a_stale_record_is_not_a_server(self):
        self.records.mkdir(parents=True)
        (self.records / f"serve-{self.port}.json").write_text(
            json.dumps({"pid": 1, "phase": "ready"})
        )
        (self.records / f"serve-{self.port}.lock").write_text(
            json.dumps({"pid": 1, "model": "x", "port": self.port})
        )
        state = self.status_json()[1]
        self.assertEqual(state["phase"], "stopped")
        self.assertIsNone(state["pid"])
        # Stop sends nothing to a pid no lock names.
        status, out, _ = self.run_command("stop")
        self.assertIn("Nothing serves", out)

    def test_models_json(self):
        with tempfile.TemporaryDirectory() as folder:
            target, draft = install_model(self.models, Path(folder))
            status, out, _ = self.run_command("models", "--json")
        self.assertEqual(status, 0)
        listed = json.loads(out)
        # The installation, then LM Studio's library (fixtures/lms-ls.json).
        self.assertEqual(len(listed), 10)
        self.assertEqual(tuple(listed[0]), cli.MODEL_KEYS)
        self.assertEqual(listed[0]["engine"], "splash")
        self.assertEqual({row["engine"] for row in listed[1:]}, {"lmstudio"})
        embed = next(
            row for row in listed if row["id"].endswith("nomic-embed-text-v1.5")
        )
        self.assertEqual(embed["kind"], "embedding")
        self.assertEqual(embed["bytes"], 84106624)
        self.assertEqual(listed[0]["id"], "local/qwen3.8-27b")
        self.assertEqual(listed[0]["family"], "Qwen3.8-27B")
        self.assertEqual(listed[0]["path"], str(target))
        self.assertEqual(listed[0]["bytes"], 4100)
        self.assertFalse(listed[0]["resident"])

    def test_seeded_profiles_select_the_installation_again(self):
        with tempfile.TemporaryDirectory() as folder:
            target, draft = install_model(self.models, Path(folder))
            seeded = inventory.profiles(inventory.installed(self.models))
        self.assertEqual(
            seeded,
            {
                "qwen3.8-27b": {
                    "--model": "local/qwen3.8-27b",
                    "--model-dir": str(target),
                    "--draft-model": str(draft),
                    "--language-only": True,
                }
            },
        )

    def test_status_names_both_engines(self):
        self.lms.ps = "lms-ps-large.json"
        status, state = self.status_json()
        self.assertEqual(
            [each["engine"] for each in state["engines"]], ["splash", "lmstudio"]
        )
        lms = state["engines"][1]
        self.assertEqual(lms["endpoint"], "127.0.0.1:1234")
        self.assertEqual(
            [each["id"] for each in lms["loaded"]], ["chat", "splash-fixture-embed"]
        )
        status, out, _ = self.run_command("status")
        self.assertIn(
            "lm studio ● chat, splash-fixture-embed on http://127.0.0.1:1234/v1", out
        )
        self.assertIn("splash    ○ nothing loaded", out)

    def test_a_start_beside_a_large_lm_studio_model(self):
        # In a script: refused, naming the command that frees it.
        self.lms.ps = "lms-ps-large.json"
        with mock.patch("sys.stdin", io.StringIO()):
            status, _, err = self.run_command("start")
        self.assertEqual(status, 1)
        self.assertIn("one large model fits in memory at a time", err)
        self.assertIn("lms unload chat first", err)
        self.assertIsNone(runtime.holder(self.runtime, self.port))
        self.assertEqual(self.lms.actions(), [])
        # On a terminal: asked, then freed and started.
        with mock.patch("sys.stdin", Terminal("y\n")):
            status, out, _ = self.run_command("start")
        self.assertEqual(status, 0, out)
        self.assertIn("Freed chat.", out)
        self.assertEqual(self.lms.actions(), [["unload", "chat"]])

    def test_an_lm_studio_profile_loads_with_lms(self):
        self.context.config.profiles["chat"] = {
            "engine": "lmstudio",
            "model": "qwen3.8-27b-abliterated",
            "identifier": "chat",
            "context": 32768,
        }
        status, out, _ = self.run_command("start", "chat")
        self.assertEqual(status, 0)
        self.assertIn("Ready · chat on http://127.0.0.1:1234/v1", out)
        self.assertEqual(
            self.lms.actions(),
            [
                [
                    "load",
                    "qwen3.8-27b-abliterated",
                    "--identifier",
                    "chat",
                    "-c",
                    "32768",
                    "-y",
                ]
            ],
        )

    def test_an_lm_studio_profile_is_refused_while_lms_is_unavailable(self):
        self.context.config.profiles["chat"] = {"engine": "lmstudio", "model": "m"}
        self.lms.up = False
        status, _, err = self.run_command("start", "chat")
        self.assertEqual(status, 1)
        self.assertIn("LM Studio is unavailable: server down: lms server start", err)
        self.context.lmstudio = missing()
        status, _, err = self.run_command("start", "chat")
        self.assertEqual(status, 1)
        self.assertIn("lms not found", err)
        self.assertEqual(self.lms.actions(), [])


class Terminal(io.StringIO):
    """Standard input that is a terminal, its answers typed already."""

    def isatty(self):
        return True


class SourceVersionTests(unittest.TestCase):
    """The version a source runtime names itself by, as the console's
    header and the status command show it: a staged release's
    release.json, else the tag the checkout was built from, else the
    plain words."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def git(self, *args):
        subprocess.run(
            ["git", "-C", str(self.root), *args],
            check=True,
            capture_output=True,
            env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1"},
        )

    def test_release_json_is_the_version(self):
        (self.root / "release.json").write_text(
            json.dumps({"version": "1.8.0-m1"}) + "\n"
        )
        self.assertEqual(runtime._source_version(self.root), "1.8.0-m1")

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_the_tag_it_was_built_from(self):
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        (self.root / "file").write_text("x\n")
        self.git("add", "file")
        self.git("commit", "-qm", "one")
        self.git("tag", "9.9.9-test")
        self.assertEqual(runtime._source_version(self.root), "9.9.9-test")
        (self.root / "file").write_text("y\n")
        self.git("add", "file")
        self.git("commit", "-qm", "two")
        described = runtime._source_version(self.root)
        self.assertTrue(described.startswith("9.9.9-test-1-g"), described)

    def test_no_release_and_no_repository_is_the_plain_words(self):
        self.assertEqual(runtime._source_version(self.root), "source checkout")

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_source_runtime_carries_it(self):
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        (self.root / "file").write_text("x\n")
        self.git("add", "file")
        self.git("commit", "-qm", "one")
        self.git("tag", "9.9.9-test")
        with mock.patch.object(runtime.paths, "ROOT", self.root), mock.patch.object(
            runtime.paths, "PACKAGED", False
        ):
            chosen = runtime.source()
        self.assertEqual(chosen.kind, "source")
        self.assertEqual(chosen.version, "9.9.9-test")


class LogCommandTests(unittest.TestCase):
    def test_last_lines_and_follow(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "x.log"
            path.write_bytes(b"a\nb\n\xffc\n")
            args = cli._parser("logs").parse_args(["-n", "2", str(path)])
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status = cli.show_logs(args, None)
        self.assertEqual(status, 0)
        self.assertEqual(out.getvalue(), "b\n�c\n")


if __name__ == "__main__":
    unittest.main()
