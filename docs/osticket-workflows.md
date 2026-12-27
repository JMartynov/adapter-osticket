# osTicket: complete workflows and the API access they need

_Step 2 of the osTicket track (T-07, T-08, T-09), 2026-12-23. Follows [osticket-research.md](osticket-research.md)
(versions, plugins, first findings). The HTTP contract that results from this document is
[osticket-ai-bridge/docs/api-contract.md](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/api-contract.md)._

**Marks.** Statements about osTicket come from the four official release archives (1.18.5, 1.17.9, 1.18.1, 1.16.6;
checksums in the research document), read on 2026-12-23. They were **read, not executed**, unless an experiment (E-…,
section 4) is named with a result. Design decisions are **[proposed]**. Open points are called unknown.

## 1. Result in short

1. **The API is enough for all full workflows, with the gaps in section 5.** The gaps are limits of
   osTicket itself, not missing endpoints. The experiments (section 4) confirmed the basis; for W1 to W15 no endpoint had to be added. W16 came later and needs two more (EP18, EP19).
2. The bridge needs **18 product endpoints**, all through one plugin. osTicket's own API covers none of them.
3. Two keys: one for **reading and internal notes**, one for **approved actions** (customer replies, field changes).
4. Seven test endpoints exist in a separate file that a release never contains.
5. The research document needs three corrections, see section 6.
6. The adapter interface needs a few optional additions; they are listed in section 3.

## 2. Workflows

People: **C** customer, **E** engineer (osTicket staff), **A** agent, **T** test runner. EP = endpoint of the bridge
(section 3).

### W1 New ticket

| Step | Who | Read or done | Timing and failure cases |
| --- | --- | --- | --- |
| 1.1 By e-mail | C | osTicket fetches mail (cron or piping) and creates the ticket | Delay = fetch interval. Ban list, filters or the limit of open tickets can refuse it: then **no ticket exists** and A never sees it |
| 1.2 Web form | C | Ticket with form fields of the help topic | The subject may be generic; the facts are in custom fields |
| 1.3 osTicket API | C, other system | `POST /api/tickets.json` with osTicket's own key | Not used by us |
| 1.4 By staff for a customer | E | `source` is phone, e-mail or other; the first message still belongs to the customer | An internal note may exist before A reads the ticket |
| 1.5 Classify | A | Ticket, first message, fields, attachments (EP3) | A blank form gives an empty message; osTicket stores `-` for an empty text |

The bridge offers **no** ticket creation in the product: no workflow step of the agent needs it.

### W2 Pick-up by polling, without gaps

| Step | Who | Read or done | Timing and failure cases |
| --- | --- | --- | --- |
| 2.1 First start | A | Changes since a chosen time (EP2, `since`) | Without a start time a large installation would be read completely |
| 2.2 Normal poll | A | Next page with the cursor of the last call | A note does not change `ticket.updated`, so new **entries** and **events** must count as changes too |
| 2.3 Several pages | A | Ticket ids in ascending order within one sweep | A ticket that changes during the sweep comes again in the next one |
| 2.4 Crash or lost answer | A | Same cursor again | Delivery is *at least once*; a repeat is allowed, a gap is not |
| 2.5 Late commit | – | Ids are given at insert, rows appear at commit | The sweep goes back a few seconds and ids, so repeats are possible |
| 2.6 End of summer time | – | osTicket stores local time without a zone | One hour occurs twice; for that hour the sweep starts one hour earlier |
| 2.7 Lost access, deletion | E | Ticket moved to a department A may not see, or deleted | Not reported by osTicket. A sees `404` at the next read |

### W3 Investigation

| Step | Read | Notes |
| --- | --- | --- |
| 3.1 Thread | Customer messages, staff replies, notes, channel, author id, time (EP3, EP4) | Edited entries exist twice in the database; only the current one is returned. Texts over 65,000 characters are stored as a file; the bridge reads them through osTicket |
| 3.2 History | Status, assignment, transfer, priority (EP6) | Old values are mostly not recorded; new values only for some events |
| 3.3 Customer and organisation | Ids, VIP and allow-listed fields (EP3) | No e-mail address with the reading key |
| 3.4 Earlier tickets | Tickets of the same customer and organisation (EP8) | Only tickets in departments A may see |
| 3.5 Duplicates | The same list, compared by the core | osTicket has no duplicate detection of its own |
| 3.6 Similar tickets of others | – | **Later.** The core's own case memory covers this today |
| 3.7 Ticket by its number | Internal id for the number people use (EP9) | osTicket has two numbers: the id in the address and the visible ticket number |
| 3.8 Custom fields | Allow-listed names only (EP3) | Password fields are never returned |
| 3.9 Attachments | Metadata with the ticket, bytes on request (EP14) | Two places, see below. Files stored by a storage plugin are read through osTicket's file class |
| 3.10 FAQ, canned responses | EP15, EP16 | Canned texts contain variables such as `%{ticket.number}`; they are returned unchanged |
| 3.11 SLA and overdue | Plan, due time, overdue flag (EP3) | The flag is set by osTicket's cron, so it can lag |
| 3.12 Access | Departments, teams, statuses, staff access (EP17) | A staff member limited to assigned tickets must not appear with full department access |

**Where osTicket keeps files.** EP3 lists both kinds and EP14 serves both.

| Origin | Kept as | Listed in |
| --- | --- | --- |
| E-mail attachment, file next to the message box of the web form, later messages | `Attachment` of type `H`, bound to the thread entry | `entries[].attachments` |
| Separate file field of a form (`FileUploadField`) | `Attachment` of type `E`. Its key is a checksum of field id and form entry id; the ids of the files stand in the saved answer | `ticket.form_attachments`, with the field name |

The checksum is **not unique**. 1.18.5 and 1.17.9 therefore also compare the file ids in the saved answer; 1.18.1 and
1.16.6 do not (read in the source). The bridge always compares them itself, otherwise a file of another ticket could be
shown. Reading by the saved answer works in all four versions (E-17). Staff can
change a form field later, so the framework must treat the origin of such a file as unknown.

### W4 Internal note

| Step | Who | Read or done | Failure cases |
| --- | --- | --- | --- |
| 4.1 Check | A | Version of the ticket (EP5) | Changed: `409 STALE_CONTEXT`, nothing stored |
| 4.2 Write | A | Note with correlation id and the version A read (EP10), staff alerts off. The version is required; `null` only for a hand-off card or a repeated id | Same id again: the existing note is returned |
| 4.3 No answer | A | Look for the correlation id (EP7) | Found: finished. Not found within the window: a person decides; never a blind repeat |
| 4.4 Characters osTicket cannot keep | A | The bridge writes a readable form (`°` as "degrees") and says `text_changed` | The correlation id survives in every case (E-03) |

The note and its id are stored **in one insert**. The id is part of the stored entry, not added afterwards, because a
crash in between would leave a note that nobody can find.

### W5 Draft, approval, reply

| Step | Who | Read or done | Failure cases |
| --- | --- | --- | --- |
| 5.1 Draft | A | Draft in the core or as a note | – |
| 5.2 Approval screen | E | Recipient, sender, subject, whole conversation (EP11 with the action key; preparing uses the reading key and gets no addresses) | Refused with a reason: locked, closed, merged, other recipients, blocked address, no e-mail account |
| 5.3 Send | A after approval | EP12 with exact text, expected version and conversation, end of approval | Any difference: refused, nothing sent |
| 5.4 Lost answer | A | EP13 looks for the stored reply | Never sent a second time |
| 5.5 Crossed message | C | A message stored between check and sending | Reported as `crossed`. It cannot be prevented completely, see gap G3 |
| 5.6 Delivery | – | osTicket ignores the result of the mail server | Delivery is always `unknown`. A bounce may arrive later as a message or alert |

Characters that osTicket cannot keep are **refused before sending**, not replaced: the customer must get the approved text.

### W6 The customer answers, W7 several rounds

| Step | Who | Read or done | Failure cases |
| --- | --- | --- | --- |
| 6.1 Answer | C | New entry; found by polling | Out-of-office mail is marked by osTicket; the bridge passes the mark on |
| 6.1a Answer to a merged ticket | C | With the mail headers of an earlier reply the answer lands in the parent. With **only the child's number** in the subject osTicket makes a **new ticket** (E-20) | A sees a new ticket without a link. The customer's earlier tickets (EP8) show the closed child, whose `related` names the parent; A says so in its note. From an unknown address: new ticket in 1.18.5 and 1.17.9, parent in 1.18.1 and 1.16.6 |
| 6.2 Closed ticket | C | osTicket reopens it if its status allows | If not, osTicket does not accept the message on this ticket. What the customer sees then depends on the installation |
| 6.3 Message while A works | C | Version and conversation token differ | Draft and approval become invalid; A starts again from the new state |
| 7.1 Next round | all | W3 to W6 again; own notes and replies are marked | The conversation token ignores the agent's own notes that the core names |

### W8 Hand-over to a person

| Step | Who | Done | Notes |
| --- | --- | --- | --- |
| 8.1 Hand-off card | A | Internal note (EP10) | Works today, no further right needed |
| 8.2 Proposal | A | EP10a dry run: what would change, what osTicket would refuse | Reading key |
| 8.3 Assign, transfer, team, priority | A after approval | EP10a apply | **Built and tested, off by default** (owner decision, 2026-12-23). Needs a person's approval, bound to the ticket version and exactly this change. osTicket sends its own alerts. A transfer reopens a closed ticket |
| 8.4 Tags | – | osTicket has none | Alternative: an allow-listed custom field (later) |

### W9 End state

| Step | Who | Done | Notes |
| --- | --- | --- | --- |
| 9.1 Propose | A | Dry run with the target status | osTicket refuses closing with open required fields, open tasks or a missing help topic; the dry run reports it |
| 9.2 Close or reopen | E, or A after approval | EP10a apply; only statuses of the state open or closed | `archived` and `deleted` are refused: with the right permission osTicket **deletes the ticket at once** when it gets the deleted status |

### W10 Special tickets

| Case | What osTicket does | What the bridge does |
| --- | --- | --- |
| Merged | Child is closed, its entries **move** to the parent, a different customer becomes a collaborator there (E-10) | Reading works and names the parent; notes and replies to the child are refused (E-18), and on the parent too while it has a second recipient |
| Linked | Only a reference; both stay separate (E-10) | Reference returned; replies allowed |
| Collaborators | Further recipients | Reply refused in V1, because the approval names one recipient |
| Staff lock | Another person is editing | Reply and field changes refused (`locked`); notes are allowed |
| Closed | See 6.2 | Notes allowed; replies refused |
| Archived | Not in queues | Reading allowed, writing refused |
| Deleted | Rows are gone | `404`; not part of the changes |

### W11 Spam and irrelevant mail

Filters and the ban list work before a ticket exists. For a ticket that exists, A proposes the end state (W9) in a note.
Banning an address is an administrator's decision and is **not offered**. A reply to a banned address is refused.

### W12 Erasure of a customer

An administrator deletes the customer and the tickets in osTicket; osTicket refuses to delete a user who still has
tickets. The bridge deletes nothing. The framework's own copies are erased with its own command by customer reference.
**Order matters:** run that command first, or keep the customer id, because osTicket does not report deletions. Later
reads give `404`.

**A ticket that disappears** (deleted, or moved where A may not see it). Read in support-agent-core on 2026-12-23:

| Open work | Today | Missing |
| --- | --- | --- |
| Run in Mode A | Ends as `FAILED`; as a permanent error it goes to a person | – |
| MCP tool call | General error `ADAPTER_ERROR` (`NotFoundError`) | Own code "ticket not available" with a clear next step |
| Note with unknown outcome | The lookup fails, so it becomes `AMBIGUOUS` and stays so for ever | A final state "ticket not available", request to the person withdrawn |
| Prepared reply | Stays `PREPARED` until it expires; then its text is removed | Cancel at once, with the reason |
| Approval | Voided when sending is tried. Nothing is sent | – |
| Reply with unknown outcome | Stays open; a person can settle it | As for the note |
| Reminders | The core has none | – |
| Local copies (memory, attachments) | Stay until their retention period ends | Offer erasure to an administrator |

`404` alone is no proof of a deletion: the bot may have lost its access for a while. **[proposed]** The core settles open
work only after a second `404` some time later while `/health` is good, never deletes data by itself, and records why.
This is a core follow-up, no change of the interface: `NotFoundError` already says what is needed.

### W13 Support chat

An engineer opens the chat at any stage and gives an id or the visible number (EP9). Reading is the same as W3; a saved
note is W4 with its own correlation id. EP7 lists all ids on the ticket, which the limit of saved chat notes needs.

### W14 Tests

Only in test mode, only from local addresses, never in a release (section 3, T1 to T7). A full reset is a database
snapshot of the stand, not an endpoint. The stages of the acceptance run:

| Stage | Needs | Covered by |
| --- | --- | --- |
| S0 Prepare | Test system proven, earlier run finished, state before | EP1, T7, T5; **database and Mailpit** |
| S1 Intake | Customer, organisation, tickets, files, earlier tickets, articles, canned responses with past dates; read back | T1; database. The real ways in (e-mail, web form) are tested on the stand without T1, a few cases only |
| S2 Pick-up | Every new ticket once | EP2 |
| S3 Investigation | All reads | EP3 to EP9, EP14 to EP17 |
| S4 Draft | Note exactly as staff see it | EP10, T4 |
| S5 Approval | Customer or staff member acts in between | T2, T3 |
| S6 Reply | Exactly one reply, one mail, one recipient | EP11 to EP13; **database and Mailpit** |
| S7 Customer answers | Answer in the same ticket, also on a closed one | T2 |
| S8 Outcome | Fields as expected, nothing else changed | EP3, EP6; **database and Mailpit** |
| S9 Cleanup | Only the run's objects removed | T6, T5; **database and Mailpit** |

**T1 to T7 alone cannot prove that nothing else changed**, and they should not: they belong to the plugin under test.
The proof comes from outside:

- **Database:** a read-only account of the stand. Before and after the run, one checksum per row of tickets, entries,
  events, users, organisations, collaborators, form answers, attachments, files, articles, canned responses, staff,
  roles, departments and settings. Rows of the run are left out by id; every other row must be equal. Known technical
  changes (sessions, system log, search index, ticket number counter, time of the last mail fetch and sign-in) are on a
  fixed list. The connector itself never reads the database.
- **Mailpit:** its own interface lists **every** caught mail. Each must have an expected recipient and reason; an
  automatic answer or a staff alert counts too. Cleanup removes only mails to addresses of the run.

**Requirement for the connector (T-09): a real osTicket is never reported as an emulator.** The Docker stands run real
osTicket on `127.0.0.1`. The scripted approver may confirm doubtful wording only on the emulator (owner decision of
2026-12-23, "simulator only"; ADR-013 in support-agent-core), and it relies on `ReplyContext.connection`.

- `connection.emulator` is `True` only if the connection in use goes to the emulator that ships with this connector.
- It is never concluded from the address, the port, a setting, test mode, `/health` or a test recipient. A loopback
  address proves nothing here.
- Everything else, all four Docker stands included, is `emulator=False`. If the connector cannot tell, `connection` is
  `None`, which the core treats as a real helpdesk.
- `is_test_target` is a separate statement: it can be `True` on a stand, while `emulator` stays `False`.

| Test for T-09 | Expected |
| --- | --- |
| Connector on its own emulator | `emulator=True` |
| Real osTicket on `127.0.0.1`, test mode on, test recipient | `emulator=False`; the scripted approver refuses doubtful wording and nothing is sent |
| Configuration says "emulator", the address leads to a stand | `emulator=False` or a refused configuration |
| Another local server that answers `/health` like the bridge or claims to be an emulator | not `True` |

The second test runs on all four stands.

### Rules for the connector (T-09) from the design review

| Rule | Test |
| --- | --- |
| Own switch for field changes, `apply_fields`, **empty by default**, separate from the bridge's. `metadata_apply_fields` = fields on both sides, read from `/health` | Only one side set: the field is not declared and never applied |
| `ACTION_NOT_POSSIBLE` on a field change becomes `ChangeNotPossibleError(*reasons)` with translated names (`priority_id` → `priority_ref`; table in the contract, section 7). `FEATURE_DISABLED` becomes `CapabilityNotSupportedError` | Each reason, each field name |
| `expected_version` is always sent. The interface's `None` becomes `null`; the core passes `None` only for a hand-off card or a repeat | Request without it is refused by the emulator, as by the bridge |
| `related` is cut to 100 by the connector itself, whatever the bridge sends; the rest is added to `related_omitted` | Emulator sends 150 |
| With `department_scopes`, a merged ticket of another scope or an unknown department is only counted in `related_omitted` | Other scope, department without a scope, more than three, one that cannot be read |
| Change with one allowed and one impossible field | Refused as a whole; no field and no version changes. On the emulator and on all four stands |
| Assigning to a person: the name is read with the action key for the approval screen only (decision 3), and never stored, logged or given to a model | The name is in no plan, result, error or log; without the action key nothing is shown |
| No request before the keys are known to differ and to be long enough | A wrong reading key is refused at the start, a wrong action key before its first request. The action key is read only when an approved action needs it |

### W15 Operation

| Topic | Solution |
| --- | --- |
| Health, version, capabilities | EP1. The connector decides by capability, never by a configured version |
| Key rotation | Each key has a current and a next value; both work until the administrator ends the change |
| Rate limits | osTicket has none for plugins. The connector limits itself; recommended web-server limit: contract, section 4 |
| Reverse proxy | osTicket's own `TRUSTED_PROXIES` must name the proxy, otherwise the address list and the HTTPS check see only the proxy (contract, section 3) |
| Busy ticket | The bridge waits a few seconds for its own ticket lock, then answers `503 BUSY`; nothing is stored |
| Large installations | `since` for the start, pages of at most 100, no total counts, response limit 1 MB |
| Update of the plugin | Replace the folder; settings stay (E-16). Contract version in the address |
| Disable, remove | Routes disappear (E-12). Notes and replies stay as normal osTicket entries. The plugin adds no tables or columns |

### W16 Finding tickets and planning work [built for OT-04, not released]

Added on 2026-12-23 at the owner's request. Tickets: OT-04 (plugin),
OT-05 (connector and emulator), OT-06 (tests).

| Step | Needs | In contract 1.0 | New in contract 1.1 |
| --- | --- | --- | --- |
| 16.1 Ticket by ID or visible number | EP3, EP9 | Yes | – |
| 16.2 List by status, department, assigned staff, unassigned, age | Filtered list with pages | – | `POST /tickets/search` |
| 16.3 Find by description | Text search in subject and messages | – | The same endpoint with `text` |
| 16.4 Number of tickets per status | Counts with the same filters | – | `POST /tickets/search/counts` |
| 16.5 What next | Priority, waiting time, due time | Yes, for one ticket (EP3) | The same fields in the list |
| 16.6 Customer's other tickets | EP8 | Yes | – |
| 16.7 Colleague at work | Assigned staff, last staff entry (EP3, EP4) | Yes | Reading the ticket lock only if a safe way is found |
| 16.8 Hand-over note, shift summary | EP3, EP4, EP6; the note is W4 | Yes | – |

Every endpoint must work on the emulator and on 1.16.6, 1.17.9, 1.18.1 and 1.18.5; one shared suite shows this as a table.

**Experiments:** done, E-22 to E-29 in section 4. The two endpoints are described in the bridge's contract 1.1,
an open draft (osticket-ai-bridge PR #10). They are `POST` requests that only read, so that no search text gets into the
access log of a web server.

## 3. Needs table

**When:** now = first release; off = in the first release but switched off; next = built, not released; later; no = not offered.
**Key:** R = reading and notes, A = approved actions, T = test only.

| EP | Endpoint | Steps | When | Key | osTicket class and method |
| --- | --- | --- | --- | --- | --- |
| 1 | `GET /health` | W15 | now | R or A | `THIS_VERSION`, plugin configuration |
| 2 | `GET /changes` | W2 | now | R | `Ticket`, `ThreadEntry`, `ThreadEvent` with `values()` |
| 3 | `GET /tickets/{id}` | 1.5, W3, W10, W13 | now | R | `Ticket`, `DynamicFormEntry::forTicket`, `User`, `Organization`, `SLA`, `Attachment` |
| 4 | `GET /tickets/{id}/entries` | 3.1, W5, W7 | now | R | `ThreadEntry::getBody` |
| 5 | `GET /tickets/{id}/version` | 4.1, 6.3 | now | R | calculated by the bridge |
| 6 | `GET /tickets/{id}/events` | 3.2 | now | R | `ThreadEvent` |
| 7 | `GET /tickets/{id}/note-marks` | 4.3, W13 | now | R | `ThreadEntry` of type N, author = bot |
| 8 | `GET /tickets/{id}/history` | 3.4, 3.5 | now | R | `Ticket::objects()` by `user_id`, `user__org_id` |
| 9 | `GET /tickets?number=` | 3.7, W13 | now | R | `Ticket::objects()` by `number` |
| 10 | `POST /tickets/{id}/notes` | W4, 8.1 | now | R | `Ticket::postNote` |
| 10a | `POST /tickets/{id}/metadata` | 8.2, 8.3, W9 | dry run now, apply built and off | R or A dry run, A apply | `isCloseable`, `setStatus`, `transfer`, `assign`, `updateField` |
| 11 | `POST /tickets/{id}/reply-context` | 5.2 | off | R or A; addresses only with A | `getRecipients`, `getActiveCollaborators`, `Banlist::isBanned`, `getLock` |
| 12 | `POST /tickets/{id}/replies` | 5.3 | off | A | `Ticket::postReply` |
| 13 | `POST /tickets/{id}/replies/lookup` | 5.4 | off | A | `ThreadEntry` of type R |
| 14 | `GET /attachments/{id}` | 3.9 | now | R | `Attachment`, `AttachmentFile::open` |
| 15 | `GET /knowledge` | 3.10 | now | R | `FAQ`, `Category` |
| 16 | `GET /templates` | 3.10 | now | R | `Canned` |
| 17 | `GET /directory` | 3.12, 8.2, 9.1 | now | R | `Dept`, `Team`, `Topic`, `TicketStatusList`, `Priority`, `SLA`, `Staff::getDepts` |
| 18 | `POST /tickets/search` [contract 1.1] | 16.2, 16.3, 16.5 | next | R | table `_search` of `MysqlSearchBackend`, `ticket`, `thread` |
| 19 | `POST /tickets/search/counts` [contract 1.1] | 16.4 | next | R | the same |

Test only (key T): T1 `POST /__test__/seed` (tickets, files, articles and canned responses, dates in the past), T2 `POST /__test__/tickets/{id}/customer-message`,
T3 `POST /__test__/tickets/{id}/staff-action`, T4 `GET /__test__/entries/{id}/stored`, T5 `GET /__test__/runs/{run_id}`,
T6 `DELETE /__test__/runs/{run_id}`, T7 `GET /__test__/health`.

**Not needed or not offered**

| Capability | Decision | Reason |
| --- | --- | --- |
| Create tickets, users, organisations | no | No agent step needs it; tests use T1 |
| Delete anything, ban an address, change permissions, settings, FAQ | no | Forbidden in V1, administrator's work |
| Attachments with a reply | later | Not in the interface or ADR-013 |
| Similar tickets by meaning | later | Core memory covers it; words are found by EP18 |
| Webhook for changes | later | Polling covers W2; the signals `ticket.created` and `threadentry.created` would allow it |
| Tasks, merging, linking, collaborators, spam actions | no | People do this in osTicket |

**Least privilege.** The bot is a normal staff account with limited department access. The bridge applies osTicket's
own access check in addition to the key, answers `404` for a ticket the bot may not see, and checks the role permission
(`ticket.reply`, `ticket.assign`, `ticket.transfer`, `ticket.close`, `ticket.edit`) before an approved action. The bot's
role must **not** contain `ticket.delete`; `/health` warns if it does.

### Differences between the versions that matter

Compared function by function (whitespace ignored). 1.17.9 and 1.18.5 are identical in every function used here.

| Subject | 1.18.5, 1.17.9 | 1.18.1 | 1.16.6 | Consequence |
| --- | --- | --- | --- | --- |
| Text shown to staff | Sanitised **again** when displayed | Shown as stored | as 1.18.1 | Plain text format, escaped once, is right in all (E-02) |
| Characters removed | also `°` and `º` | `°` is kept | as 1.18.1 | List of keepable characters per version (E-03) |
| `Ticket::postNote`, `postReply`, `postMessage`, `assign`, `setStatus` | – | same signature | same signature | One code path |
| `Ticket::updateField`, `checkStaffPerm`, visibility of staff | – | other code, same signature | as 1.18.1 | One code path, tested on all |
| Method override `_method` | from the form data of a POST | from the **address** | as 1.18.1 | The bridge must read the real method and refuse `_method` |
| Status codes of `Http::response` | 413, 429 known | unknown, become 500 | as 1.18.1 | Bridge sets the status itself (409 is unknown everywhere) |
| `Attachment::canDownload` | exists | missing | missing | Bridge does its own check in all versions |
| Plugin settings | per instance | per instance | per plugin | Small separate class for 1.16.6 |

### Adapter interface

What fits as it is: ticket, entries, events, notes with correlation id, version check, knowledge, templates, directory,
attachments, the reply port. What osTicket cannot do is declared: no webhooks, no hard abort, no deals or renewal risk.
**Missing**, proposed as optional additions (API 1.2, details in support-agent-core `docs/adapter-interface.md`):

| Need | Step | Addition |
| --- | --- | --- |
| Meaning of the change cursor | W2 | Documented rule and a "no gap" check; no new field |
| Characters the helpdesk cannot keep, known beforehand | 4.4, 5.1 | Capability `unstorable_characters` (ranges), so that a draft is written without them |
| Note stored with replaced characters | 4.4 | `WriteResult.text_changed` |
| Which fields can really be changed | W8, W9 | Capability `metadata_apply_fields`; an undeclared field is refused, never ignored |
| Approved field change: exact old and new values, version, end of the approval | 8.3, 9.2 | Optional port `MetadataChangeAdapter` (plan, apply once) |
| Team as target and as current value | 8.3 | `assigned_team_ref` in patch and ticket, `teams` in the directory |
| Open, closed or archived without knowing status ids | W6, W9, W10 | `state` of the ticket |
| Due time | 3.11 | `due_at` |
| Merged and linked tickets | W10 | `related`, at most 100, the rest counted in `related_omitted` |
| Out-of-office mail | 6.1 | `is_auto_reply` of an entry. Without it the mark of osTicket would be lost in the connector, and an automatic mail would count as the customer's answer |
| Unknown origin of a file from a form field | 3.9 | **Later.** No new field: an attachment that no entry names has an unknown origin, and nothing in the core decides by origin today |
| Earlier tickets, visible number | 3.4, 3.7 | Optional port `TicketFinder` with its own capability |

## 4. Experiments

Only a running osTicket can prove these. They ran on 2026-12-23 on unmodified osTicket 1.18.5, 1.17.9, 1.18.1 and 1.16.6
(Docker stands of this repository, MariaDB). Without another remark the result is the same in all four.
E-18 to E-21 ran on 1.17.9 and 1.18.1 later the same day; raw results: [evidence](evidence/experiments-18-to-21.json).
E-22 to E-29 (search and lists, W16) ran in the evening in all four versions, on MariaDB 10.11 (1.16.6, 1.18.1), 11.4 and 11.8;
queries and raw results: [evidence](evidence/experiments-22-to-29.json). E-23 (one word), E-26 and E-28 were repeated later that
day with the plugin of osticket-ai-bridge PR #11 (draft), and E-24 was measured again with it. Its tests are in PR #22 of this
repository (draft), for E-26 `test_an_account_limited_to_assigned_tickets` and `test_a_ticket_that_somebody_else_closed`.

| No. | Check | Changes the design if | Result |
| --- | --- | --- | --- |
| E-01 | Note with `<server name> & "x" < 5`, HTML-escaped once and twice: stored text and text shown to staff | no single method shows the exact text | **No single method.** The HTML format needs three escapes in 1.18.5 and 1.17.9, two in 1.18.1 and 1.16.6, and always changes white space. Not used |
| E-02 | The same as osTicket's plain `text` format, with spaces, tabs, empty and long lines | it is exact everywhere: then it is preferred to HTML | **Exact in all four versions** as plain text, escaped once. Only several empty lines become one, and empty lines at start and end go. This is the method |
| E-03 | `°`, `«»`, `®`, emoji, characters above U+FFFF, raw and as numeric reference; is the end of the text still there? | text is cut, or references survive | Removed everywhere: most emoji, `✔`, U+00A9 to U+00AE (with `©`, `®`, `«`). `°`: removed in 1.18.5 and 1.17.9, kept in the others. Newer emoji and rare characters become `????`. The text is **not** cut. Numeric references do not help |
| E-04 | Notes of 64,000, 66,000 and 251,000 characters | reading back is incomplete | Exact up to 131,002 characters. Above 65,535 bytes the column is empty and the text is in a file, so a search in the column misses the correlation id. Above 250,000 osTicket appends "(truncated)". **Limit 60,000 bytes** |
| E-05 | Reply: one mail, only to the owner; state before and after; stored before the mail leaves; mail server down | several recipients, or not stored first | One mail, only to the owner, also with a collaborator. Entry stored before the mail leaves, and also with the mail server down. Status and assignment unchanged. `alert` must be on, otherwise no mail is sent |
| E-06 | Named database lock with two parallel requests, and after a PHP failure | not exclusive or not released | Exclusive with three parallel requests; free again after a PHP failure |
| E-07 | Which actions change `ticket.updated`; does opening a ticket change it? | decides what the version may contain | **Opening a ticket in the panel changes `updated`; a note changes nothing.** Reply, message, assignment, transfer and status change it. `updated` is no version and no cursor |
| E-08 | Closing with an open required field and an open task; the deleted status | the dry run cannot predict it | Open task and empty required field: refused with a message. A field added after the ticket was created has no answer row, and closing is allowed. Deleted status: ticket is gone; without the permission refused |
| E-09 | Edited entry: ids, flags, times | an edit is not visible as a change | New row with a new id and the old creation time; the old row is hidden. The ticket row does not change |
| E-10 | Merge (both kinds) and link; answer to a child | parent cannot be named | Both kinds of merge move the entries to the parent and close the child; its customer, if another person, becomes a collaborator of the parent (tested with two customers). The parent is named. Writing a message to the child stores nothing. A link leaves both tickets separate. 1.16.6 reports a failed link although it was made |
| E-11 | Delete a ticket: remaining rows | deletions could be reported after all | Ticket and entries are gone. One event "deleted" remains, with the number of the old thread only. Deletions still cannot be reported |
| E-12 | Route, headers, status codes, disabled plugin, help desk offline | address or headers do not arrive | Both addresses and `X-API-Key` work; `Authorization` does not arrive. All status codes arrive when set directly. Disabled plugin or unknown address: `400`, "URL not supported". Works while osTicket is offline |
| E-13 | 1 MB JSON; cookies set by the route | lower limit needed | 1.1 MB arrives unchanged. A session cookie is set on every answer |
| E-14 | UTC conversion with two database time zones | wrong times | osTicket's conversion is right in UTC and in Europe/Berlin, but **one hour wrong** when the database has a zone setting of its own (seen on 1.18.5; other versions not tested). The bridge lets the database convert |
| E-15 | Past dates stay; effect of cron | seeding needs another way | Dates set in the database stay. Saving through osTicket's classes sets `updated` to now. Cron changes only tickets that are overdue, so the calculated due date must be set too |
| E-16 | Install, configure, disable, update, remove | settings are lost | Settings survive disabling and an update; uninstalling removes them. From 1.17 the plugin **and** its instance must be active. 1.16.6 keeps the old version number after an update |
| E-17 | File in a separate form field: listed, readable; the same checksum for two fields (for example field 1, entry 23 and field 12, entry 3) | the files cannot be told apart by the saved answer | File listed and readable by the ids in the saved answer, in all four versions, through the public web form. Two fields with the same checksum were not produced |
| E-18 | Note on the child of a merge | the note is lost | **Stored in the child's old thread and not visible in the parent.** The bridge refuses such a note; the connector writes to the parent. Also seen: 1.18.1 and 1.16.6 store `0000-00-00` as change time of a new entry |
| E-19 | Priority changed as in the panel | the change cannot be noticed | One event "edited" with old and new value; `updated` and `lastupdate` change. Changing only the saved answer leaves no trace, so the bridge uses osTicket's own function |
| E-20 | Mail to a merged child through osTicket's e-mail interface | the answer is lost | With the mail headers of an earlier reply it lands in the parent. With only the child's number in the subject it makes a **new ticket**. From an unknown address: new ticket in 1.18.5 and 1.17.9, parent in 1.18.1 and 1.16.6. Fetching from a mailbox was not run |
| E-21 | `“ ” „ ‚ ‘ ’ ‹ › – — … »` in note, reply and mail | no replacement for `« »` | All kept exactly, also in the mail |
| E-22 | osTicket's search index right after a message, a reply, a note, an edit | the index is late | **No delay.** Every entry is in it at once, an edited one with its new text. It also contains **internal notes** and the bot's correlation ids, so the plugin must filter |
| E-23 | What is found: index with whole words, with beginnings of words, and a plain search in the text | words, codes or languages are not found | Index: error codes, version numbers, e-mail addresses, German and Cyrillic words are found, also words with signs when searched as a phrase. **Not found:** the middle of a word, words under 3 characters, 36 very common words, part of a Chinese sentence. A plain search finds all of these. Operators such as `+` or `@` cause a database error when they are passed on unchecked; quoted words cause none |
| E-24 | Time with 20,000 tickets and 100,000 entries | more than a few seconds | See the table below. The database's time limit stops a long query (MariaDB; MySQL not tested) |
| E-25 | A ticket changes between two pages | other tickets are lost or repeated | In the four cases tested, no other ticket was lost or repeated. The changed one is missing with "newest first" if it had not been read yet, and comes twice with "oldest first" if it had |
| E-26 | Staff account limited to assigned tickets | hidden tickets show in totals | List and numbers agree. They contain the open tickets assigned to the account or to its team and tickets referred to it; a ticket of nobody is not there. **When somebody else closes the ticket in osTicket, the setting for referring closed tickets decides** (`auto_refer_closed`, on by default): on = referred to the former assignee and still visible, off = no longer visible. In the first run the status was changed directly in the database; osTicket's own closing did not run, so nobody was referred and the ticket was gone |
| E-27 | What moves `lastupdate` | order by last change is wrong | Customer message, closing, reopening. **Not** a staff reply, note or assignment, so it is no good order |
| E-28 | Form fields in the index | a search reveals fields that are not allowed | A unique word in a text field, entered in the panel, is in the index row of the ticket and nowhere else. The plugin leaves such hits out and finds nothing |
| E-29 | `lastmessage` and `lastresponse` of the thread | no usable time of the last contact | They change exactly with a customer message and a staff reply; notes, assignment, closing and reopening do not touch them. Usable for the order |

**E-24, milliseconds in the database** (middle of three runs; 20,000 tickets, 100,000 made-up entries of about 250 characters; one computer, busy at times). These queries leave out internal notes, but of the access rule they contain only the
departments. The finished plugin with the whole rule is in the second table.

| Query | 1.16.6 | 1.17.9 | 1.18.1 | 1.18.5 |
| --- | ---: | ---: | ---: | ---: |
| Index, rare word (20 hits) | 2 | 3 | 2 | 2 |
| Index, word in a third of all entries | 876 | 800 | 533 | 622 |
| Index, count for that word | 949 | 872 | 619 | 377 |
| Plain search, rare word | 1047 | 1272 | 877 | 768 |
| Plain search, nothing found | 1312 | 1490 | 963 | 1117 |
| List by last message or reply | 218 | 306 | 241 | 227 |
| List by newest entry or event of any kind | 1259 | 2679 | 1181 | 1342 |
| Count per status | 88 | 117 | 86 | 74 |

**E-24 with the finished plugin, milliseconds for a whole request** (middle of three runs, seen by the client; whole access
rule, notes and form fields left out). Second number: after adding 1,000 tickets with 5,000 texts of about 20 KB.

| Request | 1.16.6 | 1.17.9 | 1.18.1 | 1.18.5 |
| --- | ---: | ---: | ---: | ---: |
| List, newest contact first | 292 / 268 | 284 / 353 | 482 / 368 | 431 / 334 |
| Second page | 254 / 276 | 275 / 353 | 367 / 445 | 803 / 302 |
| List, open and unassigned | 110 / 105 | 228 / 216 | 118 / 167 | 348 / 202 |
| Numbers per status | 190 / 277 | 227 / 338 | 264 / 202 | 230 / 195 |
| Search, rare word (20 hits) | 187 / 216 | 207 / 149 | 267 / 187 | 203 / 149 |
| Search, word in a third of all entries | 883 / 3018 | 1121 / 3464 | 1582 / 3764 | 1136 / 3563 |
| Search, two frequent words | 891 / 1903 | 1179 / 2672 | 1345 / 1923 | 1256 / 5140 |
| Search, nothing found | 147 / 172 | 124 / 135 | 135 / 208 | 121 / 138 |
| Numbers for the frequent word | 995 / 1992 | 790 / 2321 | 1057 / 2766 | 788 / 2892 |

What follows from it:

- A word that is in a third of all entries is the slow case, and long texts make it slower. After 5 seconds the answer is
  `SEARCH_TIMEOUT`. Two frequent words on 1.18.5 with the long texts were right at that limit; a larger helpdesk will reach it
  for such words.
- A filter by state did not make it faster (1.18.5, long texts: 2,857 ms without, 2,828 ms with it, middle of five). With
  filters that no ticket fitted the answer came after 109 ms. Filters that leave a few tickets were not measured.
- Observation on 1.18.1 only: the first form of the plugin asked the index inside a condition (`IN (… UNION …)`) and reached
  the limit even for a rare word. The likely reason is that MariaDB ran it again for every ticket. The search is now a table
  that is joined. The queries of the first table use `IN` without `UNION` and were not affected.
- MariaDB reports the limit inside its text index as error 188 instead of 1969. The plugin treats both as `SEARCH_TIMEOUT`.
- The database does not stop a phrase in time: with 150,000 entries that all had both words and a limit of 0.3 seconds it
  stopped after 19 seconds (1.16.6 and 1.18.5). The same two words without a phrase stopped after 1.3 to 2.4 seconds. So the
  plugin uses no phrases: signs separate words, and `read-only` also finds `read only`. Whole requests for these two words took
  2.3 to 4.1 seconds.
- Many frequent words delay the limit too. The security review measured this; the plugin accepts at most 10 words [proposed].
- Not measured: MySQL, more than 150,000 entries, and several searches at the same time.

## 5. What osTicket cannot do

| Gap | Effect | How it is handled |
| --- | --- | --- |
| G1 Delivery state of a reply | "Sent" can never be confirmed | Shown as `unknown`; the stored reply is proof only that osTicket accepted it |
| G2 Report of deleted tickets | Not in the changes | `404` at the next read, see W12 |
| G3 Stop a customer message in the moment of sending | A very short gap remains | Checked directly before; afterwards reported as `crossed` |
| G4 Keep all characters (emoji, `«`, `©`, partly `°`) | Notes: replaced. Replies: refused | `text_changed`, or a clear refusal |
| G5 Old values in the history | Often unknown | Returned as empty, never guessed |
| G6 Tags, deals, renewal risk | Do not exist | Declared as not supported |
| G7 Hold for legal or billing reasons | No such field | A configured field; without it replies stay off |
| G8 Report of mail refused before a ticket exists | Invisible for A | Administrator checks osTicket's log |

## 6. Corrections to the research document

1. **"Check and write under one lock"** (section 5, item 7) is too strong. A lock on the ticket row does not stop a new
   customer message, and parts of osTicket end a running transaction. The bridge uses its own named lock per ticket
   against parallel bridge calls, and gap G3 remains. The lock works as required (E-06).
2. **The version token must not contain `updated`** (item 5). Opening a ticket in the staff panel sets a lock, which
   saves the ticket and changes `updated` without any change of content (E-07). The token is a hash of the meaningful
   fields and the newest entry and event.
3. **The conversation token needs a list of own notes**, so the reply context is a `POST`, not a `GET` (item 7).

## 7. Decisions

| No. | Question | State |
| --- | --- | --- |
| 1 | Field for a legal or billing hold | Working assumption: a setting. Without it customer replies stay off. **The owner still names the field** |
| 2 | Field changes after approval (assign, transfer, priority, close) | **Decided by the owner, 2026-12-23:** built and tested, off by default |
| 3 | Names of staff | Working assumption: the reading key gives ids and departments, no names. The dry run with the action key names the person a ticket would go to, for the approval screen only. **Decided by the owner, 2026-12-23:** the approval screen may show the name, only to the approving engineer. Not to Claude, not in notes, logs or the audit. Our own additions [proposed]: not in errors either, and without a name the change is refused |
| 4 | Characters osTicket cannot keep | Working default until the owner objects (2026-12-23): in notes a readable form with `text_changed`; replies are never changed, the core tells the model beforehand and refuses before a person approves |
| 5 | French quotation marks `« »` in replies | **[proposed]** Avoid them in the draft, see below |
| 6 | Correlation id | Working default until the owner objects (2026-12-23): visible line `[ref:<id>]` at the end of the internal note, as in HubSpot |
| 7 | Version token | Working default until the owner objects (2026-12-23): `updated` is not part of it (E-07) |

**Decision 5.** osTicket removes `«` and keeps `»`, so a reply with French quotation marks is refused. An approved text is
never changed silently. Two ways, both before the approval:

- **A [proposed]:** the core tells the model which characters to avoid, and it writes `“ ”` in the draft. The approver
  sees and approves exactly that text. If the text still contains `«`, for example typed by a person, the draft is
  rejected with a message that names the character.
- **B:** the same with the plain sign `"`. Safest in every character set, but less usual in French.

`“ ”` is outside every range that osTicket's filter removes (read in all four versions). Whether it is stored
unchanged was tested on all four versions, in notes, replies and the mail: yes (E-21).
