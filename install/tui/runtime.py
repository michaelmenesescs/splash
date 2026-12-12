"""Which Splash the console runs, and the server it runs on a port: its state
read from the port's lock, its serve record and its HTTP API, and a start
in the background or a stop of it.

A runtime is a launcher and the directories its servers record themselves
in. `source` is this program's own tree; `installed` the release the
install script put in Application Support, run with its own Python exactly
as its command on PATH runs it. `auto` is the source while it has an engine
(paths.BINARY): an unbuilt checkout has none, so its console drives the
installed release, and serves without building the Metal runtime."""

from __future__ import annotations

import contextlib
import fcntl
import http.client
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from server import serve_options

from .. import launcher, paths
from . import form

# Where the install scripts put a release, first the one this fork's
# script does: each is a folder whose `current` link names the release.
INSTALLED = (
    paths.SUPPORT.with_name("Splash-M1") / "current",
    paths.SUPPORT / "app/current",
)
# The longest a stop waits for the port's lock: the server's longest
# shutdown (serve_options.MAX_SHUTDOWN_TIMEOUT, 15 s) twice over.
STOP_SECONDS = 2 * serve_options.MAX_SHUTDOWN_TIMEOUT
# How often a start or stop reads the record and the lock again.
POLL_SECONDS = 0.25
# The HTTP API's answer time before a read gives up: it answers /status
# within milliseconds while it serves.
HTTP_SECONDS = 2
# The server log's size above which a start drops its oldest lines first,
# as the desktop app trims it (ChildProcess.swift beginLog): 8 MiB.
LOG_KEPT_BYTES = 8 << 20


class RuntimeChoiceError(Exception):
    """A runtime that is not on this Mac."""


@dataclass(frozen=True)
class Runtime:
    kind: str
    root: Path
    # The launcher's command, before its arguments.
    command: tuple
    # Where its servers keep their locks and serve records.
    records: Path
    models: Path
    version: str
    python: str
    environment: dict = field(default_factory=dict)

    def lock(self, port):
        return self.records / f"serve-{port}.lock"

    def record(self, port):
        return self.records / f"serve-{port}.json"


def _release_version(root):
    try:
        return str(json.loads((root / "release.json").read_text())["version"])
    except (OSError, ValueError, KeyError, TypeError):
        return "unknown"


def _source_version(root):
    """The version a source checkout names itself by: its release.json when
    this tree is a staged release, else the tag it was built from, as git
    describes it, else the plain words. A checkout is not a release, and
    the console's header has room for the number, not for saying so."""
    try:
        return str(json.loads((root / "release.json").read_text())["version"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        described = subprocess.run(
            ["git", "-C", str(root), "describe", "--tags", "--always"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "source checkout"
    return described or "source checkout"


def source():
    """This program's own tree."""
    if paths.PACKAGED:
        return _installed(paths.ROOT)
    script = paths.ROOT / "splash"
    return Runtime(
        kind="source",
        root=paths.ROOT,
        command=(str(script),),
        records=paths.RUNTIME,
        models=paths.MODELS,
        version=_source_version(paths.ROOT),
        python=sys.executable,
    )


def _installed(root):
    root = Path(root)
    python = root / "python/bin/python3"
    # -s, and no bytecode beside the signed release, as its command on PATH
    # runs it (dev/tools/install.sh).
    return Runtime(
        kind="installed",
        root=root.resolve(),
        command=(str(python), "-s", "-u", str(root / "install/launcher.py")),
        records=paths.SUPPORT / "runtime",
        models=paths.DATA / "models",
        version=_release_version(root),
        python=str(python),
        environment={"PYTHONDONTWRITEBYTECODE": "1"},
    )


def installed():
    """The release installed in Application Support (INSTALLED)."""
    for root in INSTALLED:
        if (root / "release.json").is_file() and (
            root / "install/launcher.py"
        ).is_file():
            return _installed(root)
    raise RuntimeChoiceError(
        "no installed Splash in "
        + " or ".join(str(root.parent) for root in INSTALLED)
        + "; install a release, or use --runtime source in a built checkout"
    )


def choose(name=None):
    """The runtime `name` picks: auto, source or installed; None reads
    SPLASH_RUNTIME, then auto."""
    name = name or os.environ.get("SPLASH_RUNTIME") or "auto"
    if name == "auto":
        return source() if paths.PACKAGED or paths.BINARY.exists() else installed()
    if name == "source":
        if not (paths.PACKAGED or paths.BINARY.exists()):
            raise RuntimeChoiceError(
                f"this checkout has no engine ({paths.BINARY}); build it, or "
                "use --runtime installed"
            )
        return source()
    if name == "installed":
        return installed()
    raise RuntimeChoiceError(f"runtime must be auto, source or installed, not {name!r}")


# -- state ------------------------------------------------------------------


def holder(runtime, port):
    """The process that holds `port`'s lock, by the launcher's names (PID,
    model, port, host), or None while none does: the lock taken shared
    without waiting, which only a holder refuses, as the launcher and the
    app probe it."""
    try:
        lock = runtime.lock(port).open()
    except OSError:
        return None
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            owner = launcher._serve_lock_owner(lock)
            owner.pop("phase", None)
            return owner or {"PID": None}
    return None


def read_record(runtime, port):
    """The port's serve record, or None where there is none that parses."""
    try:
        record = json.loads(runtime.record(port).read_bytes())
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def fetch(port, path, key=None, timeout=HTTP_SECONDS):
    """The JSON the server on loopback answers `path` with, or None: no
    proxy sees the key, as the launcher's requests go (launcher._DIRECT)."""
    request = urllib.request.Request(launcher._base_url(port) + path)
    if key := key or os.environ.get("SPLASH_API_KEY"):
        request.add_header("Authorization", f"Bearer {key}")
    try:
        with launcher._DIRECT.open(request, timeout=timeout) as response:
            return json.loads(response.read())
    except (
        OSError,
        UnicodeDecodeError,
        ValueError,
        urllib.error.URLError,
        http.client.HTTPException,
    ):
        return None


def system_memory_free():
    """The share of memory the system calls free, in percent, as the last
    line of memory_pressure gives it; None where it does not say."""
    try:
        output = subprocess.run(
            ["/usr/bin/memory_pressure"],
            capture_output=True,
            text=True,
            timeout=HTTP_SECONDS,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    lines = output.strip().splitlines()
    found = re.search(r"(\d+)%", lines[-1]) if lines else None
    return int(found.group(1)) if found else None


def _url(host, port):
    if host and host.startswith("unix:"):
        return host
    if host in (None, *launcher._LOOPBACK_HOSTS):
        return launcher._base_url(port)
    return f"http://{host}:{port}"


def _number(value):
    return (
        value
        if isinstance(value, int | float) and not isinstance(value, bool)
        else None
    )


def _dig(value, *keys):
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def state(runtime, port, *, key=None, now=None):
    """The server on `port`, every key always present (None where it is not
    known): its phase, from the record of the lock's holder; where it
    answers, what /v1/models and /status say. The phase of a port no
    process holds is stopped, or failed where its record says its last
    start failed, with that failure."""
    owner = holder(runtime, port)
    record = read_record(runtime, port)
    pid = owner.get("PID") if owner else None
    failure = None
    if owner is None:
        if record and record.get("phase") == "failed":
            phase, failure = "failed", record.get("failure")
        else:
            phase = "stopped"
    elif record and record.get("pid") == pid and isinstance(record.get("phase"), str):
        phase = record["phase"]
        failure = record.get("failure")
    else:
        phase = "starting"
    listing = status = None
    if owner is not None and phase not in ("starting", "loading", "failed"):
        listing = fetch(port, "/v1/models", key)
        status = fetch(port, "/status", key)
    models = _dig(listing, "data")
    model = (
        models[0].get("id")
        if isinstance(models, list) and models and isinstance(models[0], dict)
        else (owner or {}).get("model")
    )
    active = _dig(status, "active_requests")
    used = None
    if isinstance(active, list):
        used = max(
            (
                (_number(each.get("prompt_processed")) or 0)
                + (_number(each.get("generated_tokens")) or 0)
                for each in active
                if isinstance(each, dict)
            ),
            default=0,
        )
    started = _number(_dig(status, "instance", "started_at"))
    now = time.time() if now is None else now
    host = (owner or {}).get("host")
    return {
        "port": port,
        "phase": phase,
        "pid": pid,
        "model": model,
        "host": host,
        "url": _url(host, port) if owner else None,
        "ready": bool(owner) and phase == "ready" and listing is not None,
        "context": {
            "limit": _number(_dig(status, "maximum_context_tokens")),
            "used": used,
        },
        "tokens_per_second": {
            "decode": _number(_dig(status, "metrics", "decode_tokens_per_second")),
            "prefill": _number(_dig(status, "metrics", "prefill_tokens_per_second")),
        },
        "requests": {
            "in_flight": len(active) if isinstance(active, list) else None,
            "completed": _number(_dig(status, "requests", "completed")),
        },
        "draft_acceptance": _number(_dig(status, "metrics", "draft_acceptance_rate")),
        "memory": {
            "used_bytes": _number(_dig(status, "memory_actual", "current_bytes")),
            "limit_bytes": _number(_dig(status, "memory_governor", "limit_bytes")),
            "pressure": _dig(status, "memory_pressure"),
        },
        "thermal_state": _dig(status, "thermal_state"),
        "uptime_seconds": round(now - started) if started else None,
        "warmup": record.get("warmup") if record and phase == "warming" else None,
        "failure": failure if isinstance(failure, dict) else None,
        "runtime": runtime.kind,
    }


def ports(runtime):
    """The ports the runtime's directory holds a record or lock of."""
    found = set()
    for path in runtime.records.glob("serve-*.*"):
        number = path.stem.removeprefix("serve-")
        if number.isdigit():
            found.add(int(number))
    return sorted(found)


# -- start and stop -----------------------------------------------------------


def begin_log(path, heading):
    """Append `heading` to the log at `path` after a blank line, its oldest
    lines dropped first above LOG_KEPT_BYTES, as the app begins a start's
    log; the offset the start's own lines begin at."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as log:
        size = log.seek(0, os.SEEK_END)
        trims = size > LOG_KEPT_BYTES
        tail = b""
        if size:
            # The kept bytes where it trims, else the last, which says
            # whether the last line ended.
            log.seek(size - LOG_KEPT_BYTES if trims else size - 1)
            tail = log.read()
        if trims and b"\n" in tail:
            tail = tail[tail.index(b"\n") + 1 :]
        added = b""
        if tail:
            added = (b"" if tail.endswith(b"\n") else b"\n") + b"\n"
        added += heading.encode() + b"\n"
        if not trims:
            log.write(added)
            return size + len(added)
    kept = tail + added
    sibling = path.with_name(f".{path.name}.{os.getpid()}")
    sibling.write_bytes(kept)
    os.replace(sibling, path)
    return len(kept)


def heading(model, profile, command):
    """A start's lines in the log: the app's heading, with the profile, and
    the command it runs."""
    when = datetime.now().strftime("%d %b %Y at %H:%M:%S")
    named = f" · profile {profile}" if profile else ""
    return f"── Starting {model}{named}, {when}\n$ {command}"


def launch(runtime, argv, environment, log_path, *, model, profile=None):
    """Start `splash serve ARGV` of `runtime` in a session of its own, its
    output appended to the log at `log_path`: (the process, the offset of
    its first line in the log). It keeps serving after the console exits."""
    command = [*runtime.command, "serve", *argv]
    offset = begin_log(log_path, heading(model, profile, form.shown(argv, environment)))
    with open(log_path, "ab") as log:
        child = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env={**os.environ, **runtime.environment, **environment},
        )
    return child, offset


def written(log_path, offset):
    """The lines a start wrote to its log from `offset`."""
    try:
        with open(log_path, "rb") as log:
            log.seek(offset)
            data = log.read()
    except OSError:
        return []
    return data.decode(errors="replace").splitlines()


def follow_start(runtime, port, child, *, progress=None, interval=POLL_SECONDS):
    """Wait until the start `child` is ready or ends: (True, None) once its
    record says ready; (False, failure) once it says failed, the failure a
    dict of the record's; (False, None) where the process ended without a
    record of its own, its log saying why. `progress(phase, warmup)` hears
    each phase as it begins and each warm-up step."""
    seen = None
    while True:
        exited = child.poll()
        record = read_record(runtime, port)
        if record and record.get("pid") == child.pid:
            phase = record.get("phase")
            if (phase, record.get("warmup")) != seen:
                seen = (phase, record.get("warmup"))
                if progress:
                    progress(phase, record.get("warmup"))
            if phase == "ready" and exited is None:
                return True, None
            if phase == "failed":
                return False, record.get("failure") or {}
        if exited is not None:
            return False, None
        time.sleep(interval)


def stop(runtime, port, *, seconds=STOP_SECONDS, interval=POLL_SECONDS):
    """Stop the server on `port`: SIGTERM to the lock's holder, then wait
    for the lock to be free. (stopped, what): stopped is False where the
    lock is still held after `seconds`; what is the holder, None where
    none held it."""
    owner = holder(runtime, port)
    if owner is None:
        return True, None
    pid = owner.get("PID")
    if not pid:
        return False, owner
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if holder(runtime, port) is None:
            return True, owner
        time.sleep(interval)
    return False, owner
