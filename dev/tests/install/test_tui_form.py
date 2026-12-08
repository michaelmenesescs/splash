import argparse
import tempfile
import unittest
from pathlib import Path

from install import launcher
from install.tui import form
from server import serve_options


class FormTests(unittest.TestCase):
    def test_every_shared_option_appears_once_in_its_group(self):
        flags = [field.flag for field in form.fields()]
        self.assertEqual(len(flags), len(set(flags)))
        by_flag = {field.flag: field for field in form.fields()}
        for option in serve_options.SERVE_OPTIONS:
            with self.subTest(option=option.flag):
                field = by_flag[option.flag]
                self.assertEqual(field.group, option.group)
                self.assertEqual(field.default, option.options.get("default"))
                self.assertEqual(field.environment, option.environment)
                self.assertEqual(field.needs, option.needs)
                self.assertEqual(field.help, option.options["help"])

    def test_groups_follow_the_help_and_the_launcher_options_lead(self):
        order = [key for key, _ in serve_options.GROUPS]
        groups = [field.group for field in form.fields()]
        self.assertEqual(groups, sorted(groups, key=order.index))
        self.assertEqual(form.fields()[0].flag, "--model")
        network = [field.flag for field in form.fields() if field.group == "network"]
        self.assertEqual(network[0], "--port")

    def test_the_form_holds_every_option_of_serves_parser(self):
        parser = form.serve_parser()
        options = {
            action.option_strings[0]
            for action in parser._actions
            if action.option_strings and action.dest != "help"
        }
        self.assertEqual({field.flag for field in form.fields()}, options)

    def test_each_option_gets_the_editor_of_its_kind(self):
        for option in serve_options.SERVE_OPTIONS:
            field = form.field(option.flag)
            action = option.options.get("action")
            if option.secret:
                expected = form.SECRET
            elif action in ("store_true", "store_false"):
                expected = form.SWITCH
            elif action == "append":
                expected = form.LIST
            elif "choices" in option.options:
                expected = form.CHOICE
            elif option.options.get("metavar") in form.PATH_METAVARS:
                expected = form.PATH
            else:
                expected = form.TEXT
            with self.subTest(option=option.flag):
                self.assertEqual(field.kind, expected)
        self.assertEqual(form.field("--cache-dir").kind, form.PATH)
        self.assertEqual(form.field("--model-dir").kind, form.PATH)
        self.assertEqual(form.field("--api-key").kind, form.SECRET)

    def test_a_value_is_checked_by_the_options_own_parser(self):
        field = form.field("--max-memory")
        self.assertEqual(field.parse("48G"), 48 * 1024**3)
        with self.assertRaises(form.FieldError) as refused:
            field.parse("lots")
        self.assertIn("32G", str(refused.exception))
        with self.assertRaises(form.FieldError):
            form.field("--kv-format").parse("fp8")

    def test_values_at_their_default_are_not_kept(self):
        values = {
            "--model": "local/test",
            "--max-request-size": "128M",
            "--kv-format": "int8",
            "--no-webui": False,
            "--allowed-origin": [],
            "--max-memory": "auto",
            "--max-context": "128K",
        }
        self.assertEqual(
            form.elided(values), {"--model": "local/test", "--max-context": "128K"}
        )

    def test_a_profile_round_trips_through_serves_parser(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "model.gguf"
            target.write_bytes(b"GGUF")
            draft = Path(folder) / "draft"
            draft.mkdir()
            values = {
                "--model": "local/test",
                "--model-dir": str(target),
                "--draft-model": str(draft),
                "--max-memory": "48G",
                "--max-context": "128K",
                "--allowed-origin": ["tauri://localhost", "http://example.test:3000"],
                "--no-webui": True,
                "--kv-format": "bf16",
                "--served-model-name": ["test"],
                "--api-key": "secret-key",
            }
            argv, environment = form.command_line(values)
            self.assertNotIn("secret-key", " ".join(argv))
            self.assertEqual(environment, {"SPLASH_API_KEY": "secret-key"})
            args = launcher.parse_args(["serve", *argv])
            self.assertEqual(args.model, "local/test")
            self.assertEqual(args.model_dir, str(target.resolve()))
            self.assertEqual(args.draft_model, str(draft.resolve()))
            self.assertEqual(args.max_memory, 48 * 1024**3)
            self.assertEqual(args.max_context, 128 * 1024)
            self.assertEqual(len(args.allowed_origin), 2)
            self.assertEqual(
                args.allowed_origin,
                [
                    form.field("--allowed-origin").parse_value(o)
                    for o in values["--allowed-origin"]
                ],
            )
            self.assertTrue(args.no_webui)
            self.assertEqual(args.kv_format, "bf16")
            self.assertEqual(args.served_model_name, ["test"])
            # Each option the profile does not set takes serve's default.
            defaults = launcher.parse_args(["serve", "--model", "local/test"])
            for field in form.fields():
                if field.flag not in values and field.flag != "--port":
                    self.assertEqual(
                        getattr(args, field.dest),
                        getattr(defaults, field.dest),
                        field.flag,
                    )

    def test_a_value_that_starts_with_a_dash_stays_one_value(self):
        argv, _ = form.command_line(
            {"--model": "local/test", "--thinking-end-text": "--done"}
        )
        args = launcher.parse_args(["serve", *argv])
        self.assertEqual(args.thinking_end_text, "--done")

    def test_serves_own_refusal_of_options_that_need_others(self):
        argv, _ = form.command_line({"--model": "local/test", "--cache-dir": "/tmp"})
        self.assertEqual(form.refusal(argv), "--cache-dir needs --persistent-cache")
        self.assertIsNone(form.refusal(["--model=local/test"]))
        self.assertIn("--model", form.refusal([]))

    def test_the_shown_command_masks_secrets(self):
        shown = form.shown(
            ["--model=local/test", "--model-dir=/a b"], {"SPLASH_API_KEY": "k"}
        )
        self.assertEqual(
            shown,
            "SPLASH_API_KEY=**** splash serve --model=local/test '--model-dir=/a b'",
        )

    def test_parsers_refusals_are_words_not_tracebacks(self):
        for field in form.fields():
            if field.kind in (form.TEXT, form.PATH) and field.parse_value is not None:
                with self.subTest(flag=field.flag):
                    try:
                        field.parse("\x00not a value\x00")
                    except form.FieldError as refused:
                        self.assertTrue(str(refused))
                    except (argparse.ArgumentTypeError, ValueError, TypeError) as error:
                        self.fail(f"{field.flag} raised {error!r}")


if __name__ == "__main__":
    unittest.main()
