# Fixtures

`lms` output, parsed by `install/tui/engines.py` in `test_tui_engines.py`.

Recorded from LM Studio 0.4.26 (`lms` commit f2451dc) on an M1 Max, 8 Dec 2026:

- `lms-ls.json`: `lms ls --json`, nine models: seven LLMs (vision and not)
  and two embeddings.
- `lms-ps-empty.json`: `lms ps --json` with nothing loaded: `[]`.
- `lms-ps-embedding.json`: `lms ps --json` with `text-embedding-nomic-embed-text-v1.5`
  loaded as `--identifier splash-fixture-embed --ttl 120`.
- `lms-server-status.json`: `lms server status --json`, the server up.

Written by hand, because recording them would have meant stopping LM Studio's
server or loading a 17 GB model beside a live Splash server:

- `lms-server-status-down.json`: `{"running":false}`, the shape of the
  recorded status with the server down.
- `lms-ps-large.json`: the recorded `ps` row's keys with the values of
  `qwen3.8-27b-abliterated` from `lms-ls.json`, loaded as `chat` with 32k
  context and a one-hour TTL, beside the recorded embedding.
