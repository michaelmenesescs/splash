# Console

`splash tui` is a full-screen console for one Mac's Splash: the server on a
port, every serve option, named profiles, the logs and the installed models.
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
   Below them, every other port with a record, and the log's last lines. `s`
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
3. **Profiles**: named sets of serve options. Enter starts one; Splash serves
   one model on a port, so a server already there is stopped first, after a
   question. `e` edits it, `*` makes it the default, `n`, `c`, `R` and `D` add,
   copy, rename and delete. The pane below shows the command line it builds.
4. **Logs**: the server's log, the install log or any file (`f`), followed as
   it is written, with line numbers. `/` filters, `p` pauses, `g` and `G` go to
   the first and last line. A log truncated under the reader is read again
   from its start, and one replaced at its path (as the app trims the server
   log at 8 MiB) is read to its end before the new one: each is said in a line
   of its own. Bytes that are not UTF-8 show as U+FFFD.
5. **Models**: the installed models with their family, size and draft, the
   one a server holds marked serving; the DFlash2 drafts in the Hugging Face
   cache; the runtime, Python and paths; and the exact `splash serve` command
   line of the profile in Options (`y` copies it).

A terminal smaller than 60 by 16 is asked to grow; every screen is checked
at 80 by 24 and 120 by 40. `splash tui --dump [--size 80x24] [--screen NAME]`
prints each screen as text instead, for a check or a screenshot.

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
    "qwen3.8-27b": {"--model": "local/qwen3.8-27b", "--model-dir": "…", "--max-memory": "48G"}
  },
  "last": "qwen3.8-27b"
}
```

A profile holds serve options by flag, each as its command line spells it,
and only those that differ from the option's default. The first run makes a
profile for each installed model, with the options that select its
installation again (`--model-dir` and `--draft-model` for local files,
`--language-only` where it was installed text-only), named for its family;
`last`, the profile `splash start` starts unnamed, is the one a server holds
then, if any. A key, option or value the console does not know is refused
with the file's path and what is wrong, and a file that does not parse is
reported: neither is ever rewritten. Serve does not read the file.

## Commands

| Command | Does | Exit |
|---|---|---|
| `splash status [--port P] [--json]` | the server on the port | 0 ready, 1 not; `--json` 0 |
| `splash models [--json]` | the installed models | 0 |
| `splash logs [--install] [-n N] [-f] [PATH]` | the last N lines (10), then each line as written with `-f` | 0, 1 no such file |
| `splash start [PROFILE \| serve options…] [--port P]` | serve in the background, until ready | 0 ready, 1 failed or the port taken, 2 options refused |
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
`failure` and `runtime`. A port whose lock no process holds is stopped, or
failed with its record's failure where its last start failed; a stale record
never names a process. `models --json` prints `id`, `family`, `format`,
`path`, `bytes`, `draft` and `resident` of each installation.
