# Console

`splash tui` is a full-screen console for one Mac's Splash: the server on a
port, every serve option, named profiles, the logs, and every model on the
Mac, Splash's and LM Studio's, with the rule that one large model is in
memory at a time.
`splash status`, `models`, `logs`, `start` and `stop` do the same from a
shell, for scripts. Both are one program (`install/tui/`), so a start from the
console and one from a script build the same command line and write the same
log.

```sh
./splash tui                 # from a checkout, built or not
splash-m1 tui                # from an installed release
splash start qwen3.8-27b     # a profile, in the background
splash status --json
splash logs -f
splash stop
```

It uses the standard library alone, as the launcher does, so it runs before
`.venv` exists, on Python 3.12 to 3.14.

## Which Splash it runs

`--runtime` (or `SPLASH_RUNTIME`, or `runtime` in the settings) picks it:

- `source`: this checkout, `./splash serve`, its servers recorded in
  `build/runtime`. It needs the engine `make` builds (`build/splash`).
- `installed`: the release the install script put in
  `~/Library/Application Support/Splash-M1/current` (or upstream's
  `Splash/app/current`), run with its own Python and `-s`, as its command on
  PATH runs it. Its servers are recorded in
  `~/Library/Application Support/Splash/runtime`.
- `auto`, the default: the checkout while it has an engine, otherwise the
  installed release. An unbuilt checkout therefore drives the installed
  release without building the Metal runtime.

The options form is read from the checkout's `splash serve`; the installed
launcher checks the command line again when it starts, and a refusal of its
own is printed in its words.

## Screens

Tabs run along the top; `1` to `5` or Tab switch them, `?` lists the keys of
the screen, `q` quits. The line above the keys says what the last action did.

1. **Status**: the server's phase from its serve record, with the warm-up's
   steps while it warms; once the port answers, its model, address, process
   and uptime, context in use of its limit, requests in flight, decode and
   prefill speed, draft acceptance, memory of its budget, the server's memory
   pressure and the share of memory the system calls free (`memory_pressure`).
   Below them, every other port with a record; the models each engine holds,
   by the id each answers to on its endpoint (what a client's configuration
   names), and the memory line of the Models screen; and the log's last
   lines. `s`
   starts the default profile, `p` another, `r` restarts, `x` stops (each
   asks first), `o` copies the chat page's URL.
2. **Options**: every option of `splash serve`, in its help groups, the
   launcher's own options first, each with the editor of its kind: a switch
   (space), a choice (space or ←→ cycle it, enter lists it), a value checked
   by the option's own parser when it is set, a list of items separated by
   commas, a file or folder browser for `--model-dir`, `--mmproj`,
   `--cache-dir`, `--chat-template-file` and `--loop-adapter`, and a masked
   field for `--api-key`. A value the parser refuses stays as typed, the
   parser's words under it. The pane below shows the option's help, its
   default, the environment variable that sets it and what a model's family
   needs for it to act. Edits change a draft; `w` saves it, after serve's
   own checks of options that need others (`--cache-dir needs
   --persistent-cache`), and `u` drops it.
3. **Profiles**: named sets of serve options, or of an `lms load`. Enter
   starts one in its engine; Splash serves one model on a port, so a server
   already there is stopped first, after a question, and the memory rule
   below may add to that question. `e` edits it (an LM Studio profile key
   by key), `*` makes it the default, `n`, `c`, `R` and `D` add, copy,
   rename and delete. The pane below shows the command line it builds.
4. **Logs**: the server's log, the install log or any file (`f`), followed as
   it is written, with line numbers. `/` filters, `p` pauses, `g` and `G` go to
   the first and last line. A log truncated under the reader is read again
   from its start, and one replaced at its path (as the app trims the server
   log at 8 MiB) is read to its end before the new one: each is said in a line
   of its own. Bytes that are not UTF-8 show as U+FFFD.
5. **Models**: every model on this Mac, in two groups that share one set of
   columns: name (the profile's, else the identifier a model was loaded
   under, `·` where neither), model, size, format (`embed` for an
   embedding), architecture, context and state. Here at 120 columns, over
   the recorded `lms` output of the tests, with Splash stopped:

   ```
   MEMORY     16.3 GB of 64 GB  ████░░░░░░░░░░░░  Splash 0.0 GB · LM Studio 16.3 GB   ✓ one large model

     NAME      MODEL                                           SIZE  FORMAT ARCH          CONTEXT  STATE
   SPLASH     127.0.0.1:8000   ○ stopped
   ▸ 35b       local/qwen4-35b-a3b                                —  —      —                   —  ○ profile
   LM STUDIO  127.0.0.1:1234   ● up · 2 loaded · 9 in the library
     chat      qwen3.8-27b-abliterated                      16.2 GB  gguf   qwen35            32k  ● loaded · ttl 1h 00m
     splash-f… text-embedding-nomic-embed-text-v1.5          0.1 GB  embed  nomic-bert         2k  ● loaded · ttl 2m 00s
     ·         qwen4-35b-a3b-val-apex-miniplus-v3           25.5 GB  gguf   qwen4exp           1M  ○ library
     ·         qwen4-35b-a3b-val-ap…plus-v3-abliterated@?   25.5 GB  gguf   qwen4exp           1M  ○ library
     ·         huihui-qwen3.6-35b-a3b-abliterated-mtp       20.2 GB  gguf   qwen35moe        256k  ○ library
     … 4 more in the library (space shows them)
   ```

   **Splash** lists its profiles, then the installations no profile names;
   **LM Studio** the models it holds, its profiles, then its library, the
   language models largest first and the embeddings last, folded past three
   until space shows them. The state says where a model is at a glance:
   `resident` (Splash's server holds it; its phase while it starts),
   `loaded` (LM Studio holds it, with its TTL), `profile`, `installed` or
   `library`, the first two marked ● in the accent colour. Below the rows,
   the focused model's file, draft or parameters, the id it answers to and
   the command that loads it.

   `enter` makes the model resident in its engine: a Splash profile starts
   (an installation gets a profile first), an LM Studio one runs
   `lms load KEY --identifier ID -c N --ttl S --gpu G -y`, and a library
   model loads under its own key. `u` unloads it (Splash's server stops,
   after a question), `x` stops its engine, `f` frees LM Studio (`lms unload
   --all`, after a question), `e` edits its profile, made if none, `y`
   copies its command, `s` reads both engines again.

   LM Studio is read from `lms ls`, `lms ps` and `lms server status`, each
   with `--json`, and its `/v1/models` on the port the status gives; `lms`
   is `SPLASH_LMS`, else `~/.lmstudio/bin/lms`, else the one on PATH. With
   `lms` missing, its server down or not answering, the group says so in
   its line, with what to run, and a load is refused with that reason.

A terminal smaller than 60 by 16 is asked to grow; every screen is checked
at 80 by 24 and 120 by 40. `splash tui --dump [--size 80x24] [--screen NAME]`
prints each screen as text instead, for a check or a screenshot.

## One large model at a time

This Mac has 64 GB, and two large models do not fit in it beside each
other. The console counts instead of hoping: each engine's models weigh
their weights' bytes (LM Studio's `sizeBytes`; for Splash its
installation's, since it maps its weights whole and `/status` counts only
what it allocates besides), the Models screen sums them into one line
against the Mac's memory, and a start or load that would put a second
large model in memory asks one question first, naming what leaves and its
size:

```
One large model fits in 64 GB at a time: unload chat (16.2 GB) from LM
Studio, then start 35b?                       y yes, free it and start   n cancel
```

`y` unloads it (`lms unload chat`) or stops Splash's server, then starts or
loads; `n` changes nothing. Embeddings and models under 2 GB are exempt:
one beside a large model never asks. `splash start` keeps the same rule:
on a terminal it asks `[y/N]`; in a script it refuses with the command that
frees the other model (`lms unload chat first`), exit 1.

Every size on the Models screen is in the unit the memory line counts, GB
of 2^30 bytes as About This Mac gives memory, so that the rows add up to
it: Finder shows the same files about 7% larger (a 26.7 GB file is
24.9 GB here).

## Profiles and settings

The settings are `tui.json` in Splash's data directory
(`~/Library/Application Support/Splash`, or `SPLASH_DATA_DIR`), mode 0600,
since a profile may hold an API key:

```json
{
  "version": 1,
  "runtime": "auto",
  "port": 8000,
  "logs": {"server": "~/Library/Logs/Splash/server.log", "install": "…/install.log"},
  "profiles": {
    "qwen3.8-27b": {"--model": "local/qwen3.8-27b", "--model-dir": "…", "--max-memory": "48G"},
    "chat": {"engine": "lmstudio", "model": "qwen3.8-27b-abliterated",
             "identifier": "chat", "context": 32768, "ttl": 3600, "gpu": "max"}
  },
  "last": "qwen3.8-27b"
}
```

A Splash profile holds serve options by flag, each as its command line
spells it, and only those that differ from the option's default; it may
say `"engine": "splash"`, which is the default. An LM Studio profile says
`"engine": "lmstudio"` and holds what `lms load` takes: `model`, the key
`lms ls` lists (required), `identifier`, the id it answers to (its key
where none), `context` and `ttl`, positive integers, and `gpu`, `max`,
`off` or a ratio from 0 to 1. The first run makes a
profile for each installed model, with the options that select its
installation again (`--model-dir` and `--draft-model` for local files,
`--language-only` where it was installed text-only), named for its family;
`last`, the profile `splash start` starts unnamed, is the one a server holds
then, if any. A key, option or value the console does not know is refused
with the file's path and what is wrong, and a file that does not parse is
reported: neither is ever rewritten. Serve does not read the file.

## pi's models.json

pi names a model by an id its `~/.pi/agent/models.json` holds, and sends that
id alone; an id no engine answers to is a 404 whatever the profile says. The
file is therefore generated from the engines, not kept by hand:

```
splash pi-config            the file the engines imply, as JSON
splash pi-config --json     the two provider blocks alone
splash pi-config --write    into pi's models.json (kept as models.json.bak, 0600)
splash pi-config --check    exit 1 and a line per difference
```

`p` on the Models screen runs the same write and reports it. Splash's entries
come from what is installed, each under the id the profile that starts it
answers with (`--served-model-name` where one sets it, else its `--model`),
plus the ids a running server reports and the ids of profiles whose model is
not installed yet — `splash start` installs it, so pi can already name it. The
window is the profile's `--max-context`, else the model's own. LM Studio's
entries come from `lms ls --json`, by modelKey, named as LM Studio displays
them, with the window a profile's `-c` sets, else pi's 128,000: pi compacts at
a distance from the window it is told, so capacity (1M on a 25 GB model) is
never written. Embeddings appear in neither: pi has no entry for one and would
offer it as a chat model.

Everything the generator does not own survives a write: other providers, a
hand-set `reasoning`, `thinkingLevelMap`, `compat`. `--check` also names a
`settings.json` default that the new set lacks, which is the state where a
bare `pi` fails at its first request.

## Commands

| Command | Does | Exit |
|---|---|---|
| `splash status [--port P] [--json]` | the server on the port, and a line per engine | 0 ready, 1 not; `--json` 0 |
| `splash models [--json]` | both engines' models | 0 |
| `splash logs [--install] [-n N] [-f] [PATH]` | the last N lines (10), then each line as written with `-f` | 0, 1 no such file |
| `splash start [PROFILE \| serve options…] [--port P]` | serve in the background, until ready; an LM Studio profile, `lms load` | 0 ready, 1 failed, the port taken or the memory rule refused, 2 options refused |
| `splash pi-config [--json \| --write \| --check] [--file PATH]` | pi's models.json from the engines: print it, write it, or report what differs | 0 in step, 1 behind |
| `splash stop [--port P]` | SIGTERM to the port's server, until its lock is free (30 s) | 0, 1 still held |

`start` appends serve's output to the server log under a line naming the
model, the profile and the time, and the command line, the API key masked;
the key itself reaches serve in `SPLASH_API_KEY`, never on a command line. It
waits for the serve record of the process it started: ready prints the URL,
failed prints the record's failure, and a process that ends without one
prints the lines it wrote. A server already on the port is refused before
anything starts. Ctrl+C leaves the start running.

`status --json` prints these keys, always, `null` where unknown: `port`,
`phase` (`starting`, `loading`, `warming`, `ready`, `recovering`, `failed`
or `stopped`), `pid`, `model`, `host`, `url`, `ready`, `context` (`limit`,
`used`), `tokens_per_second` (`decode`, `prefill`), `requests`
(`in_flight`, `completed`), `draft_acceptance`, `memory` (`used_bytes`,
`limit_bytes`, `pressure`), `thermal_state`, `uptime_seconds`, `warmup`,
`failure`, `runtime` and `engines`: each engine's `engine` (`splash`,
`lmstudio`), `available`, `endpoint`, `failure`, `bytes` and `loaded` (its
`id`, `model`, `kind`, `bytes`, `context`). A port whose lock no process holds is stopped, or
failed with its record's failure where its last start failed; a stale record
never names a process. `models --json` prints `id`, `family`, `format`,
`path`, `bytes`, `draft`, `resident`, `engine` and `kind` (`llm`,
`embedding`) of each of Splash's installations, then of each model of LM
Studio's library, `resident` where LM Studio holds it.
