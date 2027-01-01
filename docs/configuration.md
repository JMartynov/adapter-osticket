# Settings of the osTicket connector

Every setting, environment variable and file of this repository, taken from
[`config.py`](../src/saf_adapter_osticket/config.py). Two other pages belong to it:

- the settings of the MCP server and the rules:
  [core: configuration](https://github.com/JMartynov/support-agent-core/blob/main/docs/configuration.md);
- the settings of the plugin in osTicket:
  [plugin: configuration](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/configuration.md).

On this page: [where the settings are](#where-the-settings-are), [connection](#connection), [reading](#reading),
[limits and waiting](#limits-and-waiting), [replies and changes](#replies-and-changes), [`emulator`](#emulator),
[keys and their rights](#keys-and-their-rights), [environment variables](#environment-variables),
[`ticket-sim`](#settings-of-ticket-sim), [files](#files-that-the-programs-make).

## Where the settings are

The connector is switched on in `saf.yaml`. Its own settings are under `adapter.settings`:

```yaml
adapter:
  plugin: osticket
  settings:
    mode: live
    bridge_url: https://helpdesk.example.test/api/ai-bridge/v1
    reading_key_env: OSTICKET_READING_KEY     # the name of the variable, never the key
```

A complete file to copy: [examples/claude-mcp/saf.yaml](../examples/claude-mcp/saf.yaml).

- **An unknown name is refused.** The program stops with `invalid osticket adapter settings` and names the place, never the value.
- **A change works after a restart.** The settings are read once, when the program starts. In Claude Code, `/mcp` reconnects the server.
- **A relative path** starts at the folder in which the program runs, not at the folder of `saf.yaml`. Absolute paths are safer.
- **No osTicket version is configured.** The connector asks the plugin.

Values marked [proposed] work, but the owner has not confirmed them.

## Connection

| Setting | Type | Default | Meaning |
| --- | --- | --- | --- |
| `mode` | `emulator` or `live` | `emulator` | `emulator` talks to a made-up osTicket inside the program. `live` talks to the plugin in your osTicket |
| `bridge_url` | address | none | Live only, and required there. It ends with `/ai-bridge/v1`: `https://<your osTicket>/api/ai-bridge/v1`, or `.../api/http.php/ai-bridge/v1` if the web server does not know the short one. `http://` is allowed only for an address on this computer |
| `reading_key_env` | name of a variable | `OSTICKET_READING_KEY` | The variable with the reading key |
| `action_key_env` | name of a variable | `OSTICKET_ACTION_KEY` | The variable with the key for approved actions. It must be another variable |
| `verify_tls` | yes or no | `true` | Check the certificate. `false` is allowed only for an address on this computer |
| `ca_file` | path to a `.pem` file | none | One more certificate authority, for example that of your organisation |
| `installation_id` | 1 to 128 characters | none | The id that the plugin reports at `/health`. Another osTicket at the same address is then refused. Checked once, before the first request. **Required** in live mode with `customer_replies` or `apply_fields` |

## Reading

| Setting | Type | Default | Meaning |
| --- | --- | --- | --- |
| `attachment_downloads_enabled` | yes or no | `false` | The core may open attached files. Claude gets the tool only if `mcp.attachments.enabled` is on, too. Contents go to Claude unmasked |
| `changes_since` | time with time zone | none | Where the first look for changed tickets starts. Without it all tickets are read |
| `max_messages` | 200 to 2000 | `2000` | The newest messages of a ticket that the safety rules read. A ticket with more goes to a person |
| `customer_fields` | table: field name to label | empty | Form fields that customers fill in, for example `order_number: Order number`. See [Tickets that cannot be read completely](osticket-connector.md#tickets-that-cannot-be-read-completely) |
| `omitted_fields` | `person` or `hint` | `person` [proposed] | A ticket has filled form fields that the plugin does not send: `person` also gives the ticket to a person, `hint` only shows how many |
| `department_scopes` | table: department id to group | empty | Who may see which department, for example `"1": support`. In a filled table, a missing department gets a group that nobody has |
| `internal_knowledge_scope` | 1 to 64 characters | `osticket-internal` | The group for articles that osTicket does not show to customers |

## Limits and waiting

| Setting | Type | Default | Meaning |
| --- | --- | --- | --- |
| `rate_limit` | section | 20 requests in 10 seconds, 3 at once | The connector limits itself; osTicket has no limit for plugins. Parts: `requests_per_window`, `window_sec`, `max_concurrent_requests`, `daily_quota` |
| `timeout_sec` | number above 0 | `20` | Longest wait for the connection and for each part of an answer. A whole request may take 40 seconds more [proposed]; downloads have the time limit of the core |
| `get_max_attempts` | 1 to 10 | `3` | How often a read is tried. **A write is never repeated** |
| `max_retry_wait_sec` | 0 or more | `10` | Longest wait between two tries |
| `reconcile_window_sec` | whole number above 0 | `180` | How long the core looks for a note when nobody knows whether it was written |

## Replies and changes

Both are off at first. Each needs a switch here, a switch in the plugin and a switch in the core. **On a real osTicket they work only while
the plugin is in test mode**, whatever the settings say. So replies to real customers are blocked.

| Setting | Type | Default | Meaning |
| --- | --- | --- | --- |
| `customer_replies` | section | missing = off | Lets a person approve and send replies |
| `customer_replies.test_recipients` | list of customer ids | empty | Who may get a reply |
| `apply_fields` | list of `status`, `priority`, `department`, `team`, `staff` | empty | Which fields a person may let the program change. `staff` is accepted, but assigning a person is [not offered yet](osticket-connector.md#what-it-does) |

How approving works: [replies](https://github.com/JMartynov/support-agent-core/blob/main/docs/customer-replies.md),
[changes](https://github.com/JMartynov/support-agent-core/blob/main/docs/ticket-changes.md).

## `emulator`

Only for `mode: emulator`. What it imitates: [emulator.md](emulator.md).

| Setting | Type | Default | Meaning |
| --- | --- | --- | --- |
| `data_file` | path, JSON lines | none | Tickets, kept in memory and lost at the end. Format of the core's `generic_suite_v1.jsonl` |
| `data_db` | path, SQLite | none | Tickets that stay. Use one of `data_file` and `data_db`, never both |
| `knowledge_file` | path, JSON lines | none | Articles. Format of the core's `generic_knowledge_v1.jsonl` |
| `faults` | list | empty | Errors to imitate: [list](emulator.md#faults) |
| `osticket_version` | `1.18.5`, `1.17.9`, `1.18.1`, `1.16.6` | `1.18.5` | Which osTicket it plays |
| `customer_replies`, `hold_field` | yes or no | `false` | The switches of the plugin |
| `apply_fields` | list as above | empty | The fields that the plugin would allow |
| `test_mode` | yes or no | `true` | Whether it says that it is a test system |

## Keys and their rights

The keys are made on the osTicket server, either by the setup script of the plugin or by you in the plugin's settings. So an administrator
of osTicket gives them to you. A key has 43 to 128 characters: letters, digits, `_` and `-`.

| Key | Variable | What it may do | Who has it |
| --- | --- | --- | --- |
| Reading key | `OSTICKET_READING_KEY` | Read tickets, articles and lists; write internal notes; prepare replies and changes | The MCP server |
| Action key | `OSTICKET_ACTION_KEY` | Send an approved reply, make an approved change. It cannot read tickets | Only the window of the person who approves. That window needs the reading key as well |
| Test key | `OSTICKET_TEST_KEY` | Make and delete test tickets | Only `ticket-sim`, only on a test system |

- The MCP server does not start when it can see the action key.
- Equal keys, exchanged keys and keys of two different osTickets are refused.
- A key gives no more than the bot account in osTicket may do: departments under *Admin Panel > Agents > the bot > Access*.
- How to enter a key without leaving it in the history of the terminal:
  [core: enter the keys](https://github.com/JMartynov/support-agent-core/blob/main/docs/question-to-reply.md#enter-the-keys).

## Environment variables

| Variable | Used by | Meaning |
| --- | --- | --- |
| `OSTICKET_READING_KEY`, `OSTICKET_ACTION_KEY` | connector | The keys. Other names: `reading_key_env`, `action_key_env` |
| `OSTICKET_TEST_KEY` | `ticket-sim --backend live` | The key for test tickets. Another name: `--set test_key_env=...` |
| `SUPPORT_AGENT_SERVER_FILES` | `support-agent setup` | The folder with the plugin and its `setup.php`. The installer sets it |
| `OSTICKET_DEMO_VERSION` | `start_demo.py` | Another osTicket for the [guided demo](live-demo.md): `1.18.1`, `1.17.9` or `1.16.6` |
| `OST_BRIDGE_PATH` | `docker/stand.py` | Another folder with the plugin: [which one is used](../docker/README.md#the-plugin) |
| `OST_RESULTS` | `docker/results.py` | Another folder with results |
| `SAF_BRIDGE_DOCS`, `SAF_REQUIRE_BRIDGE_DOCS` | tests | Where the documents of the plugin are; with `1` a missing one is an error and not a skipped test |
| `SAF_CONFORMANCE_REPORT` | tests | Where the conformance test writes its report |

Other names with `OST_` are set by `docker/stand.py` itself. Proxies from `HTTP_PROXY` and `HTTPS_PROXY` are **not** used: they would see
the key. Certificates are those that your computer trusts, plus `ca_file`.

## Settings of `ticket-sim`

[`ticket-sim`](cli.md#ticket-sim-with-osticket) has most of them as options. The others are given with `--set NAME=VALUE`. They are checked
by [`sim_backend.py`](../src/saf_adapter_osticket/emulator/sim_backend.py).

| Name | Default | Meaning |
| --- | --- | --- |
| `backend`, `allow_live`, `state_dir`, `knowledge_file` | `emulator`, no, `state`, none | Use the options `--backend`, `--allow-live-sandbox`, `--state-dir`, `--knowledge` |
| `bridge_url` | none | Live: the address of the test system |
| `allow_test_endpoint` | no | Live: the test system is on another computer. **Never for a system with real customers** |
| `reading_key_env`, `test_key_env` | `OSTICKET_READING_KEY`, `OSTICKET_TEST_KEY` | Names of the variables with the keys |
| `emulator_db` | none | Keep the made-up osTicket in this file instead of in memory |
| `osticket_version`, `faults`, `department_scopes` | `1.18.5`, empty, empty | As above |
| `gdpr_delete_contacts`, `config_file`, `crm_file` | no, none, none | `ticket-sim` offers them for every connector. Here they do nothing |

## Files that the programs make

| Place | Made by | Content |
| --- | --- | --- |
| `.saf-demo/` | `python -m saf_adapter_osticket.emulator seed` | `emulator.sqlite` (the made-up osTicket), `saf.yaml`, `run_manifest_quickstart.json` |
| `.saf-demo/saf_mcp.sqlite` | MCP server | What the agent did, and the index of the articles: [stored data](https://github.com/JMartynov/support-agent-core/blob/main/docs/stored-data.md) |
| `state/` | `ticket-sim`, guided demo | List of the objects that a run made, results |
| `docker/.run/` | `docker/stand.py` | Made-up passwords of the test systems, results |
| `artifacts/` | you, with `--out` | Reports of the acceptance runs |

Git ignores all of them.
