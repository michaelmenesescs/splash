"""A stand-in for `splash serve` that the console's tests start: it takes the
port's lock as serve does, writes its serve record through serve_record
(starting, loading, two warm-up steps, then ready or failed), and answers
/status and /v1/models on loopback until SIGTERM. No model, no engine.

    python tui_stub_engine.py serve --model ID --port P [serve options…]

STUB_RECORDS names the directory of the lock and record; STUB_MODE picks
the outcome: ready (the default), fail (a failed record, exit 1) or exit
(exit 3 before any record of its own). STUB_ARGV, where set, names a file
the stub writes its arguments to, one per line."""

import argparse
import fcntl
import json
import os
import signal
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from install import launcher  # noqa: E402
from server import serve_record  # noqa: E402

# Seconds between the record's phases, so a reader sees each.
STEP_SECONDS = 0.05


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("command")
    parser.add_argument("--model")
    parser.add_argument("--port", type=int, default=8000)
    args, _ = parser.parse_known_args()
    if path := os.environ.get("STUB_ARGV"):
        Path(path).write_text("\n".join(sys.argv[1:]) + "\n")
    records = Path(os.environ["STUB_RECORDS"])
    records.mkdir(parents=True, exist_ok=True)
    mode = os.environ.get("STUB_MODE", "ready")
    lock = (records / f"serve-{args.port}.lock").open("a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        owner = launcher._serve_lock_owner(lock)
        print(f"error: Splash is already serving{launcher._words(owner)}", flush=True)
        return 1
    lock.seek(0)
    lock.truncate()
    json.dump(
        {
            "pid": os.getpid(),
            "model": args.model,
            "port": args.port,
            "host": "127.0.0.1",
        },
        lock,
    )
    lock.flush()
    record = records / f"serve-{args.port}.json"
    print(f"stub: serving {args.model} on :{args.port}", flush=True)
    if mode == "exit":
        print("stub: ended before its record", flush=True)
        return 3
    serve_record.starting(record)
    time.sleep(STEP_SECONDS)
    serve_record.entered(record, "loading")
    time.sleep(STEP_SECONDS)
    if mode == "fail":
        message = "stub: the model does not fit in memory"
        serve_record.failed(record, serve_record.failure(serve_record.MODEL, message))
        print(f"error: {message}", flush=True)
        return 1
    for step in range(3):
        serve_record.warming(record, step, 2)
        time.sleep(STEP_SECONDS)
    started = time.time()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/v1/models":
                body = {
                    "object": "list",
                    "data": [{"id": args.model, "object": "model"}],
                }
            elif self.path == "/status":
                body = {
                    "ready": True,
                    "maximum_context_tokens": 131072,
                    "memory_pressure": "normal",
                    "thermal_state": "nominal",
                    "active_requests": [
                        {"prompt_processed": 1200, "generated_tokens": 34}
                    ],
                    "requests": {"completed": 7},
                    "metrics": {
                        "decode_tokens_per_second": 51.7,
                        "prefill_tokens_per_second": 604.3,
                        "draft_acceptance_rate": 0.34,
                    },
                    "memory_actual": {"current_bytes": 19596886016},
                    "memory_governor": {"limit_bytes": 51539607552},
                    "instance": {
                        "pid": os.getpid(),
                        "model": args.model,
                        "started_at": started,
                    },
                }
            else:
                self.send_error(404)
                return
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    serve_record.ready(record)
    print("stub: ready", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
