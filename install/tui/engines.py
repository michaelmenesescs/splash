"""The engines that hold models on this Mac, each read into one shape for
the console: Splash, one resident model a server on a port holds, and LM
Studio, a library of models `lms` loads and unloads by name. And the rule
that binds them: one large model in memory at a time.

An engine is probed into an EngineState (available, endpoint, the models it
holds now, the reason it is unavailable) and listed into Models. LM Studio
is read from `lms ... --json` alone, never from its words for a person,
which change between releases: `lms` missing or its server down are states
of the engine, said in a row, never an error raised."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .. import launcher
from . import render

SPLASH = "splash"
LMSTUDIO = "lmstudio"
TITLES = {SPLASH: "Splash", LMSTUDIO: "LM Studio"}
EMBEDDING = "embedding"
# Where LM Studio puts its command (verified with LM Studio 0.4.26); PATH's
# `lms` after it, and SPLASH_LMS before both, which the tests set.
LMS = Path.home() / ".lmstudio/bin/lms"
# The seconds `lms ls`, `ps` and `server status` may take: each answers in
# about 0.2 s here, a cold daemon in a few.
LMS_SECONDS = 10
# The seconds a load may take: a 27 GB model from an external SSD loads in
# about a minute; ten covers a slow disk.
LOAD_SECONDS = 600
# The answer time of LM Studio's HTTP API before a probe gives up.
HTTP_SECONDS = 2
# A model that counts against the rule of one large model at a time:
# embeddings never do, nor a model under 2 GB (the 1.8 GB MTP head LM Studio
# lists beside the Qwen4 35B among them).
LARGE_BYTES = 2 * 10**9
# The offload `lms load --gpu` takes: max, off or a ratio from 0 to 1.
GPU_WORDS = ("max", "off")


@dataclass(frozen=True)
class Model:
    """One model an engine can hold: an installation of Splash's or an
    entry of LM Studio's library."""

    id: str
    display: str
    engine: str
    kind: str
    family: str | None
    bytes: int | None
    format: str | None
    context: int | None
    path: str | None
    vision: bool = False
    params: str | None = None


@dataclass(frozen=True)
class Loaded:
    """A model an engine holds in memory now, by the id its API answers to
    (/v1/models): what every client's configuration names."""

    id: str
    model: str
    engine: str
    kind: str
    bytes: int | None
    context: int | None = None
    ttl_seconds: int | None = None
    status: str | None = None

    @property
    def large(self):
        return is_large(self.kind, self.bytes)


@dataclass
class EngineState:
    engine: str
    available: bool
    endpoint: str | None = None
    version: str | None = None
    loaded: list = field(default_factory=list)
    # Why it is unavailable, in a few words and the command that helps.
    failure: str | None = None

    @property
    def title(self):
        return TITLES[self.engine]

    @property
    def bytes(self):
        return sum(each.bytes or 0 for each in self.loaded)


def is_large(kind, count):
    """Whether a model counts against one large model at a time: not an
    embedding, and LARGE_BYTES or more, or of a size not known."""
    return kind != EMBEDDING and (count is None or count >= LARGE_BYTES)


def machine_memory():
    """This Mac's memory in bytes: 68,719,476,736 on a 64 GB Mac."""
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (OSError, ValueError):
        return None


def conflicts(states, engine, kind, count, *, keeping=()):
    """The large models that must leave memory for a model of `kind` and
    `count` bytes to come into `engine`: every large one loaded, in either
    engine, but those in `keeping` ((engine, id) pairs: the one a start
    replaces itself). None leave for an embedding or a small model."""
    if not is_large(kind, count):
        return []
    return [
        each
        for state in states
        for each in state.loaded
        if each.large and (each.engine, each.id) not in keeping
    ]


# -- LM Studio --------------------------------------------------------------


def _text(value):
    return value if isinstance(value, str) and value else None


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _rows(text):
    """The objects of the JSON array `text`: [] for anything else."""
    try:
        body = json.loads(text)
    except (TypeError, ValueError):
        return []
    return (
        [row for row in body if isinstance(row, dict)] if isinstance(body, list) else []
    )


def parse_library(text):
    """`lms ls --json`: the library, as Models. A row without a modelKey is
    no model `lms load` can take, and is left out."""
    found = []
    for row in _rows(text):
        key = _text(row.get("modelKey"))
        if key is None:
            continue
        found.append(
            Model(
                id=key,
                display=_text(row.get("displayName")) or key,
                engine=LMSTUDIO,
                kind=_text(row.get("type")) or "llm",
                family=_text(row.get("architecture")),
                bytes=_count(row.get("sizeBytes")),
                format=_text(row.get("format")),
                context=_count(row.get("maxContextLength")),
                path=_text(row.get("path")),
                vision=row.get("vision") is True,
                params=_text(row.get("paramsString")),
            )
        )
    return found


def parse_loaded(text):
    """`lms ps --json`: the models loaded, by the identifier each answers
    to; `[]` when none is."""
    found = []
    for row in _rows(text):
        identifier = _text(row.get("identifier")) or _text(row.get("modelKey"))
        if identifier is None:
            continue
        ttl = _count(row.get("ttlMs"))
        found.append(
            Loaded(
                id=identifier,
                model=_text(row.get("modelKey")) or identifier,
                engine=LMSTUDIO,
                kind=_text(row.get("type")) or "llm",
                bytes=_count(row.get("sizeBytes")),
                context=_count(row.get("contextLength")),
                ttl_seconds=ttl // 1000 if ttl is not None else None,
                status=_text(row.get("status")),
            )
        )
    return found


def parse_server(text):
    """`lms server status --json`: (running, port); (False, None) for what
    does not say it runs."""
    try:
        body = json.loads(text)
    except (TypeError, ValueError):
        return False, None
    if not isinstance(body, dict) or body.get("running") is not True:
        return False, None
    return True, _count(body.get("port"))


def check_gpu(text):
    """`text` if `lms load --gpu` takes it, else ValueError."""
    if text in GPU_WORDS:
        return text
    try:
        ratio = float(text)
    except (TypeError, ValueError):
        ratio = -1.0
    if not 0.0 <= ratio <= 1.0:
        raise ValueError("gpu is max, off or a ratio from 0 to 1")
    return text


def load_argv(model, *, identifier=None, context=None, ttl=None, gpu=None):
    """`lms load`'s arguments for `model`: -y always, since nothing answers
    its questions; the rest where given."""
    argv = ["load", model]
    if identifier:
        argv += ["--identifier", identifier]
    if context:
        argv += ["-c", str(context)]
    if ttl:
        argv += ["--ttl", str(ttl)]
    if gpu:
        argv += ["--gpu", check_gpu(str(gpu))]
    return [*argv, "-y"]


def profile_argv(values):
    """`lms load`'s arguments for an LM Studio profile (config.py): its
    identifier, else its model's key, so that the id it answers to is the
    profile's own."""
    return load_argv(
        values["model"],
        identifier=values.get("identifier") or values["model"],
        context=values.get("context"),
        ttl=values.get("ttl"),
        gpu=values.get("gpu"),
    )


def _run(argv, timeout):
    """(status, stdout, stderr) of `argv`; status None where it could not
    run or ran out of time."""
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return None, "", str(error)
    return done.returncode, done.stdout, done.stderr


def _fetch(url, timeout=HTTP_SECONDS):
    try:
        with launcher._DIRECT.open(url, timeout=timeout) as response:
            return json.loads(response.read())
    except (
        OSError,
        UnicodeDecodeError,
        ValueError,
        urllib.error.URLError,
        http.client.HTTPException,
    ):
        return None


def find_lms():
    """`lms`: SPLASH_LMS, else LMS, else the one on PATH; None where there
    is none."""
    if named := os.environ.get("SPLASH_LMS"):
        return Path(named).expanduser()
    if LMS.is_file():
        return LMS
    found = shutil.which("lms")
    return Path(found) if found else None


class LMStudio:
    """LM Studio through `lms`. `run(argv, timeout)` and `fetch(url)` stand
    in for the process and the HTTP API in the tests."""

    engine = LMSTUDIO

    def __init__(self, binary=None, *, run=None, fetch=None):
        self.binary = Path(binary) if binary is not None else find_lms()
        self.run = run or _run
        self.fetch = fetch or _fetch
        self.version = None

    @property
    def installed(self):
        return self.binary is not None and self.binary.is_file()

    def lms(self, *argv, timeout=LMS_SECONDS):
        return self.run([str(self.binary), *argv], timeout)

    def missing(self):
        where = render.home(self.binary or LMS)
        return f"lms not found at {where}: install LM Studio, or set SPLASH_LMS"

    def probe(self):
        """The engine now: unavailable where `lms` is missing or its server
        is down, with the reason; else its endpoint and the models loaded."""
        if not self.installed:
            return EngineState(LMSTUDIO, False, failure=self.missing())
        status, out, err = self.lms("server", "status", "--json")
        running, port = parse_server(out) if status == 0 else (False, None)
        if not running:
            return EngineState(
                LMSTUDIO,
                False,
                failure="server down: lms server start"
                if status is not None
                else f"lms did not answer: {err.strip() or 'no reason given'}",
            )
        endpoint = f"127.0.0.1:{port or 1234}"
        if self.fetch(f"http://{endpoint}/v1/models") is None:
            return EngineState(
                LMSTUDIO,
                False,
                endpoint,
                failure=f"the server says it runs, but nothing answers {endpoint}",
            )
        if self.version is None:
            _, out, _ = self.lms("version", "--json")
            try:
                self.version = str(json.loads(out)["version"])
            except (ValueError, KeyError, TypeError):
                self.version = ""
        status, out, err = self.lms("ps", "--json")
        if status != 0:
            return EngineState(
                LMSTUDIO,
                False,
                endpoint,
                failure=f"lms ps failed: {err.strip() or status}",
            )
        return EngineState(
            LMSTUDIO, True, endpoint, self.version or None, parse_loaded(out)
        )

    def library(self):
        """The models `lms ls` lists; [] where `lms` is missing."""
        if not self.installed:
            return []
        status, out, _ = self.lms("ls", "--json")
        return parse_library(out) if status == 0 else []

    def act(self, argv, timeout=LMS_SECONDS):
        """Run `lms ARGV`: (done, the last line it wrote, for the message)."""
        if not self.installed:
            return False, self.missing()
        status, out, err = self.lms(*argv, timeout=timeout)
        lines = [
            line.strip()
            for line in (out + "\n" + err).replace("\r", "\n").splitlines()
            if line.strip() and "\x1b" not in line
        ]
        return status == 0, lines[-1] if lines else f"lms ended with {status}"

    def load(self, argv):
        return self.act(argv, LOAD_SECONDS)

    def unload(self, identifier):
        return self.act(["unload", identifier])

    def unload_all(self):
        return self.act(["unload", "--all"])


# -- Splash ------------------------------------------------------------------


def splash_state(state, entries, port):
    """Splash on `port` as an EngineState, from runtime.state's `state` and
    the installations (inventory.installed): the model a server holds, by
    the id /v1/models gives, weighed by its weights' bytes, as LM Studio's
    sizeBytes weighs its own. Splash maps its weights whole, and /status's
    memory_actual counts its allocations alone (2.0 GB beside a 26.7 GB
    model here), so that is the weight only of a model not installed."""
    phase = state.get("phase")
    held = phase not in (None, "stopped", "failed") and state.get("model")
    loaded = []
    if held:
        installed = next(
            (entry for entry in entries if entry["id"] == state["model"]), None
        )
        loaded.append(
            Loaded(
                id=state["model"],
                model=state["model"],
                engine=SPLASH,
                kind="llm",
                bytes=(installed or {}).get("bytes")
                or (state.get("memory") or {}).get("used_bytes"),
                context=(state.get("context") or {}).get("limit"),
                status=phase,
            )
        )
    return EngineState(
        SPLASH,
        True,
        f"127.0.0.1:{port}",
        loaded=loaded,
        failure=(state.get("failure") or {}).get("message")
        if phase == "failed"
        else None,
    )
