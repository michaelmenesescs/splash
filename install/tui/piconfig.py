"""pi's models.json, derived from the engines on this Mac and never edited:
where the models actually run is the source of truth. A hand-kept file
drifts: a profile exists and pi cannot name it, or pi names an id no engine
has, and its first request is a 404.

Two providers are generated, each whole:

- splash, from what is installed (inventory.installed), not from the
  profiles alone: a profile is how a model is started, the installation is
  what the engine can serve. Each installation gives the id it answers to as
  each profile that starts it starts it (its --served-model-name, else its
  --model), with that profile's --max-context, else the model's native
  window; one no profile starts gives its own id. A server running on the
  provider's port adds any id its /v1/models reports that these lack, so a
  resident model always resolves.
- lmstudio, from `lms ls --json` alone: one entry per modelKey, as `lms`
  prints it, `@VARIANT` and `@?` included, since that is what LM Studio's
  server answers to.

pi has no key for an embedding model: every entry of `models` is a chat
model to it, offered in its picker. Embeddings are therefore left out. Nor
does it read `vision`; it reads `input`, ["text", "image"] for a model that
takes images, and refuses the whole file for any other modality (as
clients._write_pi_provider notes), so that is what a vision row gets.

Everything else in the file is kept: other providers, top-level keys, each
generated provider's other keys (baseUrl, api, apiKey: defaulted where
missing), and, for an id the file already has, `reasoning` as it was and
every key the generator does not write (the thinkingLevelMap and compat
`splash pi` writes among them), so one run never drops a hand-tuned flag."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from server import serve_options

from .. import clients
from . import engines, inventory, runtime
from . import config as settings

SPLASH = engines.SPLASH
LMSTUDIO = engines.LMSTUDIO
PROVIDERS = (SPLASH, LMSTUDIO)
# What a provider block gets where the file has none of its own: the port
# each engine serves on by default, the API both speak, and a dummy key,
# which pi needs to offer a provider's models and neither server checks.
DEFAULTS = {
    SPLASH: {
        "baseUrl": f"http://127.0.0.1:{serve_options.DEFAULT_PORT}/v1",
        "api": "openai-completions",
        "apiKey": "local",
    },
    LMSTUDIO: {
        "baseUrl": "http://127.0.0.1:1234/v1",
        "api": "openai-completions",
        "apiKey": "lmstudio",
    },
}
SUFFIX = {SPLASH: " (Splash)", LMSTUDIO: " (LM Studio)"}
# The most output one response asks for: pi's own default, 16,384, or half
# the window where that is less, so a small window keeps room for the
# conversation (an 8k model gets 4,096).
MAX_TOKENS = 16384
# The window pi assumes for a model that states none (its contextWindow
# default), for an installation whose configuration states none either.
PI_CONTEXT = 128000
# The keys of a model entry the generator writes; every other key of an
# entry the file has for the same id is kept as it is.
OWNED_KEYS = ("id", "name", "reasoning", "input", "contextWindow", "maxTokens")
BACKUP_SUFFIX = ".bak"
SETTINGS_NAME = "settings.json"


class PiConfigError(Exception):
    """A models.json the generator will not rewrite, with its path and why."""


def max_tokens(window):
    return min(MAX_TOKENS, window // 2)


def entry(model_id, name, window, *, reasoning, vision):
    return {
        "id": model_id,
        "name": name,
        "reasoning": reasoning,
        "input": ["text", "image"] if vision else ["text"],
        "contextWindow": window,
        "maxTokens": max_tokens(window),
    }


def models_path():
    """The models.json pi reads: PI_CODING_AGENT_DIR's, else ~/.pi/agent's,
    as `splash pi` finds it (clients._pi_models_path)."""
    return clients._pi_models_path(os.environ)


# -- what the engines say ----------------------------------------------------


def served_names(values):
    """The ids a Splash profile's server answers to besides its --model: its
    --served-model-name, a list as the form stores it (text in a hand-written
    file)."""
    names = values.get("--served-model-name") or []
    return [names] if isinstance(names, str) else list(names)


def profile_context(values):
    """A Splash profile's --max-context in tokens, as serve parses it (128K,
    1M, a count); None for auto, none, or one serve refuses."""
    text = values.get("--max-context")
    if not text:
        return None
    try:
        return serve_options.parse_max_context(str(text))
    except (argparse.ArgumentTypeError, ValueError):
        return None


def starts(values, installation):
    """Whether the Splash profile `values` starts `installation`: it sets
    every option that selects it, as the console finds a row's profile
    (app.Console.profile_for)."""
    options = installation["options"]
    return options is not None and all(
        values.get(flag) == value for flag, value in options.items()
    )


def splash_models(installed, profiles, live=None):
    """The splash provider's entries: for each installation, each id it
    answers to as a profile that starts it starts it, the first such profile
    in the settings' order giving an id its window; its own id where no
    profile starts it; then the ids `live` (a /v1/models body of a running
    server) reports that these lack. Named for the family, or for the id
    where two entries share a family."""
    found = {}
    for installation in installed:
        native = installation.get("context") or PI_CONTEXT
        family = installation["family"]
        started = [
            values
            for values in profiles.values()
            if settings.engine_of(values) == SPLASH and starts(values, installation)
        ]
        for values in started or [{}]:
            ids = served_names(values) or [values.get("--model") or installation["id"]]
            for model_id in ids:
                found.setdefault(
                    model_id,
                    (
                        family,
                        profile_context(values) or native,
                        installation.get("reasoning", True),
                        installation.get("vision", False),
                    ),
                )
    # A profile names an id pi can ask for even before its model is
    # installed: `splash start` installs it, and the first request would
    # otherwise be a 404. Its window is the profile's, or pi's default.
    for values in profiles.values():
        if settings.engine_of(values) != SPLASH:
            continue
        ids = served_names(values) or [values.get("--model")]
        for model_id in ids:
            if not model_id or model_id in found:
                continue
            found[model_id] = (
                None,
                profile_context(values) or PI_CONTEXT,
                True,
                False,
            )
    for row in (live or {}).get("data") or []:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        if row["id"] in found or row.get("owned_by") not in (None, "splash"):
            continue
        window = row.get("context_length")
        thinks = (row.get("reasoning") or {}).get("thinks")
        found[row["id"]] = (
            None,
            window if type(window) is int and window > 0 else PI_CONTEXT,
            thinks is not False,
            "image" in (row.get("input_modalities") or []),
        )
    families = [family for family, *_ in found.values() if family]
    return [
        entry(
            model_id,
            (family if family and families.count(family) == 1 else model_id)
            + SUFFIX[SPLASH],
            window,
            reasoning=reasoning,
            vision=vision,
        )
        for model_id, (family, window, reasoning, vision) in found.items()
    ]


def lmstudio_models(library, profiles=None):
    """The lmstudio provider's entries: a language model of `lms ls` each,
    by its modelKey, named as LM Studio displays it. The window is the one
    the model is loaded with -- a profile's -c, else pi's default -- not
    the model's capacity: LM Studio loads with its own default, and pi
    compacts at a distance from whatever it is told, so a 1M capacity on a
    64 GB Mac would let a conversation grow past what the load holds.
    Embeddings are left out: pi has no entry for one, and one would be
    offered in its picker as a chat model."""
    windows = {
        values.get("model"): values.get("context")
        for values in (profiles or {}).values()
        if settings.engine_of(values) == LMSTUDIO
    }
    found = []
    for model in library:
        if model.kind == engines.EMBEDDING or any(e["id"] == model.id for e in found):
            continue
        window = windows.get(model.id) or PI_CONTEXT
        if model.context and window > model.context:
            window = model.context
        found.append(
            entry(
                model.id,
                (model.display or model.id) + SUFFIX[LMSTUDIO],
                window,
                reasoning=True,
                vision=model.vision,
            )
        )
    return found


def port_of(url, default):
    try:
        return urllib.parse.urlsplit(url).port or default
    except ValueError:
        return default


@dataclass
class Sources:
    """What the generator reads, gathered once: Splash's installations and
    profiles, the live /v1/models of a Splash server, LM Studio's library."""

    installed: list
    profiles: dict
    live: dict | None = None
    library: list = field(default_factory=list)


def gather(run, config, library, existing, *, fetch=None):
    """Sources for a runtime, the console's settings, the models LM Studio
    lists and the file's current body: Splash's installations and the
    profiles, LM Studio's library, and the /v1/models of a Splash server on
    the port the file's splash baseUrl names (the server pi talks to), when
    one runs there."""
    fetch = fetch or engines._fetch
    url = (
        ((existing.get("providers") or {}).get(SPLASH) or {}).get("baseUrl")
        or DEFAULTS[SPLASH]["baseUrl"]
    )
    port = port_of(url, serve_options.DEFAULT_PORT)
    live = None
    if runtime.holder(run, port) is not None:
        live = fetch(f"http://127.0.0.1:{port}/v1/models")
    return Sources(
        installed=inventory.installed(run.models),
        profiles=dict(getattr(config, "profiles", None) or {}),
        live=live if isinstance(live, dict) else None,
        library=list(library),
    )


# -- the file ----------------------------------------------------------------


def read(path):
    """The body of models.json at `path`: {} where there is none. A file
    that is not a plain JSON object is refused, never rewritten: pi accepts
    comments and trailing commas a rewrite would drop."""
    path = Path(path)
    try:
        text = path.read_text()
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as error:
        raise PiConfigError(f"cannot read {path}: {error}") from None
    try:
        body = json.loads(text)
    except ValueError as error:
        raise PiConfigError(
            f"{path} is not plain JSON ({error}); a rewrite would drop its "
            "comments: make it plain JSON first"
        ) from None
    if not isinstance(body, dict):
        raise PiConfigError(f"{path} is not a JSON object")
    providers = body.get("providers", {})
    if not isinstance(providers, dict) or not all(
        isinstance(block, dict) for block in providers.values()
    ):
        raise PiConfigError(f"{path}: providers is not an object of objects")
    return body


def merged(existing, generated):
    """`existing` (the file's body) with each provider of `generated`
    (provider -> entries) in place of its models, by the module's rule."""
    body = dict(existing)
    providers = dict(body.get("providers") or {})
    for provider, models in generated.items():
        block = dict(providers.get(provider) or {})
        for key, value in DEFAULTS[provider].items():
            block.setdefault(key, value)
        before = {
            each["id"]: each
            for each in block.get("models") or []
            if isinstance(each, dict) and isinstance(each.get("id"), str)
        }
        entries = []
        for model in models:
            old = before.get(model["id"], {})
            if isinstance(old.get("reasoning"), bool):
                model = {**model, "reasoning": old["reasoning"]}
            kept = {key: value for key, value in old.items() if key not in OWNED_KEYS}
            entries.append({**model, **kept})
        block["models"] = entries
        providers[provider] = block
    body["providers"] = providers
    return body


def generate(sources):
    """provider -> entries, from `sources`."""
    return {
        SPLASH: splash_models(sources.installed, sources.profiles, sources.live),
        LMSTUDIO: lmstudio_models(sources.library, sources.profiles),
    }


def differences(before, after):
    """A line per id added, removed or changed between two bodies, in the
    generated providers: `+ splash local/a`, `- lmstudio x`, `~ splash b:
    contextWindow 131072 → 262144`. Order alone is no difference."""
    lines = []
    for provider in PROVIDERS:
        old, new = (
            {
                each.get("id"): each
                for each in ((body.get("providers") or {}).get(provider) or {}).get(
                    "models"
                )
                or []
                if isinstance(each, dict)
            }
            for body in (before, after)
        )
        for model_id in new:
            if model_id not in old:
                lines.append(f"+ {provider} {model_id}")
        for model_id in old:
            if model_id not in new:
                lines.append(f"- {provider} {model_id}")
        for model_id in new:
            if model_id in old and old[model_id] != new[model_id]:
                keys = sorted(
                    set(old[model_id]) | set(new[model_id]),
                    key=lambda key: (key not in OWNED_KEYS, key),
                )
                changes = [
                    f"{key} {_shown(old[model_id].get(key))} → {_shown(new[model_id].get(key))}"
                    for key in keys
                    if old[model_id].get(key) != new[model_id].get(key)
                ]
                lines.append(f"~ {provider} {model_id}: {'; '.join(changes)}")
        for key in ("baseUrl", "api", "apiKey"):
            was = ((before.get("providers") or {}).get(provider) or {}).get(key)
            now = ((after.get("providers") or {}).get(provider) or {}).get(key)
            if was != now:
                lines.append(f"~ {provider} {key}: {_shown(was)} → {_shown(now)}")
    return lines


def _shown(value):
    return "(none)" if value is None else json.dumps(value)


def write(path, body):
    """Write `body` to `path` whole: the file it replaces kept as
    models.json.bak (one generation), then a sibling of mode 0600, synced,
    renamed over it, so pi never reads half a file and the keys a provider
    may hold are never readable by others. A symlinked models.json is
    written through, as dotfile managers link it."""
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = json.dumps(body, indent=2, ensure_ascii=False) + "\n"
    if path.exists():
        backup = path.with_name(path.name + BACKUP_SUFFIX)
        _atomic(backup, path.read_bytes())
    _atomic(path, data.encode())


def _atomic(path, data):
    descriptor, sibling = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as file:
            os.fchmod(file.fileno(), 0o600)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(sibling, path)
    except BaseException:
        Path(sibling).unlink(missing_ok=True)
        raise


def default_warning(path, body):
    """A line where pi's settings.json, beside `path`, names a default
    provider and model the new body lacks (a bare `pi` then fails at its
    first request); None where it names one it has, or none. Never
    rewritten: which model is the default is the user's choice."""
    try:
        settings_body = json.loads((Path(path).parent / SETTINGS_NAME).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(settings_body, dict):
        return None
    provider = settings_body.get("defaultProvider")
    model = settings_body.get("defaultModel")
    if provider not in PROVIDERS or not isinstance(model, str):
        return None
    ids = {
        each.get("id")
        for each in ((body.get("providers") or {}).get(provider) or {}).get("models")
        or []
        if isinstance(each, dict)
    }
    if model in ids:
        return None
    return (
        f"settings.json's default, {provider}/{model}, is not in the new set: "
        f"a bare pi fails at its first request (pi --provider {provider} "
        "--model ID, or /model, picks another)"
    )


@dataclass
class Result:
    """One run: the body generated, the lines that differ from the file,
    the ids per provider, and the settings' warning, if any."""

    path: Path
    body: dict
    changes: list
    counts: dict
    warning: str | None

    def summary(self):
        """`pi: 13 models · 2 added, 1 removed`, as the console's status
        line gives a write."""
        total = sum(self.counts.values())
        parts = [
            f"{sum(line.startswith(mark) for line in self.changes)} {word}"
            for mark, word in (("+", "added"), ("-", "removed"), ("~", "changed"))
            if any(line.startswith(mark) for line in self.changes)
        ]
        return f"pi: {total} models · " + (", ".join(parts) or "unchanged")


def run(sources, path, *, write_file=False):
    """Generate from `sources` against the file at `path`; write it where
    asked and anything differs. A Result."""
    existing = read(path)
    body = merged(existing, generate(sources))
    changes = differences(existing, body)
    if write_file and (changes or not Path(path).exists()):
        write(path, body)
    counts = {
        provider: len(body["providers"][provider]["models"]) for provider in PROVIDERS
    }
    return Result(Path(path), body, changes, counts, default_warning(path, body))
