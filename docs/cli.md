# Commands of the osTicket connector

Every command of this repository with its options, exit codes and an example. The output is from runs on 1 January 2027 with the emulator
and made-up tickets, shortened where you see `...`. Commands marked **Docker** or **real Claude** were not run for this page. The commands
that belong to the core (`saf-mcp-server`, `saf-cli`, `support-agent`) are in the
[core: commands](https://github.com/JMartynov/support-agent-core/blob/main/docs/cli.md).

Run everything in the folder `adapter-osticket`, after the [installation](installation.md). `uv run` uses the Python environment of this
folder. Every command shows its options with `--help`.

| Command | What it is for |
| --- | --- |
| [`python -m saf_adapter_osticket.emulator`](#python--m-saf_adapter_osticketemulator) | Make an osTicket with made-up tickets on your computer |
| [`ticket-sim`](#ticket-sim-with-osticket) | Make tickets, work on them, check and remove them, in one go |
| [`start_demo.py`](#start_demopy) | Guided demo with Claude on a real osTicket in Docker |
| [`docker/stand.py`](#dockerstandpy) | Start, test and remove a real osTicket in Docker |
| [Development commands](#development-commands) | Acceptance runs, ticket set, form for reviewers |

## `python -m saf_adapter_osticket.emulator`

Fills a folder with made-up tickets and a ready `saf.yaml`. Source:
[`emulator/__main__.py`](../src/saf_adapter_osticket/emulator/__main__.py).

```bash
uv run python -m saf_adapter_osticket.emulator seed
```

```text
MCP server: saf-mcp-server --config C:/work/adapter-osticket/.saf-demo/saf.yaml
ticket id  case
        1  gen_01_clean_connection
        2  gen_02_dirty_tls_email
...
       10  gen_10_occ_race
```

| Word or option | Default | Meaning |
| --- | --- | --- |
| `seed` | | Make the tickets |
| `list` | | Show them again. It knows only `--dir` |
| `--dir` | `.saf-demo` | The folder. It must be new, empty or made by this command |
| `--fixtures` | the core's `generic_suite_v1.jsonl` | File with tickets, JSON lines |
| `--knowledge` | the core's `generic_knowledge_v1.jsonl` | File with articles, JSON lines |
| `--reset` | off | Delete the demo data, also your changes in its `saf.yaml`, then make it again. Close Claude first |

Exit code: 0 done, 2 refused or a wrong option. A second `seed` without `--reset` is refused:

```text
osTicket emulator: already seeded: use 'list', or 'seed --reset' to start again
```

## `ticket-sim` with osTicket

The core's program. All options, steps and exit codes:
[core: commands](https://github.com/JMartynov/support-agent-core/blob/main/docs/cli.md). With `--adapter osticket` it makes tickets, lets a
small test agent write a note on each, checks the result and removes everything.

```bash
uv run ticket-sim all --adapter osticket --backend emulator --run-id demo --fixtures ../support-agent-core/fixtures/generic_suite_v1.jsonl
```

```text
  "run": {
    "gen_01_clean_connection": "SUCCEEDED",
    ...
    "gen_10_occ_race": "STALE_CONTEXT_ABORT"
  },
  ...
  "verify": {
    "failed": {},
    "passed": 22
  }
```

`STALE_CONTEXT_ABORT` is right here: in this case somebody else changes the ticket in between, so nothing may be written.

`--backend live` is only for a test system: [the guard](emulator.md#ticket-sim). Settings without an option go in with `--set`:
[list](configuration.md#settings-of-ticket-sim).

## `start_demo.py`

**Docker and Claude Code.** A demo that leads you through a whole day of support on a real osTicket: [guided demo](live-demo.md).
It starts `python -m live_demo` with the same options.

```bash
python start_demo.py --list          # only shows the ticket sets; needs neither Docker nor Claude
```

```text
tour: Guided tour: 13 short scenes, 52 features, each one once
    solve                                    1. Solve a ticket with a log file
...
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--check` | | Only test whether everything is there. Changes nothing |
| `--cleanup` | | Remove what an interrupted demo has left |
| `--acceptance` | | Play all scenes with a real Claude and a second one as judge. Uses your subscription |
| `--checked` | | Has the present version passed with a real Claude? Starts nothing |
| `--list` | | Show the ticket sets and their scenes |
| `--load` | | Send all tickets of the set and read them, without Claude |
| `--tickets` | you are asked; a script gets `tour` | A set from `--list`, or your own file (`.json`, `.jsonl`, `.yaml`, `.csv`) with `subject` and `body` |
| `--limit` | all | Only so many tickets of the set |
| `--scene` | all | `--acceptance`: only this scene; can be given several times |
| `--model` | the testkit's default | `--acceptance`: the Claude model |

Only one of the first six can be used at a time. Exit code: 0 good, 1 something failed, is left over or (`--checked`) not checked, 2 not
started or ended by you. `--acceptance` ends with the codes of a [run with a report](#python--m-acceptance).

## `docker/stand.py`

**Docker.** Real osTicket for tests, on your computer only: [test stands](../docker/README.md).

```bash
uv run python docker/stand.py list
```

```text
1.18.5
1.17.9
1.18.1
1.16.6
```

| Command | What it does |
| --- | --- |
| `list` | The versions. Needs no Docker |
| `up VERSION` | Start one and show its addresses |
| `down VERSION` | Remove it, with its data and passwords |
| `smoke VERSION` | Start, test, remove |
| `bridge VERSION` | The same with the tests of the plugin and the connector |
| `endpoints VERSION` | Every request of the interface, on the emulator and on osTicket, as one table |
| `weekly` | `endpoints` and `bridge` of one version, another one each week |

`VERSION` is a version or `all`; `up` takes only one version, because each needs up to 2 GB of memory.

| Option | Meaning |
| --- | --- |
| `--tmpfs` | Keep the database in memory: faster, and lost at the end |
| `--replace` | `smoke`, `bridge`, `endpoints`, `weekly`: delete a stand of this version that is already there |
| `--runs` | `down`: also remove stands of acceptance runs and demos that were killed |

Exit code: 0 done, 1 failed or refused, 2 wrong command line. Without a version: `name a version, or: up all`.

`uv run python docker/results.py` shows the last table of `endpoints` again. Before the first run it says
`no results yet; run: python docker/stand.py endpoints all`.

## Development commands

You need these only to change this repository. Setup: [CONTRIBUTING.md](../CONTRIBUTING.md).

| Command | What it does |
| --- | --- |
| `uv run python -m saf_testkit.affected --run` | Runs only the tests that your change affects |
| `uv run python -m saf_testkit.check` | These tests, style, types and the limits between the repositories |
| `uv run ruff check .` and `uv run mypy` | Style and types alone |
| `uv run python -m ticket_set` | Checks the made-up [ticket set](ticket-set.md) and prints it as a table. Exit code 1 if something is wrong |

### `python -m acceptance`

Plays made-up cases from the first message to the closed ticket: [acceptance](acceptance.md). Without an option it needs no model.

```bash
uv run python -m acceptance it_file_sync_log
```

```text
it_file_sync_log: SKIP
  ok     t1  ticket arrives
  ok     t1  r1: reply is prepared
...
1 scenarios: 0 ok, 1 SKIP, 0 DIFFERS, 0 REVIEW, 0 FAIL. Possible messages not played: 0.
```

`SKIP` is normal here: no reader has judged the text, so it is not counted as passed.

| Word or option | Default | Meaning |
| --- | --- | --- |
| `scenario` | all | Names of cases from [ticket-set.md](ticket-set.md) |
| `--osticket` | `1.18.5` | The version, imitated or in Docker |
| `--docker` | off | Real osTicket in Docker instead of the emulator. Not with `--claude` |
| `--claude` | off | Claude Code and the MCP server, with a script as model. Costs nothing |
| `--rehearse` | off | Like `--real`, with the script as model |
| `--real` | off | **Real Claude** on your subscription; needs `--max-sessions` |

Only with `--rehearse` and `--real`:

| Option | Default | Meaning |
| --- | --- | --- |
| `--max-sessions` | none | Most sessions of the whole run |
| `--plays` | `1` | How often each case is played |
| `--usage-ceiling` | `0.80` | Pause above this share of your subscription's limit |
| `--model` | the testkit's default | The Claude model |
| `--out` | required | Folder for the report. Git must ignore it |
| `--resume` | none | Go on with a paused run in `--out` |
| `--held-out` | off | Only the cases that are kept aside for measuring |
| `--estimate` | off | Only count the sessions |

```bash
uv run python -m acceptance --real --estimate
```

```text
38 cases, about 162 sessions (81 for the work, 81 for the second reader).
```

Exit code without `--rehearse` and `--real`: 0, or 1 if a case ended as `FAIL` or `REVIEW` or has an unknown name. With them: 0 passed,
1 failed, 2 refused to start, 3 a person has to look, 5 not complete, 6 paused.

### `python -m acceptance.search_questions`

Asks 19 questions about finding tickets. Without `--real` a script plays the model.

```bash
uv run python -m acceptance.search_questions --out artifacts/search
```

```text
...
PASS   what_next
PASS: ...\artifacts\search\report.md
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--docker` | off | Must come first, with a version: a real osTicket in Docker |
| `--out` | required | New folder for the report |
| `--real` | off | Real Claude on your subscription; needs `--max-sessions` |
| `--max-sessions` | none | One session for each question |
| `--usage-ceiling` | `0.80` | As above |
| `--model` | the testkit's default | The Claude model |
| `--only` | all | Names of questions, for example `--only mine by_words` |

The exit codes are those of `--real` above.

### `python -m ticket_set.review_form`

Makes a form with which a colleague judges prepared replies: [review form](review-form.md). It needs reports of runs with real Claude.

```bash
uv run python -m ticket_set.review_form artifacts/run/report.json --out artifacts/form
```

| Word or option | Default | Meaning |
| --- | --- | --- |
| `reports` | required | One or more `report.json` |
| `--out` | required | Folder for the form and its key |
| `--tickets` | `10` | How many tickets |
| `--accepted` | `8` | How many accepted replies |
| `--always` | none | A case that must be in it; can be given several times |
| `--seed` | `1` | The same number gives the same choice |

Exit code: 0 done, 1 refused, for example `Refused: none.json is not a report`.
