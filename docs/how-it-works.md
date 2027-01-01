# How the osTicket connector works

osTicket has no interface with which a program could read tickets. So there are two halves: a small
[plugin in osTicket](https://github.com/JMartynov/osticket-ai-bridge) that answers requests, and this connector that asks them. The
[core](https://github.com/JMartynov/support-agent-core/blob/main/docs/how-it-works.md) decides what may happen. It never imports the
connector: Python finds it by its name (`osticket`) through an *entry point*, a line in [`pyproject.toml`](../pyproject.toml).

## The parts

```mermaid
flowchart LR
  Claude -->|MCP tools| Server[MCP server and rules<br>support-agent-core]
  Server -->|adapter interface| Adapter[adapter.py<br>OsTicketAdapter]
  Adapter --> Bridge[bridge.py<br>two connections]
  Bridge -->|reading key, HTTPS and JSON| Plugin[plugin<br>osticket-ai-bridge]
  Plugin --> Osticket[(osTicket<br>and its database)]
  Bridge -->|mode: emulator, same process| Emulator[emulator/server.py]
  Emulator --> DB[(emulator.sqlite)]
  Server --> Store[(saf_mcp.sqlite<br>audit trail, articles)]
  Person[Person who approves] -->|saf-cli, action key| Actions[replies.py<br>changes.py]
  Actions --> Bridge
```

| Part | Files | What it does |
| --- | --- | --- |
| Settings | [`config.py`](../src/saf_adapter_osticket/config.py) | Checks every setting and key; an unknown name is refused |
| Adapter | [`adapter.py`](../src/saf_adapter_osticket/adapter.py) | Reads tickets and writes notes. It implements the [adapter interface](https://github.com/JMartynov/support-agent-core/blob/main/docs/adapter-interface.md) |
| Connections | [`bridge.py`](../src/saf_adapter_osticket/bridge.py), [`client.py`](../src/saf_adapter_osticket/client.py), [`certificates.py`](../src/saf_adapter_osticket/certificates.py) | One connection for each key; limits, repeats of reads, certificates |
| Translation | [`wire.py`](../src/saf_adapter_osticket/wire.py), [`mapper.py`](../src/saf_adapter_osticket/mapper.py) | Checks the plugin's answers and turns them into the core's objects |
| Errors | [`errors.py`](../src/saf_adapter_osticket/errors.py) | Turns a refusal of the plugin into an error that the core knows |
| Search | [`search.py`](../src/saf_adapter_osticket/search.py) | Lists, numbers and text search |
| Approved actions | [`replies.py`](../src/saf_adapter_osticket/replies.py), [`changes.py`](../src/saf_adapter_osticket/changes.py) | Replies and ticket changes, both off at first |
| Set-up | [`setup.py`](../src/saf_adapter_osticket/setup.py), [`server_setup.py`](../src/saf_adapter_osticket/server_setup.py) | What `support-agent setup` asks, and the part on the server over SSH |
| Emulator | [`emulator/`](../src/saf_adapter_osticket/emulator/) | A made-up plugin for tests and demos: [emulator.md](emulator.md) |

The two halves agree on a *contract*, a description of every request and answer:
[API contract](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/api-contract.md). The connector needs contract 1.x; the newest
is 1.3. They talk only over HTTP and JSON. The connector never touches osTicket's database or code.

## Reading a ticket, step by step

You say "Open ticket 1". Claude calls the tool `read_ticket`, and the core asks the adapter.

1. **Who answers?** With `installation_id` the connector first asks the plugin which osTicket it belongs to and what kind of key it was
   given. Another osTicket, the wrong kind of key or an unknown contract stops everything. Without this setting it asks when it needs to
   know what the plugin can do.
2. **Ticket and messages.** One request gets the ticket with up to 100 messages; older ones follow in more requests. If the ticket changes
   meanwhile, reading starts again, at most three times.
3. **Merged tickets** are read, too, as far as you may see them.
4. **Translation.** The answer is checked; the department becomes the group that may see the ticket.
5. **Incomplete?** Too many messages, a text that osTicket has cut, or form fields that the plugin does not send: the connector says so, and
   the core gives the ticket to a person instead of guessing.
6. **Back to the core**, which masks personal data and gives the result to Claude.

The number that osTicket shows, such as 100014, is not the internal id. Say "find ticket 100014 and open it".

## Writing a note, step by step

1. The note gets a *correlation id*, a unique mark.
2. The connector sends **one** request with the note, the mark and the version of the ticket that Claude has read.
3. The plugin locks the ticket. It looks for a note with the same mark: then it returns that one. It compares the version: if somebody
   changed the ticket meanwhile, it refuses ("stale context"). Else it stores the note and opens the lock.
4. The connector reads back that the note is there. Only then it counts as written.

If the answer is lost, nobody knows whether the note is there. The connector says exactly this, and the core looks for the mark later. It
never simply writes again.

## Sending a reply

Claude can only prepare a reply. A person sees it in another program, with the action key, and approves it. The plugin gives a *context
token*, a short text calculated from recipient, sender and subject. If one of them changes before the sending, the token does not fit and
nothing is sent. Who sees what: [customer replies](osticket-connector.md#customer-replies-who-sees-what).

## Where data is stored

| Data | Place |
| --- | --- |
| Tickets, notes, replies | osTicket, or `emulator.sqlite` in the demo |
| Audit trail, article index, waiting replies | The core's database: [stored data](https://github.com/JMartynov/support-agent-core/blob/main/docs/stored-data.md) |
| Downloaded files | A folder of the core, only if downloads are on |
| Keys | Environment variables on your computer. osTicket keeps only a hash, from which the key cannot be read |

The connector itself keeps nothing on the disk.

## What protects what

| Danger | Protection | Where |
| --- | --- | --- |
| Claude sends something to a customer | The action key is not in Claude's server, and the server does not start if it sees it | `config.py`, core |
| A reply reaches a real customer | Only listed customers, and only while osTicket says that it is a test system | `replies.py` |
| A note is written twice | The mark, one request, no repeat | `client.py`, plugin |
| Somebody else's change is lost | The plugin compares the version under a lock | plugin |
| A stranger uses the plugin | Key, list of allowed addresses, HTTPS | plugin |
| The key leaves for another server | The address is checked, redirects and proxies are not followed | `config.py`, `client.py` |
| Customer data in logs | Logs hold method, path without ids, status and time | `client.py` |

Each threat with the test that proves the protection: [threats](threats.md). What nobody has tried yet:
[not proven yet](osticket-connector.md#not-proven-yet).
