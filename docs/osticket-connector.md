# osTicket connector

One connector for osTicket 1.16.6, 1.17.9, 1.18.1 and 1.18.5. It reads version and capabilities from the bridge's
`/health`; no version is configured. The bridge is the plugin
[osticket-ai-bridge](https://github.com/JMartynov/osticket-ai-bridge); the HTTP interface between them is its
[API contract](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/api-contract.md).

_Status: tested against the [emulator](emulator.md), and with the real plugin in an unmodified osTicket in Docker; see
[Not proven yet](#not-proven-yet). To try it without osTicket: [quick start](quick-start.md)._

## What it does

| Capability | State |
| --- | --- |
| Changes, tickets, events, knowledge, templates, directory | on |
| Internal notes with correlation id | on |
| Search by ticket number, other tickets of the customer or organisation | on |
| Ticket search, lists and numbers per status (adapter API 1.3) | on when the plugin offers it (contract 1.1). With an older plugin off, `supports_ticket_search: false` |
| Attachments | listed; download only with `attachment_downloads_enabled` |
| Field changes | dry run always; applied only for fields enabled in the connector **and** the bridge. Both empty by default |
| Assigning to a person | not offered yet, whatever the bridge allows. Decided by the owner on 2026-12-23 |
| Customer replies | off. Needs `customer_replies` here, the bridge's switch and its hold field |
| Customer history from a CRM, webhooks | not available in osTicket. The part `customer` of `read_ticket` uses the ticket's own history |
| The customer's other tickets | the part `other_tickets` of `read_ticket`, from the bridge's list (customer, then organisation). The bridge does not name the department there: with `department_scopes` the listed tickets are read one by one until 11 that you may see are found. After 34 reads, or 100 tickets in the bridge's list, the answer says that there may be more. Such an answer can take about 10 seconds with the default `rate_limit` |

## Settings

```yaml
adapter:
  plugin: osticket
  settings:
    mode: live                       # emulator (default) | live
    bridge_url: https://helpdesk.example.test/api/ai-bridge/v1   # or .../api/http.php/ai-bridge/v1
    reading_key_env: OSTICKET_READING_KEY    # name of the variable, never the key
    action_key_env: OSTICKET_ACTION_KEY      # set this variable only in the approver's process
```

**Connect Claude:** copy [`saf.yaml`](../examples/claude-mcp/saf.yaml) and
[`.mcp.json`](../examples/claude-mcp/.mcp.json), change the marked lines, and set the variable `OSTICKET_READING_KEY` in
the window where you start Claude Code ([how](https://github.com/JMartynov/support-agent-core/blob/main/docs/question-to-reply.md#enter-the-keys)). The server then reads tickets and writes internal notes; it sends nothing to customers.

| Setting | Default | Meaning |
| --- | --- | --- |
| `apply_fields` | empty | `status`, `priority`, `department`, `team`, `staff`. Changes that a person approved ([core: ticket changes](https://github.com/JMartynov/support-agent-core/blob/main/docs/ticket-changes.md)); each field also needs its box in the plugin. A real osTicket is changed only while it is in test mode, whatever the core's settings say |
| `customer_replies` | absent = off | `test_recipients`: customer ids that replies may go to, and only while the helpdesk is in test mode. On a real osTicket nobody else gets a reply, whatever the core's settings say (core ADR-013) |
| `installation_id` | – | Value from `/health`; another helpdesk at the same address is refused. Checked once per process, before the first read or write: a helpdesk exchanged later is noticed after a restart. Without this setting no request is added. Required with `customer_replies` or `apply_fields` |
| `attachment_downloads_enabled` | `false` | Lets the core open attached files. Claude gets the tool only with `mcp.attachments.enabled: true`, with or without the support chat ([core documentation](https://github.com/JMartynov/support-agent-core/blob/main/docs/mcp-configs/README.md)). File contents go to Claude unmasked |
| `changes_since` | all | Where the first poll starts |
| `omitted_fields` | `person` | A ticket with filled form fields that the plugin does not send: `person` shows their number and gives the ticket to a person, `hint` only shows the number |
| `max_messages` | 2000 | Newest messages of a ticket that the safety rules read, 200 to 2,000. A ticket with more goes to a person |
| `department_scopes` | empty | Access scope for each department id. If filled, a missing department gets a scope nobody has |
| `verify_tls`, `ca_file` | `true`, – | The check can be off only for an address on this computer |
| `customer_fields` | empty | Form fields that customers fill in, with a label: see [Tickets that cannot be read completely](#tickets-that-cannot-be-read-completely) |
| `internal_knowledge_scope` | `osticket-internal` | Access scope of articles that osTicket does not show to customers |
| `get_max_attempts`, `max_retry_wait_sec` | 3, 10 | How often and after what longest wait a read is repeated. Writes are never repeated |
| `reconcile_window_sec` | 180 | How long the core looks for a note whose outcome is unknown |
| `emulator` | – | Settings of the [emulator](emulator.md) |
| `rate_limit` | 20 in 10 s, 3 at once | The connector limits itself; osTicket has no limit for plugins |
| `timeout_sec` | 20 | Longest wait, in seconds, for a connection and for each part of an answer. A whole request may take 40 seconds more [proposed], enough for the longest answer at 100 KB a second. After that it counts as a lost answer: reading is tried again, a write is an unknown outcome and is never repeated. Attachment downloads have the core's time limit instead |

The names are final: they are those of the code (`config.py`), and an unknown name is refused. Values marked [proposed]
work, but the owner has not confirmed them.

## Which osTicket field fills which field of the interface

The names in the middle are those of the bridge. osTicket's own words end there.

| Field of the interface | In the bridge | In osTicket |
| --- | --- | --- |
| `status_ref` | `status_id` | Status |
| `priority_ref` | `priority_id` | Priority |
| `group_ref`, `groups` | `department_id`, `departments` | Department |
| `category_ref`, `categories` | `topic_id`, `topics` | Help topic |
| `sla_ref`, `slas` | `sla_id`, `sla_plans` | SLA plan |
| `assigned_staff_ref`, `assigned_team_ref` | `staff_id`, `team_id` | Agent, team |
| `requester_ref`, `organization_ref` | `user_id`, `organization_id` | User, organization |
| event `group_transfer` | `department_transfer` | Transfer to another department |
| knowledge type `article`, `knowledge_category_ref` | `faq_id`, `category_id` | FAQ and its category |

## Ticket search

| In the interface | Sent to the bridge | Good to know |
| --- | --- | --- |
| `acl_scopes` | `department_ids`, from `department_scopes` | The same table that gives a ticket its scope. Without one of its departments nothing is asked. Without a table the rights of the bot account decide alone, as when a ticket is read |
| `text` | `text` | Ticket number, subject, customer messages and replies to the customer; no notes, fields or names. A number that osTicket cannot search, such as `12`, is compared with the ticket number only (`number`) |
| `status_refs`, `state`, `assigned_staff_ref` | `status_ids`, `state`, `staff_id` | An id that is no number is refused |
| `unassigned` | `unassigned` | Neither a person nor a team |
| `created_*` | `created_from`, `created_to` | Whole seconds |
| `updated_*`, `sort` | `contact_from`, `contact_to`, `contact_*` | See below |

- **`updated_at` in a list is the last contact:** the last message of the customer or reply to the customer. The bridge
  orders and filters by it, because osTicket's own time also changes when a colleague only opens a ticket. So an opened
  ticket can show a later time than the same ticket in the list. The connector declares this
  (`ticket_list_updated: last_contact` [proposed]), and CONF-26 checks it.
- **Total:** only known when the whole result is on one page. Counting is a request of its own. It refuses a number
  that osTicket cannot search, such as `12`.
- **A search that took too long** (5 seconds) is not repeated; the error is `ValidationAdapterError`. A busy search is repeated.
- **Merged and archived tickets:** a ticket that was merged into another one is not listed, its messages find the other one.
  Only when a short number is compared with the ticket number is a merged ticket with that number listed too.
  An archived ticket is listed with `state: archived`.
- **While tickets change,** the changed one can be missing on the next page, or come twice with the oldest first.
- **Not passed on, because the interface has no place for it:** words that osTicket cannot search and leaves out (such as
  `the`), the filters for department, exact number and overdue, and in a list the due time, team, waiting time and department.

## Safety rules

- **Merged tickets of another access scope are only counted** (`related_omitted`), when `department_scopes` is filled.
  The same holds for a merged ticket whose department is not known: only the first three are read, and one can fail.
  The price: a reader sees that something is left out, but not which ticket, and nobody knows which ticket holds the
  answers. Whether the customer still waits is then "unknown", and if this ticket was merged into the hidden one, the
  number of recipients too. The bridge still refuses a note or reply to a merged ticket. Without a table nothing is
  left out.
- **Two keys.** The reading key reads, writes notes and prepares replies. The action key sends replies and applies
  approved changes. Equal, short or exchanged keys and keys of two different helpdesks are refused.
- **The action key is read late:** only if replies or field changes are configured, and only when the first of them needs
  it. Where it is missing, replies can be prepared but not approved or sent.
- **The connector names the action key's variable** to the core, also a renamed one. The MCP server of a core with adapter
  API 1.4 does not start when it is set.
- **A note is one request.** The bridge looks for the correlation id, compares the version and stores the note under its
  ticket lock. The ticket's first design had separate requests for this, which leaves a gap between them.
  After a new note the connector checks that it can be read; if not: `SilentWriteFailureError`.
- **A write is never repeated.** Whatever is not certainly "nothing stored" is `WriteTimeoutUnknownOutcome`:

| Answer to a write | Result |
| --- | --- |
| No connection | `TransientNetworkError`, nothing stored |
| Lost answer; any answer that is not the bridge's JSON, also 401, 403, 404, 408 or 410; a refusal without `stored: no` | `WriteTimeoutUnknownOutcome` |
| 5xx of the bridge with `stored: no` | `TransientNetworkError`, nothing stored |
| 429; `BUSY` with `stored: no` | `RateLimitError`, nothing stored |
| 400 with exactly "URL not supported" (plugin missing or off) | `ValidationAdapterError`, nothing stored |

- **Field changes are all or nothing.** One impossible field refuses the whole change.
- **Logs** hold method, path without ids, status and time. No keys, texts, addresses or answers of the server.
- An answer of more than 4 MB or a compressed one is not read. After a write that is an unknown outcome.
- Errors do not hold the HTTP request, because it carries the key.
- No cookies, redirects or proxy settings of the environment are used. No access to osTicket's database.

## Customer replies: who sees what

The reply is prepared in the MCP server's process, which must not hold the key that can send.

| | Preparing, reading key | Approving and sending, action key |
| --- | --- | --- |
| Recipient, sender and subject for the screen (`display`) | empty | always filled, otherwise refused |
| `subject` for the core's rules (stop topics, prompt injection) | filled | filled |
| Messages, version, recipient id, context token | same | same |

- The approver signs the **context token**. The bridge calculates it from the recipient's id and address, the sender's
  address and name and the subject. If one of them changes between preparing, approval and sending, the token differs and
  nothing is sent (`StaleContextError`).
- A text that osTicket would store differently is refused before it is sent.
- `is_test_target` needs test mode **and** a listed customer id. `connection.emulator` is `True` only for the emulator
  inside this package, never for a Docker stand, a local address or a server that claims to be one.

## Differences from other helpdesks

- osTicket cannot store some characters (list in the contract). In notes they are replaced and `text_changed` is set.
- A change of the due date or an overdue mark appears as event type `other`.
- **An approved reply is the agent's own:** it is stored under the account of the agent, so it is marked as an action of the
  agent. An unattended run therefore skips it, also with an older core. With adapter API 2.2 each customer and staff
  message also has `message_ref`, the entry id that sending returned, so the core finds the reply in its own ledger. The
  connector works with every core of adapter API 2.x; an older one ignores the field and has no CONF-28.
- Ids of people are written `staff:7`, `user:7`, `system`, because osTicket counts staff and customers separately.
- An unknown hold is reported as "no hold" in the ticket; replies stay off without a hold field.

## Tests

| What | Where |
| --- | --- |
| CONF-01 to CONF-28, four versions, everything off and everything on | `tests/emulator/test_conformance.py` |
| Requests and answers against the bridge's OpenAPI documents, keys per endpoint | `tests/emulator/test_emulator_contract.py` |
| Reading, notes, attachments, ticket number | `tests/emulator/test_adapter.py` |
| Ticket search, lists and numbers | `tests/emulator/test_ticket_search.py` |
| An approved reply starts no further unattended run (needs a core with adapter API 2.2) | `tests/emulator/test_reply_echo.py` |
| Field changes; customer replies | `tests/emulator/test_field_changes.py`, `tests/emulator/test_customer_replies.py` |
| From the question to the sent reply: find, open, prepare, approve, status | `tests/emulator/test_question_to_reply.py` |
| What is repeated and what never; settings, connection | `tests/emulator/test_client.py`, `tests/emulator/test_connection_and_settings.py` |
| `ticket-sim` with the core's generic suite, guard | `tests/emulator/test_sim_backend.py` |
| **The real plugin in a real osTicket:** conformance off and on, replies up to the caught mail, field changes, `ticket-sim`, and the emulator compared with it | `tests/stand/bridge/test_connector.py` |
| **Every endpoint of the contract with the same data:** the emulator (as each of the four versions) | `tests/emulator/test_every_endpoint.py` |
| The same on a real osTicket, each answer compared with the emulator's | `tests/stand/endpoints/test_real_osticket.py` |

`uv run python docker/stand.py endpoints all` runs the last two groups and prints one table, endpoint by target. What did
not run is shown as "not run". A new operation in the contract without a scenario fails the emulator suite.

`uv run python docker/stand.py bridge <version>` starts a stand, runs `tests/stand/bridge` together with the plugin's own tests
and removes the stand. It needs Docker and the checkouts of `osticket-ai-bridge` and `support-agent-core`.

Tests that need the sibling checkouts `osticket-ai-bridge` or `support-agent-core/fixtures` are skipped without them.
In CI a missing `osticket-ai-bridge` makes the run red, and the job summary says why ("Contract tests: NOT RUN"). To run them
there, the owner sets the secret `BRIDGE_READ_TOKEN`: its own token that can only read the contents of `osticket-ai-bridge`.
With it, missing documents fail the job.

## Conformance Suite in CI

The checks CONF-01 to CONF-28 come from the core (`saf_adapter_sdk.conformance`); what each one proves is in
[adapter-plugins.md](https://github.com/JMartynov/support-agent-core/blob/main/docs/adapter-plugins.md).

1. The workflow `.github/workflows/ci.yml`, job `python`, runs on every pull request, on `main` and every night. It checks
   out the core next to this repository with the secret `CORE_READ_TOKEN` (branch: variable `CORE_REF`, default `main`).
2. `uv run pytest` runs `tests/emulator/test_conformance.py` against the emulator. The report is strict: a failed
   **or skipped** check fails the test, and so the job.
3. The variable `SAF_CONFORMANCE_REPORT` names the report file. The job uploads it as the artifact
   `saf-conformance-report`, also after a failed test: open the run on GitHub, section "Artifacts".

The uploaded report is that of osTicket 1.18.5 with everything switched on. The same test file also runs every check for all
four versions, with everything on and everything off. The real plugin is checked with Docker, not in CI (see above).

On your computer: `SAF_CONFORMANCE_REPORT=report.json uv run pytest tests/emulator/test_conformance.py`.

**State on 2026-12-30:** GitHub Actions is switched off for this repository. Until the owner switches it on, there is no
report from CI, and only local runs count.

## Differences from the original plan

The plan was written before osTicket was examined. Where they differ, this page and the bridge's contract count:

| In the plan | Built |
| --- | --- |
| Bridge address `/api/ai-bridge.php` | `/api/ai-bridge/v1` or `/api/http.php/ai-bridge/v1` |
| Version check, search for the note and writing as three requests | One request; the bridge does all three under its lock |
| `ticket-sim --reset-mode manifest` or `snapshot` | Only the manifest: each run removes exactly its own objects. There is no such flag |
| `supports_customer_graph` and three capabilities for a side bar, template search and the access model | Renamed to `supports_customer_context`; the other three are not in the adapter interface |
| Emoji pass through unchanged | osTicket cannot store most of them: replaced in notes, refused in replies |

## Messages nobody wrote by hand

`is_auto_reply` of an entry is true for a mail that a program sent, and for the canned response that an osTicket ticket filter sends
to a new ticket. osTicket stores such a response like a colleague's reply; the plugin names it with contract 1.2 (`auto_kind`).

- **Customer mails keep their place.** Mails from mailing lists and automatic mails stay messages of the customer. The mark does not
  say that they can be ignored.
- **Unknown stays unknown.** With an older plugin, a reply without a staff member may come from a filter or from a deleted
  account; then `is_auto_reply` is `None`. An older plugin also reports a filter's response as an ordinary reply if a
  colleague opened the ticket, and the connector cannot notice that.
- **Languages.** The plugin recognises the response by its sender name in the languages switched on in osTicket. After such a
  language is switched off, older responses in it are unknown, or look like a reply of the colleague who opened the ticket.

## Tickets that cannot be read completely

The connector reads the newest messages of a ticket up to `max_messages`, and the plugin cuts a message at 100,000 characters. When text is missing for one of these reasons, the connector sets `is_source_incomplete` (adapter API 1.5). The core then lets a person decide, because its safety rules did not see the whole ticket.

The model gets at most the newest 200 messages, whatever `max_messages` says, and the usual trimming to a size follows. All
messages that were read stay in `untrimmed` for the rules.

Two more limits matter for long tickets:

- The core's rules accept at most 200,000 characters per ticket. With 300 characters per message, that is about 660
  messages. A longer ticket goes to a person as well (`text_rule_limit`).
- 100 messages are one request. 2,000 messages are 20 requests, the whole default `rate_limit` for 10 seconds, so reading
  the same ticket again, or another one, can wait. On the test stands with 1.18.5 and 1.16.6, 2,000 messages took about 2 to 4
  seconds (2026-12-24, made-up messages, other work on the same computer).

**Texts that osTicket itself has cut.** osTicket keeps articles, canned responses, subjects and form fields in database columns
of 65,535 bytes, HTML included. The end of a longer text is lost there without an error. We tried it on 1.18.5 (2026-12-30): saving an article and a canned response of 70,000 characters with osTicket's own code
reported success, and 65,535 bytes were stored. A plugin with contract 1.3 names such texts, and the connector
puts this line before them: `[Not complete: the end of this text is missing.]`

- **Articles and canned responses** keep working, with the line as their first words. An article gets it with the next
  synchronisation.
- **A ticket** with such a subject or form field also gets `is_source_incomplete`: it goes to a person, and no customer reply
  is prepared for it (`conversation_too_long`).
- **An older plugin** cannot say it. Then nothing is marked, as before.
- A text that just fits (65,532 to 65,535 bytes) is marked as well: nobody can tell it from a cut one.
- **What to do:** split the article in osTicket. The lost end is not in the database any more.

Decision (2026-12-30): the mark is part of the text, not a new field of the adapter interface. The interface has no place for
it in an article or a canned response, and ticket messages have done it this way from the start. With a new field, every adapter and
every place that shows an article would have to change, and a place that forgets it would show a cut article as complete. The
line stands at the **beginning**, unlike that of a message: the server shows a model only the first part of a long article
(at most 1,200 characters), so it would never see a mark at the end. The price: the words of this line are
found by a search of the articles, too, but only for articles that are cut.

**Form fields.** The plugin sends only the fields that its setting `custom_fields` names (default: none). With contract 1.2 it
also says how many filled fields it left out, never their names or values. The connector shows the number among the
ticket's fields as `(filled form fields not shown)`, with the setting of the plugin that makes them readable. The core's
safety rules cannot read such a field, and a legal request or a cancellation could stand in it. So a ticket with one goes
to a person (`ticket_incomplete`); the default is `person`.

In daily use this means: every ticket with even one filled field that is not sent goes to a person, until that field is
named in `custom_fields`. So name all fields of the ticket forms there, also the harmless ones, before the first run.
`hint` stops the hand-over for all tickets, also for those with a request in such a
field. A password field is never sent, so a ticket with a filled one always goes to a person under `person`.

The model sees a field's text only if the connector's setting `customer_fields` names it too, with a readable label:

```yaml
customer_fields:
  order_number: Order number
```

The plugin sends no label and does not say whether a field is internal, so the connector cannot tell. Name there only
fields that customers fill in, never the hold or VIP field of the plugin: the connector does not know their names and
cannot refuse them. Every other filled field is read by the safety rules, and `read_ticket` only says that
there is one. A reply or note may repeat what stands in a named field.

- Not counted: empty fields, unticked checkboxes, uploaded files (they are listed as attachments), subject and priority.
- osTicket does not store who filled a field. One that a colleague filled counts like one that the customer filled.
- Not counted either, and so not noticed: text in a field that staff cannot see in osTicket.
- A plugin older than contract 1.2 sends no number, and the connector then shows nothing.
- The core's safety rules read the fields that are
  sent.

## Not proven yet

The [guided demo](live-demo.md) with real Claude and the real plugin passed on 2026-12-25 on an unmodified osTicket in Docker:
all 12 scenes on 1.18.5, and the scenes `find`, `solve`, `twice`, `triage` and `outdated` on 1.16.6, 1.17.9 and 1.18.1.
Not tested, as of 2026-12-30:

| What | Who | By when |
| --- | --- | --- |
| A production installation | Administrator, with the maintainer | Before the first real customer |
| A customer's osTicket with other plugins, languages, PHP modules or a MySQL database. The stands are new installations with MariaDB | Administrator, on a copy of the helpdesk | Before the first real customer |
| A broken network: lost answers are produced in the connector's own HTTP client | Maintainer | Before the first real customer |
| Real mail delivery: the stands catch every mail. osTicket does not report it, so `delivery` is `unknown` | Administrator | Before replies to real customers |
| Limits and speed on a customer's server. `rate_limit` and `reconcile_window_sec` (180) are assumptions | Administrator | Before the first real customer |
| The automatic checks on GitHub, with the weekly comparison with a real osTicket: none has run there yet ([core #45](https://github.com/JMartynov/support-agent-core/issues/45)) | Maintainer | When GitHub Actions is switched on |

**Maintainer** is the owner of this repository, **administrator** the person who runs an installation. No calendar dates are
set.
