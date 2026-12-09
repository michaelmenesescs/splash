"""A stand-in for `lms` that answers from the recorded fixtures
(fixtures/README.md) and keeps every command it is given, so that no test
runs LM Studio or loads a model."""

from pathlib import Path

from install.tui import engines

FIXTURES = Path(__file__).with_name("fixtures")


def fixture(name):
    return (FIXTURES / name).read_text()


class FakeLMS:
    """`lms` whose server is up (or down), with `ps` the fixture named;
    load and unload succeed and change nothing but `calls`."""

    def __init__(self, *, ps="lms-ps-empty.json", up=True, answers=True):
        self.ps, self.up, self.answers = ps, up, answers
        self.calls = []

    def run(self, argv, timeout):
        command = argv[1:]
        self.calls.append(command)
        if command[:2] == ["server", "status"]:
            return (
                0,
                fixture(
                    "lms-server-status.json"
                    if self.up
                    else "lms-server-status-down.json"
                ),
                "",
            )
        if command[:1] == ["ps"]:
            return 0, fixture(self.ps), ""
        if command[:1] == ["ls"]:
            return 0, fixture("lms-ls.json"), ""
        if command[:1] == ["version"]:
            return 0, '{"version":"f2451dc"}', ""
        if command[:1] == ["load"]:
            return (
                0,
                f'To use the model in the API/SDK, use the identifier "{command[1]}".',
                "",
            )
        if command[:1] == ["unload"]:
            return 0, "Model unloaded.", ""
        return 1, "", f"unknown command {command}"

    def fetch(self, url):
        return {"object": "list", "data": []} if self.answers else None

    def adapter(self):
        # The binary must be a file: this module stands in for it.
        return engines.LMStudio(__file__, run=self.run, fetch=self.fetch)

    def actions(self):
        return [call for call in self.calls if call[0] in ("load", "unload")]


def missing():
    """LM Studio where `lms` is not installed."""
    return engines.LMStudio(FIXTURES / "no-such-lms")
