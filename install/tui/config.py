"""The console's settings: paths.DATA/tui.json, which only the console reads
(serve never does). Mode 0600, since a profile may hold an API key. Its
keys: version, runtime (auto, source or installed), port, logs (server and
install), profiles and last, the profile `splash start` starts without one
named. A profile is Splash's, {flag: value} of serve's options, or LM
Studio's, {"engine": "lmstudio", "model": KEY, "identifier", "context",
"ttl", "gpu"}: what `lms load` takes.

A file the console cannot read whole is refused, never rewritten: a key it
does not know, a profile option serve does not take, or JSON that does not
parse each name the file and what is wrong with it, so a hand edit is
neither lost nor half applied."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from server import serve_options

from .. import paths
from . import engines, form

VERSION = 1
PATH = paths.DATA / "tui.json"
RUNTIMES = ("auto", "source", "installed")
KEYS = ("version", "runtime", "port", "logs", "profiles", "last")
# The logs the desktop app writes and shows (AppState.Folders.user):
# `splash start` appends to the server's too, so either shows both.
LOGS = Path.home() / "Library/Logs/Splash"
DEFAULT_LOGS = {
    "server": str(LOGS / "server.log"),
    "install": str(LOGS / "install.log"),
}
# A profile's name, as `splash start NAME` takes it: never an option.
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,31}")
# The engine a profile applies to: Splash's serve options by flag, or the
# five keys of an `lms load` (engines.profile_argv), model alone required.
ENGINES = (engines.SPLASH, engines.LMSTUDIO)
LMSTUDIO_KEYS = ("engine", "model", "identifier", "context", "ttl", "gpu")


class ConfigError(Exception):
    """A settings file the console refuses, with its path and why."""


@dataclass
class Config:
    path: Path = PATH
    runtime: str = "auto"
    port: int = serve_options.DEFAULT_PORT
    logs: dict = field(default_factory=lambda: dict(DEFAULT_LOGS))
    profiles: dict = field(default_factory=dict)
    last: str | None = None

    def body(self):
        return {
            "version": VERSION,
            "runtime": self.runtime,
            "port": self.port,
            "logs": dict(self.logs),
            "profiles": {
                name: stored(values) for name, values in self.profiles.items()
            },
            "last": self.last,
        }


def engine_of(values):
    """The engine a profile applies to: splash unless it names another."""
    return values.get("engine", engines.SPLASH)


def stored(values):
    """A profile as the file keeps it: an LM Studio one whole, a Splash
    one without the options at their default."""
    if engine_of(values) == engines.LMSTUDIO:
        return {key: values[key] for key in LMSTUDIO_KEYS if key in values}
    kept = form.elided(values)
    return {"engine": engines.SPLASH, **kept} if "engine" in values else kept


def check_lmstudio(name, values):
    """An LM Studio profile's values: model text, identifier text, context
    and ttl positive integers, gpu as `lms load --gpu` takes it."""
    if unknown := sorted(set(values) - set(LMSTUDIO_KEYS)):
        raise ConfigError(
            f"profile {name!r}: an lmstudio profile takes no {', '.join(unknown)} "
            f"(it takes {', '.join(LMSTUDIO_KEYS[1:])})"
        )
    for key in ("model", "identifier"):
        if key in values and not (isinstance(values[key], str) and values[key]):
            raise ConfigError(f"profile {name!r}: {key} is the text of a name")
    if "model" not in values:
        raise ConfigError(f"profile {name!r}: an lmstudio profile needs a model")
    for key in ("context", "ttl"):
        if key in values and not (type(values[key]) is int and values[key] > 0):
            raise ConfigError(f"profile {name!r}: {key} is a positive integer")
    if "gpu" in values:
        try:
            engines.check_gpu(values["gpu"])
        except ValueError as error:
            raise ConfigError(f"profile {name!r}: {error}") from None
    return values


def check_name(name):
    """`name`, if a profile may be called it; ConfigError otherwise."""
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ConfigError(
            f"profile name {name!r}: use up to 32 letters, digits, '.', '_' or "
            "'-', not starting with '-' or '.'"
        )
    return name


def check_profile(name, values):
    """A profile's values, flag -> value, each of the kind its option's
    editor stores: True for a switch, a list of text for a list, text for
    the rest. ConfigError names the first that is not."""
    if not isinstance(values, dict):
        raise ConfigError(f"profile {name!r} is not an object of options")
    engine = engine_of(values)
    if engine not in ENGINES:
        raise ConfigError(
            f"profile {name!r}: engine must be {' or '.join(ENGINES)}, not {engine!r}"
        )
    if engine == engines.LMSTUDIO:
        return check_lmstudio(name, values)
    for flag, value in values.items():
        if flag == "engine":
            continue
        try:
            each = form.field(flag)
        except KeyError:
            raise ConfigError(
                f"profile {name!r}: serve takes no option {flag!r}"
            ) from None
        if each.kind == form.SWITCH:
            fits = isinstance(value, bool)
        elif each.kind == form.LIST:
            fits = isinstance(value, list) and all(isinstance(v, str) for v in value)
        else:
            fits = isinstance(value, str)
        if not fits:
            raise ConfigError(
                f"profile {name!r}: {flag} takes "
                + {"switch": "true or false", "list": "a list of text"}.get(
                    each.kind, "text"
                )
            )
    return values


def load(path=PATH):
    """The settings at `path`; None where there are none yet. ConfigError
    for a file that does not read whole (the module's rule)."""
    path = Path(path)
    try:
        text = path.read_text()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"cannot read {path}: {error}") from None
    try:
        body = json.loads(text)
    except ValueError as error:
        raise ConfigError(f"{path} is not JSON ({error}); fix or remove it") from None
    if not isinstance(body, dict):
        raise ConfigError(f"{path} is not a JSON object; fix or remove it")
    if unknown := sorted(set(body) - set(KEYS)):
        raise ConfigError(f"{path}: unknown key {', '.join(map(repr, unknown))}")
    if body.get("version", VERSION) != VERSION:
        raise ConfigError(f"{path}: version {body['version']!r}, not {VERSION}")
    config = Config(path=path)
    runtime = body.get("runtime", config.runtime)
    if runtime not in RUNTIMES:
        raise ConfigError(f"{path}: runtime must be one of {', '.join(RUNTIMES)}")
    config.runtime = runtime
    port = body.get("port", config.port)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ConfigError(f"{path}: port must be an integer from 1 to 65535")
    config.port = port
    logs = body.get("logs", {})
    if not isinstance(logs, dict) or set(logs) - set(DEFAULT_LOGS):
        raise ConfigError(f"{path}: logs takes the keys server and install alone")
    if not all(isinstance(value, str) and value for value in logs.values()):
        raise ConfigError(f"{path}: each log is a path")
    config.logs |= logs
    profiles = body.get("profiles", {})
    if not isinstance(profiles, dict):
        raise ConfigError(f"{path}: profiles is not an object")
    try:
        config.profiles = {
            check_name(name): check_profile(name, values)
            for name, values in profiles.items()
        }
    except ConfigError as error:
        raise ConfigError(f"{path}: {error}") from None
    last = body.get("last")
    if last is not None and last not in config.profiles:
        raise ConfigError(f"{path}: last names no profile ({last!r})")
    config.last = last
    return config


def save(config):
    """Write `config` whole: a sibling of mode 0600, synced, then renamed
    over the file, so that a reader never sees half of it and the key a
    profile may hold is never readable by others, not even meanwhile."""
    config.path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(config.body(), indent=2) + "\n"
    descriptor, sibling = tempfile.mkstemp(
        prefix=f".{config.path.name}.", dir=config.path.parent
    )
    try:
        with os.fdopen(descriptor, "w") as file:
            os.fchmod(file.fileno(), 0o600)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(sibling, config.path)
    except BaseException:
        Path(sibling).unlink(missing_ok=True)
        raise
