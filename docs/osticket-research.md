# osTicket research: versions, API needs, plugins

_Step 1 of the osTicket track. All sources read on 2026-12-23. The source code statements come from
reading the four official release archives named below; what was only read and not executed is marked **[read]**, what was
executed on the Docker stands (`docker/`) in all four versions is marked **[tested]**. Proposals are marked **[proposed]**;
what could not be found out is called unknown._

## Summary

1. **Versions:** 1.18.5 (current), 1.17.9 (second maintained line), 1.18.1 (older 1.18, most downloaded single release) and
   1.16.6 (no longer maintained by osTicket, supported by us: owner decision of 2026-12-23). All four must pass the same
   smoke, conformance and acceptance tests. How many installations use which version is **unknown**.
2. osTicket's own API can only **create** tickets and run cron. It covers none of the methods our connector needs.
3. No existing plugin covers the need. The best ones offer tickets, replies and notes, but no correlation id, no change
   cursor and no event log, and most support 1.18 only.
4. **Recommendation:** no third-party plugin; our own `osticket-ai-bridge` for all versions. A plugin can add HTTP routes
   through osTicket's `api` signal, without changing a core file, in all four versions.
5. The planned contract needs changes (section 5): address, text encoding, change cursor, customer replies, attachment
   check, version detection.

## 1. Versions

### Current and maintained

| Line | Latest | Date | Maintained? |
| --- | --- | --- | --- |
| 1.18 | 1.18.5 | 2026-12-02 | Yes |
| 1.17 | 1.17.9 | 2026-12-02 | Yes |
| 1.16 | 1.16.6 | 2023-03-08 | No release since; treated as unmaintained |
| 2.0 | none | no date given | Not released; no public release candidate yet |

- A maintainer wrote on 2024-03-20: "We support two major versions at a time" ([S3]). No published end-of-life
  dates were found. 1.17 will presumably end when the next line appears; the date is unknown.
- osTicket 2.0 is a new product: today's plugins will have to be ported ([S4]). Our bridge will not run there unchanged.
- The `osticket/osticket` image on Docker Hub was last updated on 2020-08-04 ([S5]). We need our own images.
- **Security:** 1.17.8, 1.18.4 and older are affected by CVE-2026-144337 (stored script through a collaborator name in an
  incoming e-mail), fixed in 1.17.9 and 1.18.5 ([S6]). This includes 1.18.1 and 1.16.6. We support both, name the vulnerability in our
  documents and recommend an update, but do not refuse the versions.

### How reliable are usage figures?

**Not reliable; there is no public statistic of installed versions.** What exists:

| Figure | What it says | Weakness |
| --- | --- | --- |
| GitHub downloads of the release archive ([S1]): 1.18.1 51,977; 1.18.2 31,359; 1.18.4 22,036; 1.17.2 18,128; 1.18.5 3,752 (three weeks old); 1.17.9 247; 1.16.6 3,237 | Interest over the time a version was the latest | Counts repeated and automatic downloads; no downloads from osticket.com, no git checkouts or hosting packages; favours versions that were current for long |
| Internet scans in early December 2026: 737 (Shodan) and 617 (Censys) hosts with affected releases ([S6]) | Lower bound of visible systems | One researcher; not split by version in the article |
| "More than 15,000 businesses" ([S6]) | Vendor statement | Not measured |

### Requirements

| osTicket | PHP according to its README | PHP the installer demands | MySQL (README) | Stand: PHP / MariaDB |
| --- | --- | --- | --- | --- |
| 1.18.5 | 8.2 to 8.4, 8.4 recommended | 8.2 | 5.5 or later | 8.4 / 11.8 |
| 1.17.9 | 8.1 to 8.4, 8.4 recommended | 8.2 (contradicts the README) | 5.5 or later | 8.3 / 11.4 |
| 1.18.1 | 8.1 to 8.2, 8.2 recommended | 8.0 | 5.5 or later | 8.2 / 10.11 |
| 1.16.6 | 8.0 to 8.1, 8.1 recommended | 8.0 | 5.5 | 8.1 / 10.11 |

- Only `mysqli` is required. `gd`, `intl`, `imap`, `zip`, APCu and others are recommendations.
- The README names MySQL only. MariaDB is our choice; all four versions install and run on it [tested]. MySQL is not tested.
- PHP security support ([S7]): 8.1 ended before 2026, 8.2 ends 2026-12-31, 8.3 2027-12-31, 8.4 2028-12-31.
- MariaDB community maintenance ([S8]): 10.11 until 2028-02, 11.4 until 2029-05, 11.8 until 2028-06.

### Archives and checksums

Files `https://github.com/osTicket/osTicket/releases/download/v<version>/osTicket-v<version>.zip`:

| Version | SHA-256 | Confirmed by GitHub? |
| --- | --- | --- |
| 1.18.5 | `f4babd1a60e83710a3e5b78ac2c53ab48b5d84ff1a0b73722a20269ede89f27b` | Yes, same digest in the release data |
| 1.17.9 | `7eea084f07fdf6100944855f394290e9502a5d7e7713306b9aa63abe8676bc6a` | Yes, same digest in the release data |
| 1.18.1 | `0802d63ed0705652d2c142b03a4bdb77a6ddec0832dfbf2748a2be38ded8ffeb` | No digest published |
| 1.16.6 | `d3919253070f71479b31b746a351891a6c17847e2b1c204a9db24511d8f8664a` | No digest published |

For the last two the checksum was calculated from our download. It proves that the file does not change later, **not**
that it was genuine on that day. The download page of osticket.com shows no checksums ([S2]).

### Why these four

- **1.18.5 and 1.17.9** are the maintained lines. The classes compared (`ticket`, `thread`, `plugin`, `dispatcher`,
  `format`, `staff`, `api`, `file`, `faq`, `canned`, `dept`) are **identical** in both, so 1.17.9 costs almost nothing extra.
- **1.18.1** stands for systems that were not updated. It differs in the text sanitiser, thread and file classes.
- **1.16.6** has the old plugin system: one configuration per plugin and no plugin instances. It costs the bridge
  its own branch and PHP 8.1. The owner decided on 2026-12-23 to support it.
- Not proposed: 1.15 and older (PHP 7), 1.18.2 to 1.18.4 (between two tested versions).

## 2. What the connector needs and what covers it

"Core API" is `POST /api/tickets.json|xml|email`, `POST /api/tasks/cron` and mail piping (`api/pipe.php`). The official
documentation says: "only ticket creation is supported" ([S9]); the code confirms it. The result is **the same in all
four versions**. "In osTicket" names the internal class a plugin can use.

| Adapter method | Core API | An existing plugin | In osTicket, for our plugin |
| --- | --- | --- | --- |
| `get_capabilities` | no | version or ping only | `THIS_VERSION`, `MAJOR_VERSION` |
| `pull_changes` | no | partly: lists with `since`, no gap-free cursor | `Ticket`, `ThreadEntry`, `ThreadEvent` (see below) |
| `get_ticket_bundle` | no | partly: ticket and thread | `Ticket`, `ThreadEntry` with `values()` |
| `get_ticket_version` | no | one plugin (Webair, ETag) | calculated by us |
| `list_audit_events` | no | nothing found | `ThreadEvent` |
| `find_note_by_correlation_id`, `list_note_correlation_ids` | no | **nothing** | search in `ThreadEntry` |
| `list_knowledge` | no | partly (BMSVieira) | `FAQ`, `Category` |
| `list_templates` | no | API Plus | `Canned` |
| `list_directory_and_acl` | no | lists yes, access matrix not found | `Dept`, `Topic`, `TicketStatus`, `Priority`, `SLA`, `Staff::getDepts()` |
| `download_attachment_stream` | no | yes, partly without checking the ticket | `Attachment`, `AttachmentFile` |
| `get_customer_context` | no | not needed; returns `None` | – |
| `add_internal_note` + correlation id + expected version | no | note yes; id and version **nothing** | `Ticket::postNote()` |
| `update_metadata` | no | partly | inactive in V1 |
| `get_reply_context` | no | nothing | `Ticket`, `ThreadEntry`, collaborators |
| `send_customer_reply` | no. An e-mail through `tickets.email` becomes a **customer** message or a new ticket, not a staff reply | yes, without approval checks | `Ticket::postReply()` |
| `find_customer_reply` | no | nothing | `ThreadEntry` of type `R` |

Facts that shape the bridge:

- **An internal note does not change the ticket's `updated` or `lastupdate`** [tested], so a cursor on `ticket.updated`, as in
  the plan, would miss notes. The cursor must also look at thread entries and events.
  Opening a ticket in the staff panel does change `updated`, so it is no version number either [tested].
- **No emoji** [tested]. osTicket creates its tables with the 3-byte `utf8` character set and removes most emoji, but also `©`,
  `®` and `«`, and in 1.17.9 and 1.18.5 `°`. Other 4-byte characters become `????`. The plan expects emoji to survive;
  osTicket itself does not keep them.
- **The sanitiser is htmLawed**, not HTML Purifier as the plan says. It removes HTML comments in all four versions, and `data-*`
  attributes in 1.17.9 and 1.18.5 [tested].
- **It first decodes `&lt;` and `&gt;`** and then removes unknown tags. A customer's text such as `<server name>`, escaped once,
  vanishes from an HTML note [tested]. A **text** note, escaped once, keeps it exactly in all four versions. Details:
  [correlation-id-note.md](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/correlation-id-note.md).
- Times are stored in the time zone of the database server, without a zone. osTicket's own conversion can be wrong when the
  database has a separate global zone [tested on 1.18.5]. The bridge should let the database convert and return UTC.
- osTicket has no field for a legal or billing hold. As with HubSpot, a configured field is needed before replies.
- osTicket ignores the result of sending an e-mail reply: with the mail server down, `postReply` still reports success and stores
  the reply [tested]. The delivery state is always `unknown`.

## 3. Existing plugins that offer an API

Looked at through GitHub (repository data, README, parts of the code). **No third-party code was run or copied.**

| Project | Licence | State | osTicket | Offers | At a glance |
| --- | --- | --- | --- | --- | --- |
| [markus-michalski/osticket-api-endpoints](https://github.com/markus-michalski/osticket-api-endpoints) 3.0.0 | GPL-2.0 or later (LICENSE file) | Active, 2026-12-21 | 1.18, PHP 8.3+ | Ticket create, search, read, update, **delete**; statistics; attachments | Best tested: unit tests, static analysis, a run against real 1.18.5. Two advisories (below) |
| [nks-hub/nks-osticket-plugin](https://github.com/nks-hub/nks-osticket-plugin) 1.4.0 | MIT | 2026-11-06 | 1.18, PHP 8.0+ | Tickets, replies, notes, assignment, **delete**, attachments | No tests. Copies a script into `api/`, edits `api/.htaccess`, adds columns to `ost_api_key`; the caller chooses the staff member |
| [HairyDuck/osticket-api-plus](https://github.com/HairyDuck/osticket-api-plus) | MIT | 2026-09-29 | 1.17, 1.18 | Tickets, replies, notes, canned responses, lists | Uses the `api` signal; one small smoke test; one large file |
| [Webair-SRL/osticket-agent-api](https://github.com/Webair-SRL/osticket-agent-api) 1.1 | GPL-2.0 | 2026-09-10 | 1.18 | Tickets, claim, assign, reply | Closest to our idea: one key per agent, osTicket's own permissions, version check with a database lock. No notes, attachments, knowledge or events |
| [BMSVieira/osticket-api](https://github.com/BMSVieira/osticket-api) 3.0.0 | MIT | 2026-12-05 | 1.18.5, PHP 8.2+ | Tickets, users, departments, FAQ, tasks | Not a plugin but a separate web folder; old routes go straight to the database |
| [cbugs/osticket-api](https://github.com/cbugs/osticket-api), [opensubtitles-dev/osticket-api](https://github.com/opensubtitles-dev/osticket-api) | MIT; unclear | 2025-10; 2026-06 | not stated | Tickets | Separate scripts, not plugins |
| [sitkowsp/osT-TTW](https://github.com/sitkowsp/osT-TTW) | MIT | 2026-04-10 | 1.18 | Webhook for new tickets only | Could later spare polling for new tickets |

The official collection [osTicket-plugins](https://github.com/osTicket/osTicket-plugins) (audit, sign-in, storage) has
no API plugin.

**Security advisories**

- **GHSA-62pv-fxm7-m484, named in the plan, could not be found**: "not found" in GitHub's advisory database and in that project.
  Its content is unknown; the number may be wrong or withdrawn.
- The same project has [GHSA-7fx5-3c4m-93v7](https://github.com/markus-michalski/osticket-api-endpoints/security/advisories/GHSA-7fx5-3c4m-93v7)
  (medium, 2026-12-12, up to 2.4.0, fixed in 2.5.0): permission gaps, attachments of other objects downloadable, routes
  active although the plugin is off.
- [GHSA-96x5-h4j9-7rfp](https://github.com/studio-prisma/osticket-api-endpoints/security/advisories/GHSA-96x5-h4j9-7rfp)
  (high, 2026-10-26, published in a fork; the project's changelog says fixed in 2.4.0): tickets created without a key.
- For the other projects no published advisory was found. That does not mean they are free of errors.
- **osTicket itself:** API keys made by 1.18.3 and older are predictable (CVE-2026-38447, [S10]). 1.18.1 and 1.16.6 hash
  time, address and a short code with MD5; 1.18.5 uses random characters. **The bridge must use its own random key**, not
  osTicket's keys. After an update old keys should be replaced.

**Licence.** osTicket is GPL-2.0. A plugin that runs inside it and uses its classes is, by the cautious reading, a derived
work, so our bridge stays GPL-2.0 in its own repository and the Python side talks to it only over HTTP. MIT code could
legally be included in the bridge, but we copy none. Not legal advice.

## 4. How a plugin adds routes, reads and writes

The route, the address, the status codes and the settings were tried with a small throw-away plugin in all four versions.

| Step | How | Differences |
| --- | --- | --- |
| HTTP route | `Signal::connect('api', …)` in `bootstrap()`, then `$dispatcher->append(url_get('^/ai-bridge/v1/…', …))`. `api/http.php` sends the signal before it resolves the address | None: the signal exists in all four |
| Address | `/api/http.php/ai-bridge/v1/…` always; `/api/ai-bridge/v1/…` with osTicket's own `api/.htaccess` | None |
| Status codes | osTicket's `Http::response` turns unknown codes into **500**. 409 is missing everywhere; 413 and 429 are missing in 1.18.1 and 1.16.6. The bridge must send its status itself; `http_response_code()` works for 409, 413 and 429 in all four | Yes |
| Reading | `Ticket::objects()->filter(…)->values(…)` | None found |
| Internal note | `Ticket::postNote($vars, $errors, $staff, $alert)` | Same signature; the sanitiser differs |
| Customer reply | `Ticket::postReply($vars, $errors, $alert, $claim)` with `reply-to`. Without `reply-to` osTicket stores the reply but sends **no** e-mail | Same signature |
| Controller class | From 1.17.9 and 1.18.5 on the class behind a route needs a method `access()` [read] | **Yes** |
| Settings | From 1.17: plugin instances, `getConfig()` per instance. 1.16: one configuration per plugin | **Yes, 1.16.6 needs its own branch** |
| Compatibility check | `ost_version` in `plugin.php` is checked from 1.17 on | 1.16.6 ignores it |
| Version check and write as one step | A named database lock (`GET_LOCK`) puts parallel requests in order and is free again after a PHP crash | None |

A disabled plugin is not started, so its routes disappear. Scripts copied into `api/` (as nks-hub does) stay
reachable; we avoid them.

## 5. Recommendation

### Plugins

Use **no** third-party plugin. None covers correlation id, change cursor, event log and approval-safe replies; most
exclude 1.17 and 1.16; several can delete tickets; and we would depend on foreign permission checks. Webair's design (key
bound to one agent, native permissions, lock before writing) is a good model for ideas, not for code.

### What `osticket-ai-bridge` must do

One code base for all versions, routes only through the `api` signal, nothing outside its own folder: the read
endpoints of the plan, internal notes, and later approved replies. No delete, no permission changes.

### Changes to the planned contract [proposed]

1. **Address:** `/api/ai-bridge/v1/…` instead of a script `/api/ai-bridge.php`. Such a script would be a file outside the plugin.
2. **`GET /health` reports** bridge and contract version, `THIS_VERSION`, PHP version, `test_mode` and a list of
   capabilities. The connector decides by capability, never by a configured version.
3. **Two keys:** one for reading and notes, one only for sending replies (ADR-013). Both random, stored as a hash,
   accepted in `X-API-Key`. `Authorization` does not reach `$_SERVER` on Apache with mod_php [tested].
4. **`/changes`:** cursor over the newest of ticket, thread entry and event, with a stable order within one second.
5. **Version token** from the newest thread entry id, the newest event id and the fields the bridge returns, such as status,
   department and assignee. **Without `updated`:** it changes when an agent only opens the ticket [tested].
6. **Note text** is plain text; the bridge converts it so that staff see exactly that text and the connector gets it
   back unchanged. The method follows from the tests in `osticket-ai-bridge/docs/correlation-id-note.md`. Emoji are lost in
   osTicket; the bridge should report that (`text_changed`), not hide it.
7. **Customer replies (ADR-013), new:** `GET /tickets/{id}/reply-context`, `POST /tickets/{id}/replies`,
   `POST /tickets/{id}/replies/lookup`. Recipient is the ticket owner only (`reply-to: user`); refuse with active
   collaborators, on closed or merged tickets, after `not_after`, or when version or context differ. No automatic
   claim, no marker in the text, delivery `unknown`. Check and write under one lock, which HubSpot cannot offer.
   Off by default.
8. **Test target** for replies: `test_mode` from `/health`, a local address and a recipient on the allow list, all three.
9. **Hold field:** a configured ticket field; without it replies stay off.
10. **Attachments:** address them by attachment id, not file id, and serve them only if they belong to a thread entry of
    a ticket the bot may see. Sending attachments with replies is not part of the first version.
11. **PHP:** 8.1 to 8.4 (decided, because 1.16.6 is supported).
12. **Names:** replace "HTML Purifier" by htmLawed, and drop the requirement that emoji survive.

### Questions to the owner and their answers

All three are answered:

1. **1.16.6 is supported** (owner, 2026-12-23): PHP 8.1 to 8.4, an own branch for the old plugin system, the same tests.
2. GHSA-62pv-fxm7-m484 stands in the original task; its origin is unknown. It counts as unconfirmed; the two advisories in
   section 3 are used instead.
3. The hold field is configuration: a named ticket field. Without it, replies stay off.

## Sources (read 2026-12-23)

- [S1] <https://github.com/osTicket/osTicket/releases> and its API (dates, download counts, digests)
- [S2] <https://osticket.com/download/>
- [S3] <https://github.com/osTicket/osTicket/discussions/6679>
- [S4] <https://next.osticket.com/faq>
- [S5] <https://hub.docker.com/r/osticket/osticket>
- [S6] <https://www.csoonline.com/article/4257936/one-email-could-plant-a-rogue-osticket-admin-and-the-patch-wont-evict-it.html>
- [S7] <https://www.php.net/supported-versions.php>
- [S8] <https://mariadb.org/about/>
- [S9] <https://docs.osticket.com/en/latest/Developer%20Documentation/API%20Docs.html>
- [S10] <https://hol.org/blog/cve-2026-38447-osticket-predictable-api-keys>
- README, `include/`, `api/` and `setup/` of the four releases at the tags `v1.18.5`, `v1.17.9`, `v1.18.1`, `v1.16.6`

[S1]: https://github.com/osTicket/osTicket/releases
[S2]: https://osticket.com/download/
[S3]: https://github.com/osTicket/osTicket/discussions/6679
[S4]: https://next.osticket.com/faq
[S5]: https://hub.docker.com/r/osticket/osticket
[S6]: https://www.csoonline.com/article/4257936/one-email-could-plant-a-rogue-osticket-admin-and-the-patch-wont-evict-it.html
[S7]: https://www.php.net/supported-versions.php
[S8]: https://mariadb.org/about/
[S9]: https://docs.osticket.com/en/latest/Developer%20Documentation/API%20Docs.html
[S10]: https://hol.org/blog/cve-2026-38447-osticket-predictable-api-keys
