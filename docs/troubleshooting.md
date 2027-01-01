# Something does not work

Find what you see, then follow the line. The meaning of each error message is in the [list of errors](errors.md). Problems of Claude and the
MCP server that have nothing to do with osTicket:
[core: troubleshooting](https://github.com/JMartynov/support-agent-core/blob/main/docs/troubleshooting.md). Problems on the osTicket server:
[plugin: troubleshooting](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/troubleshooting.md).

## First: which half is broken?

Run this in the folder `adapter-osticket`. It needs no osTicket and no key:

```bash
uv run ticket-sim all --adapter osticket --backend emulator --run-id check --fixtures ../support-agent-core/fixtures/generic_suite_v1.jsonl
```

- **It ends with `"failed": {}`:** the program is fine. Look at [osTicket](#connection-to-osticket) or [Claude](#claude-and-the-mcp-server).
- **It stops with an error:** start with [Installation](#installation).

## Installation

| You see | Why | What to do | It works when |
| --- | --- | --- | --- |
| `uv` is not found | uv is not installed, or the window is older than the installation | [Install it](installation.md#1-what-you-need), open a new window | `uv --version` shows a number |
| A message about `../support-agent-core/packages/...` | The core is not next to this folder, or has another name | Clone it there: [folders](installation.md#4-the-folders) | `uv sync --frozen` ends without an error |
| `needs adapter API ...` or `adapter plugin 'osticket' is not installed` | The two folders have different ages, or the command ran in another folder | Update both, then `uv sync --frozen` | The command above runs |

## The demo

| You see | Why | What to do | It works when |
| --- | --- | --- | --- |
| `is not seeded` | There is no demo in this folder yet | `uv run python -m saf_adapter_osticket.emulator seed` | `list` shows ten tickets |
| `already seeded` | The demo is there | `list` to see it, `seed --reset` to start again | The table appears |
| `is not empty and was not made by this command` | The folder holds other files | Choose another one with `--dir` | The same |
| `file not found: ...generic_suite_v1.jsonl` | The core is not next to this folder | [Folders](installation.md#4-the-folders) | The same |
| A file is in use at `--reset` | The MCP server still uses it | Close Claude, then again | The same |
| A ticket is not found | The number is not in the table | Use the numbers of `list` | Claude opens the ticket |

## Claude and the MCP server

| You see | Why | What to do | It works when |
| --- | --- | --- | --- |
| The server is not connected | Mostly a wrong path, or packages were installed during the start | Run the command of the server by hand in a terminal: the reason is shown there. Use absolute paths | `claude mcp list` says connected |
| `invalid osticket adapter settings: ...` | A name or value in `saf.yaml` does not fit. The words after the colon say which | Compare with [the settings](configuration.md) | The server starts |
| `not started: ... is set in this server's environment` | The action key is visible to Claude's server | Remove this variable there | The server starts |
| A ticket is refused although it exists | Its department belongs to a group that is not in `mcp.acl_scopes`, or to none | Add the department to `department_scopes` and the group to `mcp.acl_scopes` | Claude opens it |
| Every note is `BLOCKED` | The emergency switch is on | Look at `core.kill_switch_file` and `SAF_AI_ENABLED`. Ask who switched it on | A note is written |

## Connection to osTicket

First open `https://<your osTicket>/api/ai-bridge/v1/health` in a browser. Without a key the plugin has to refuse you: **an answer in JSON
proves that it is there.** With the setup program, `uv run support-agent doctor` checks the rest.

| You see | Why | What to do | It works when |
| --- | --- | --- | --- |
| A page of osTicket or of the web server instead of JSON | The plugin is missing or off, or the web server does not know the short address | Try `.../api/http.php/ai-bridge/v1/health`. If that works, use it in `bridge_url` | You see JSON |
| `environment variable ... is not set` | The key is not visible in this window | Set it in the window in which you start the program | Claude opens a ticket |
| `does not hold a key of 43 to 128 letters, digits, _ or -` | The key was copied with a space, or only a part of it | Copy it again | The same |
| `UNAUTHORIZED` | The key is wrong or was replaced | On the server: `sudo php setup.php new-code`, or make a new key in the plugin | The same |
| `FORBIDDEN_IP` | Your computer is not in the plugin's list. Typical after a change of network or VPN | On the server: `sudo php setup.php allow --allow <address>`, or add it in the plugin's settings | The same |
| `HTTPS_REQUIRED` | The address starts with `http://`, or osTicket does not know its proxy | Use `https://`; behind a proxy set `TRUSTED_PROXIES` in `ost-config.php` | The same |
| `switched off in the bridge`, also for reading | The bot account is missing or locked, or the plugin has two active instances | Unlock it, keep one instance | The same |
| A certificate is not trusted | Your organisation made it itself, or it has ended | Name the file of its authority in `ca_file`. Never switch the check off | The same |
| `leads to another osTicket installation than configured` | `installation_id` belongs to another osTicket, for example to the copy before | Check the address. If it is right, take the new id from `/health` | The same |

## Reading a ticket

| You see | Why | What to do | It works when |
| --- | --- | --- | --- |
| Almost every ticket goes to a person | It has filled form fields that the plugin does not send | Name all fields of your forms in the plugin's setting `custom_fields`: [why](osticket-connector.md#tickets-that-cannot-be-read-completely) | `(filled form fields not shown)` is gone |
| Claude does not see what stands in a field | The connector does not know that customers fill it in | Name it in `customer_fields` | Claude shows it |
| `osticket object not found` for a ticket that exists | The bot account may not see its department, or you used the number instead of the id | *Admin Panel > Agents > the bot > Access*; or "find ticket 100014" | Claude opens it |
| `the text search took too long` | A very common word | Rarer or more words | The list appears |
| Claude finds no article | The FAQ of osTicket is empty, or its articles are internal and your group is missing | Add articles, or `osticket-internal` in `mcp.acl_scopes` | The search finds one |

## Writing a note

| You see | Why | What to do | It works when |
| --- | --- | --- | --- |
| "stale context" | Somebody changed the ticket meanwhile. Nothing was written | Let Claude read the ticket again | The note is in osTicket |
| "unknown outcome" | The answer was lost; the note may be there | **Do not write it again.** Look into the ticket, then follow the [runbook](https://github.com/JMartynov/support-agent-core/blob/main/docs/runbook.md) | The note is there once |
| Emoji are replaced by words | osTicket cannot store them | Nothing to do | |

## Replies to customers

They are off at first. Each refusal has a short name: [why a reply is refused](errors.md#a-reply-or-a-ticket-change-is-refused).

| You see | Why | What to do |
| --- | --- | --- |
| `not_a_test_target` | The customer is not listed, or osTicket is no test system | Right for a real customer. To practise, use the [guided demo](live-demo.md) |
| `text_not_storable` | osTicket would change a character without saying so | Write the reply without it, mostly an emoji |
| The key for actions is missing | The window of the person who approves does not have it | Set both keys there: [keys](configuration.md#keys-and-their-rights) |

## Docker and the guided demo

| You see | Why | What to do | It works when |
| --- | --- | --- | --- |
| `Docker is running` fails | Docker Desktop is not started | Start it, wait until it is ready | `python start_demo.py --check` passes |
| `the plugin osticket-ai-bridge is there` fails | The third folder is missing | [Folders](installation.md#4-the-folders) | The same |
| `a stand for ... exists already` or `no other osTicket ... is running` fails | An earlier run was not cleaned up, or somebody uses it | `python start_demo.py --cleanup`, else `uv run python docker/stand.py down <version> --runs` | The same |
| A port is in use | Another program uses it | [Ports of the stands](../docker/README.md); stop the other program | The same |

## Still stuck?

Try it with the emulator, then open an [issue](https://github.com/JMartynov/adapter-osticket/issues/new/choose) with the message and the
commands. Never send a key, the address of your server, a name or the text of a real ticket. A security problem goes the way in
[SECURITY.md](../SECURITY.md).
