# osTicket bridge emulator

An offline stand-in for the plugin `osticket-ai-bridge`. The **same connector code** talks to it, in the same process,
without network, PHP or database server. It is written from the
[API contract](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/api-contract.md), not from osTicket's code.

It imitates both roots, all endpoints with their test endpoints, the three key kinds, the order of the checks, the
errors, the version token, the context token and how each osTicket version stores text. It sends no mail.

## Settings (`emulator:`)

| Setting | Default | Meaning |
| --- | --- | --- |
| `osticket_version` | `1.18.5` | or `1.17.9`, `1.18.1`, `1.16.6` |
| `data_file`, `knowledge_file` | – | Kept in memory, lost at the end. JSONL in the format of `generic_suite_v1.jsonl` and `generic_knowledge_v1.jsonl` |
| `data_db` | – | Instead of `data_file`, never both: SQLite file that keeps the state between runs. Several processes may use it at once: each request is one transaction, and a file that stays locked for 5 seconds is answered with `503 BUSY`. Only the start is different: if the file is locked then, the emulator ends with an error, not with 503 |
| `apply_fields`, `customer_replies`, `hold_field` | off | The bridge's own switches, as after its installation |
| `test_mode` | `true` | Test endpoints, as on a stand |
| `faults` | none | See below |

Its keys are new for every emulator and never written anywhere. A test can add a successor (`emulator.keys["reading_next"]`), as on the
bridge's settings page; the bridge's refusal of equal keys is not imitated.

## Faults

| Fault | Effect |
| --- | --- |
| `write_not_sent` | No connection for a write: it never leaves this computer |
| `write_timeout_before_commit`, `write_timeout_after_commit` | The answer to a note is lost; nothing stored, or stored |
| `html_after_commit`, `internal_error_after_commit` | PHP fails after the note was stored |
| `silent_200_no_persist` | A note is acknowledged but missing |
| `occ_version_bump` | A colleague writes just before the note |
| `reply_timeout_after_commit`, `reply_crosses` | Lost answer to a reply; a customer's message crosses it |
| `metadata_timeout_after_commit`, `metadata_silent` | The same for field changes |
| `busy`, `server_error` | 503 `BUSY`, 500 `INTERNAL_ERROR` |
| `search_busy`, `search_timeout` | A search with a text: 503 `BUSY`, 504 `SEARCH_TIMEOUT` |
| `rate_limit`, `html_answers`, `bridge_missing`, `many_related` | Permanent |
| `index_incomplete` | Permanent: osTicket is still filling its search index |
| `contract_1_0` | Permanent: an older plugin without the ticket search |
| `contract_1_2` | Permanent: an older plugin that does not say when the end of a text is missing |

The others are used up by the first request they hit. A name can be given several times.

## osTicket 1.16.6 without PHP's `intl`

As version 1.16.6 the emulator behaves like our stand, which has no PHP module `intl`. Later versions bring the code
themselves. `/health` then warns with `intl_missing`, and a letter with a separate accent (`e` + U+0301) is not joined:

- A reply with such a character, or another one that Unicode form NFC could change, is refused with `TEXT_NOT_STORABLE`.
  This also affects ordinary text in Hindi, Thai and other languages. Notes are not affected.
- A searched word with a separate accent finds nothing.

## Ticket search

`POST /tickets/search` and `/tickets/search/counts` follow contract 1.1: the same filters, order, cursor, limits, ignored
words and refusals as the plugin. The shared scenarios compare both on all four osTicket versions, word by word.

- Letters are compared as in osTicket's database: `GROSE` finds `Größe`, `lodz` does not find `łódź`. For rare letters, such as
  Georgian capitals, the emulator finds less than osTicket, never more in our measurement (letters below U+2000).
- Not imitated: with `?_method=GET` on a `POST`, osTicket 1.16.6 and 1.18.1 answer the refusal (`INVALID_REQUEST`)
  without `stored`, because osTicket changes the method before the plugin sees the request. The connector never sends it.
- Not imitated: how long a search takes and two searches at the same time. The faults stand in for them.

## Long articles, canned responses, subjects and form fields

As osTicket's database, the emulator keeps 65,535 bytes of such a text, drops the rest without an error and marks the text
(contract 1.3). The shared scenarios compare this with a real osTicket.

## ticket-sim

```bash
uv run ticket-sim all --adapter osticket --backend emulator \
  --fixtures ../support-agent-core/fixtures/generic_suite_v1.jsonl \
  --knowledge ../support-agent-core/fixtures/generic_knowledge_v1.jsonl --run-id demo
```

- Seeding, checking and cleaning use the test endpoints, on the emulator and on a live stand. Each run has its own mark;
  cleaning removes only its objects, listed in a manifest file.
- **Guard.** `--backend live` needs `--allow-live-sandbox`, an address on this computer, a test key and a bridge that
  says it is in test mode. The first three are checked before any request, test mode before the first write. That also
  holds for `run` with the manifest of an earlier day: reading works, but no note is written. The run stops with exit code 3; with `--agent core`
  each case is reported as failed instead, and the exit code is 0.
  A test system on another computer needs `allow_test_endpoint` as well; never set it for a system with real customers.
- Every endpoint is compared with a real osTicket of each version by `docker/stand.py endpoints all`; see
  [the connector's tests](osticket-connector.md#tests). A difference is corrected here. The readable words for emoji in
  notes are the plugin's own; the emulator knows only a few of them.
- The emulator's bot sees the tickets of its departments. The plugin also shows it open tickets that are assigned to it
  or its team, and referred tickets. So reading and the ticket search can find less here than in osTicket, not more.
- Not imitated: osTicket has no "deprecated" or "draft" articles, so these are not seeded. Article ids differ from the
  ids in the fixture.
