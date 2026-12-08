"""The console's commands: `splash status | models | logs | start | stop`,
each the same call the full-screen console makes, and `splash tui`, that
console. Each takes --runtime (auto, source or installed; SPLASH_RUNTIME)
where it reads or starts a server.

    splash status [--port P] [--json]
    splash models [--json]
    splash logs [--install] [-n N] [-f] [PATH]
    splash start [PROFILE | serve options…] [--port P]
    splash stop [--port P]
    splash tui [--port P] [--dump [--size COLSxROWS] [--screen NAME]]

`start` runs serve in the background, its output appended to the server
log under a heading that names the profile and the command, and waits until
its record says ready (0, the URL printed) or failed (1, the failure
printed); a start serve refuses, a server already on the port among them,
prints serve's own words. `stop` ends the server holding the port's lock and
waits until the lock is free."""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass

from .. import launcher
from . import config as settings
from . import form, inventory, logs, render, runtime

# The lines `splash logs` prints unless -n says otherwise, as tail does.
DEFAULT_LINES = 10
# Seconds between reads of a followed log.
FOLLOW_SECONDS = 0.25
# Each field of `splash status --json`, which scripts read: added to, never
# renamed (runtime.state's keys).
STATUS_KEYS = (
    "port",
    "phase",
    "pid",
    "model",
    "host",
    "url",
    "ready",
    "context",
    "tokens_per_second",
    "requests",
    "draft_acceptance",
    "memory",
    "thermal_state",
    "uptime_seconds",
    "warmup",
    "failure",
    "runtime",
)
MODEL_KEYS = ("id", "family", "format", "path", "bytes", "draft", "resident")


def error(message):
    """A refusal, on stderr in the launcher's form; printed in order with the
    command's other lines, which the launcher's console thread would not
    keep."""
    print(f"error: {message}", file=sys.stderr, flush=True)


@dataclass
class Context:
    """What every command reads: the runtime, the settings (None where the
    file is refused, config_error saying why), the path of the settings."""

    runtime: runtime.Runtime
    config: settings.Config
    config_error: str | None = None


def context(runtime_name=None, path=settings.PATH, *, seed=True):
    """The command's runtime and settings. Settings the first run seeds
    with a profile for each installed model (inventory.profiles) are
    written then; a file the console refuses is reported, never rewritten:
    the run goes on with the defaults and saves nothing."""
    run = runtime.choose(runtime_name)
    try:
        config = settings.load(path)
    except settings.ConfigError as refused:
        return Context(run, settings.Config(path=path), str(refused))
    if config is None:
        config = settings.Config(path=path)
        if seed:
            installed = inventory.installed(run.models)
            config.profiles = inventory.profiles(installed)
            # The last started is the one a server holds now, if any.
            resident = inventory.profiles(
                [entry for entry in installed if entry["resident"]]
            )
            config.last = next(iter(resident), None)
            settings.save(config)
    if runtime_name is None and config.runtime != "auto":
        run = runtime.choose(config.runtime)
    return Context(run, config)


def _parser(command):
    parser = argparse.ArgumentParser(
        prog=f"splash {command}",
        description=launcher.CONSOLE_COMMANDS[command],
        # serve's options pass through `start`: none is taken for a prefix
        # of the console's own.
        allow_abbrev=False,
        usage="splash start [PROFILE | serve options…] [--port P] [--runtime R]"
        if command == "start"
        else None,
    )
    if command != "logs":
        parser.add_argument(
            "--runtime",
            choices=settings.RUNTIMES,
            help="the Splash it runs: this checkout's (source), the installed "
            "release (installed), or the checkout's once it has an engine, else "
            "the installed one (auto; default: SPLASH_RUNTIME, else the settings')",
        )
    if command in ("status", "start", "stop", "tui"):
        parser.add_argument(
            "--port",
            type=launcher._parse_port,
            help="the server's port (default: the settings', 8000)",
        )
    if command in ("status", "models"):
        parser.add_argument(
            "--json", action="store_true", help="print JSON, whose keys stay"
        )
    if command == "logs":
        parser.add_argument(
            "--install",
            action="store_true",
            help="the install log in place of the server's",
        )
        parser.add_argument(
            "-n",
            "--lines",
            type=int,
            default=DEFAULT_LINES,
            metavar="N",
            help=f"the last N lines (default: {DEFAULT_LINES})",
        )
        parser.add_argument(
            "-f",
            "--follow",
            action="store_true",
            help="print each line as it is written, until Ctrl+C",
        )
        parser.add_argument("path", nargs="?", help="another log to read")
    if command == "tui":
        parser.add_argument(
            "--dump",
            action="store_true",
            help="print each screen as text and exit, for a check or a screenshot",
        )
        parser.add_argument(
            "--size",
            default="100x30",
            metavar="COLSxROWS",
            help="the size --dump draws at (default: 100x30)",
        )
        parser.add_argument(
            "--screen",
            choices=[name for name, _ in _tabs()],
            help="the one screen --dump draws",
        )
    return parser


def _tabs():
    from .app import TABS

    return TABS


def status(args, ctx):
    port = args.port or ctx.config.port
    state = runtime.state(ctx.runtime, port)
    if args.json:
        print(json.dumps({key: state[key] for key in STATUS_KEYS}, indent=2))
        return 0
    dot = {"ready": "●", "failed": "✕", "stopped": "○"}.get(state["phase"], "◐")
    print(
        f"{dot} {state['phase']} on :{port}"
        + (f" · {state['model']}" if state["model"] else "")
    )
    rows = []
    if state["url"]:
        rows.append(("address", state["url"]))
    if state["pid"]:
        rows.append(
            (
                "process",
                f"pid {state['pid']}, up {render.duration_text(state['uptime_seconds'])}",
            )
        )
    if state["context"]["limit"]:
        rows.append(
            (
                "context",
                f"{state['context']['used']:,} of {state['context']['limit']:,} tokens",
            )
        )
    if state["tokens_per_second"]["decode"] is not None:
        speed = state["tokens_per_second"]
        rows.append(
            (
                "speed",
                f"{speed['decode']:.1f} tok/s decode, {speed['prefill'] or 0:,.0f} prefill",
            )
        )
    if state["requests"]["in_flight"] is not None:
        rows.append(
            (
                "requests",
                f"{state['requests']['in_flight']} in flight, {state['requests']['completed'] or 0} done",
            )
        )
    if state["warmup"]:
        rows.append(
            (
                "warm-up",
                f"{state['warmup'].get('steps_done')}/{state['warmup'].get('steps')} steps",
            )
        )
    if state["failure"]:
        rows.append(
            (
                "failure",
                f"{state['failure'].get('kind')}: {state['failure'].get('message')}",
            )
        )
    rows.append(("runtime", f"{ctx.runtime.kind} {ctx.runtime.version}"))
    for label, value in rows:
        print(f"  {label:<9} {value}")
    return 0 if state["phase"] == "ready" else 1


def models(args, ctx):
    entries = inventory.installed(ctx.runtime.models)
    if args.json:
        print(
            json.dumps(
                [{key: entry[key] for key in MODEL_KEYS} for entry in entries], indent=2
            )
        )
        return 0
    if not entries:
        print(f"No models installed in {ctx.runtime.models}.")
        return 0
    width = max(len(entry["id"]) for entry in entries)
    family = max(len(entry["family"]) for entry in entries)
    for entry in entries:
        resident = "serving" if entry["resident"] else ""
        print(
            f"{entry['id']:<{width}}  {entry['family']:<{family}}  {render.size_text(entry['bytes']):>9}  {resident}".rstrip()
        )
    return 0


def show_logs(args, ctx):
    path = args.path or ctx.config.logs["install" if args.install else "server"]
    tail = logs.Tail(path)
    try:
        for line in tail.start(max(0, args.lines)):
            print(line.text if line.number is not None else f"› {line.text}")
        if not args.follow:
            return 0 if tail.file is not None else 1
        while True:
            for line in tail.poll():
                print(
                    line.text if line.number is not None else f"› {line.text}",
                    flush=True,
                )
            time.sleep(FOLLOW_SECONDS)
    except KeyboardInterrupt:
        return 0
    finally:
        tail.close()


def start(args, rest, ctx):
    """`splash start`: the module's rule."""
    # A profile's name first, or serve's options alone.
    profile = None
    if rest[:1] and not rest[0].startswith("-"):
        profile, rest = rest[0], rest[1:]
    if rest and profile:
        error("give a profile or serve options, not both")
        return 2
    if rest:
        name, values = None, None
        argv = rest
        environment = {}
    else:
        name = profile or ctx.config.last
        if name is None:
            error(
                "no profile: name one, give serve options, or make one with splash tui"
            )
            return 2
        values = ctx.config.profiles.get(name)
        if values is None:
            known = ", ".join(ctx.config.profiles) or "none"
            error(f"no profile {name} (profiles: {known})")
            return 2
        argv, environment = form.command_line(
            {flag: value for flag, value in values.items() if flag != "--port"}
        )
    probe = launcher._Parser(add_help=False)
    probe.add_argument("--port", type=launcher._parse_port)
    named, argv = probe.parse_known_args(argv)
    port = (
        args.port
        or named.port
        or (
            int(values["--port"])
            if values and values.get("--port")
            else ctx.config.port
        )
    )
    argv = [*argv, f"--port={port}"]
    if refused := form.refusal(argv):
        error(refused)
        return 2
    owner = runtime.holder(ctx.runtime, port)
    if owner is not None:
        # The launcher's own words, as serve refuses it.
        error(
            f"Splash is already serving{launcher._words(owner)}; stop it with "
            f"splash stop --port {port} first, or start on another --port"
        )
        return 1
    model = next(
        (item.partition("=")[2] for item in argv if item.startswith("--model=")), None
    )
    if model is None and "--model" in argv:
        model = argv[argv.index("--model") + 1]
    log_path = ctx.config.logs["server"]
    child, offset = runtime.launch(
        ctx.runtime, argv, environment, log_path, model=model, profile=name
    )
    print(
        f"Starting {name or model} on :{port} (pid {child.pid}); log: {render.home(log_path)}",
        flush=True,
    )

    def progress(phase, warmup):
        steps = f" {warmup['steps_done']}/{warmup['steps']}" if warmup else ""
        print(f"  {phase}{steps}", flush=True)

    try:
        ready, failure = runtime.follow_start(
            ctx.runtime, port, child, progress=progress
        )
    except KeyboardInterrupt:
        print(
            f"\nStill starting in the background: splash logs -f follows it, splash stop --port {port} stops it."
        )
        return 130
    if ready:
        if name and ctx.config.last != name and not ctx.config_error:
            ctx.config.last = name
            settings.save(ctx.config)
        print(f"Ready · {launcher._base_url(port)}")
        return 0
    if failure is not None:
        error(failure.get("message") or failure.get("kind") or "the start failed")
    else:
        lines = runtime.written(log_path, offset)
        for line in lines[-20:]:
            print(line, file=sys.stderr)
        error(f"serve ended with status {child.returncode} before it was ready")
    return 1


def stop(args, ctx):
    port = args.port or ctx.config.port
    stopped, owner = runtime.stop(ctx.runtime, port)
    if owner is None:
        print(f"Nothing serves on :{port}.")
        return 0
    if stopped:
        print(
            f"Stopped {owner.get('model', 'the server')} (pid {owner.get('PID')}) on :{port}."
        )
        return 0
    error(
        f"the server on :{port} (pid {owner.get('PID')}) still holds its lock after {runtime.STOP_SECONDS:.0f} s"
    )
    return 1


def tui(args, ctx):
    from . import app

    console = app.Console(
        ctx.runtime, ctx.config, port=args.port, config_error=ctx.config_error
    )
    if not args.dump:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            error("splash tui needs a terminal; --dump prints its screens instead")
            return 2
        app.run(console)
        return 0
    try:
        width, height = (int(part) for part in args.size.lower().split("x"))
    except ValueError:
        error(f"--size takes COLSxROWS, such as 80x24, not {args.size!r}")
        return 2
    console.refresh(inventory_too=True)
    console.close()
    for name, title in app.TABS:
        if args.screen and name != args.screen:
            continue
        console.tab = name
        frame = console.render(width, height)
        label = f"─ {title} · {width}x{height} "
        print("┌" + label + "─" * max(0, width - len(label)) + "┐")
        for line in frame.text():
            print("│" + line.ljust(width) + "│")
        print("└" + "─" * width + "┘")
    return 0


def main(argv):
    command, rest = argv[0], argv[1:]
    parser = _parser(command)
    if command == "start":
        args, rest = parser.parse_known_args(rest)
    else:
        args, rest = parser.parse_args(rest), []
    try:
        ctx = context(getattr(args, "runtime", None))
    except runtime.RuntimeChoiceError as refused:
        error(str(refused))
        return 2
    except (settings.ConfigError, OSError) as refused:
        error(str(refused))
        return 1
    if ctx.config_error and command != "tui":
        error(ctx.config_error)
        if command == "start":
            return 1
    if command == "status":
        return status(args, ctx)
    if command == "models":
        return models(args, ctx)
    if command == "logs":
        return show_logs(args, ctx)
    if command == "start":
        return start(args, rest, ctx)
    if command == "stop":
        return stop(args, ctx)
    return tui(args, ctx)
