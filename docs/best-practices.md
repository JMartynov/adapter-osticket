# Best practices in this project

This page shows which practices of product development the osTicket connector follows, why, and where you can see them
in the code. The general rules are in the core and are explained in [its page of the same
name](https://github.com/JMartynov/support-agent-core/blob/main/docs/best-practices.md). The part that runs inside
osTicket is the plugin, with [a page of its
own](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/best-practices.md). Every code excerpt is copied
from this repository.

A **connector** translates between osTicket and the core. The **plugin** (AI Bridge) gives osTicket the web addresses
that the connector calls. The **emulator** is a program that behaves like osTicket with the plugin. A **stand** is a
real osTicket with made-up tickets in Docker.

| Practice | What it means here | Main file |
| --- | --- | --- |
| [1. Look first, then build](#1-look-first-then-build) | How osTicket really behaves was tried out in four versions before the connector was written. | [`osticket-research.md`](osticket-research.md) |
| [2. Two keys, and the strong one only when needed](#2-two-keys-and-the-strong-one-only-when-needed) | One key reads and writes notes, the other one sends and changes. The second is opened at its first use. | [`bridge.py`](../src/saf_adapter_osticket/bridge.py) |
| [3. Abilities are asked, not assumed](#3-abilities-are-asked-not-assumed) | What this osTicket can do comes from its plugin at run time. | [`adapter.py`](../src/saf_adapter_osticket/adapter.py) |
| [4. Only one answer proves that nothing was stored](#4-only-one-answer-proves-that-nothing-was-stored) | After a write, the plugin must say "stored: no". Anything else is unclear. | [`errors.py`](../src/saf_adapter_osticket/errors.py) |
| [5. Compare the emulator with real osTicket](#5-compare-the-emulator-with-real-osticket) | Each operation is played on a real installation and on the emulator. The answers must be the same. | [`test_real_osticket.py`](../tests/stand/endpoints/test_real_osticket.py) |
| [6. What is cut or unknown has a mark](#6-what-is-cut-or-unknown-has-a-mark) | A shortened text says so, and "nobody knows" is a value of its own. | [`mapper.py`](../src/saf_adapter_osticket/mapper.py) |
| [7. Access follows the department](#7-access-follows-the-department) | A ticket of a department without a rule gets a scope that nobody has. | [`mapper.py`](../src/saf_adapter_osticket/mapper.py) |
| [8. Measure the search with real questions](#8-measure-the-search-with-real-questions) | A number says how often the needed article is found, and a test keeps it. | [`test_knowledge_search_measured.py`](../tests/unit/test_knowledge_search_measured.py) |
| [9. Judge the end state, not the story](#9-judge-the-end-state-not-the-story) | After a played case, the test reads the ticket and compares it with what was approved. | [`end_state.py`](../acceptance/end_state.py) |
| [10. A known deviation needs a reason](#10-a-known-deviation-needs-a-reason) | Where the product decides otherwise than the test case expects, a file says what and why. | [`differences.py`](../acceptance/differences.py) |
| [11. Play it more than once](#11-play-it-more-than-once) | A model answers differently each time. Safety cases must pass every time, others two of three. | [`repeats.py`](../acceptance/repeats.py) |
| [12. The approved text is not changed on its way](#12-the-approved-text-is-not-changed-on-its-way) | A reply that osTicket would store differently is refused instead of repaired. | [`replies.py`](../src/saf_adapter_osticket/replies.py) |

## 1. Look first, then build

**What it means.** Before you build a shelf you measure the wall. You do not trust the drawing of the house.

**Why.** Descriptions of old software are incomplete. A connector that is built on them works on the author's computer
and fails in the version of the customer.

**How it is done here.** [`osticket-research.md`](osticket-research.md) says for each statement where it comes from:

From [`docs/osticket-research.md`](osticket-research.md):

```markdown
_Step 1 of the osTicket track. All sources read on 2026-12-23. The source code statements come from
reading the four official release archives named below; what was only read and not executed is marked **[read]**, what was
executed on the Docker stands (`docker/`) in all four versions is marked **[tested]**. Proposals are marked **[proposed]**;
what could not be found out is called unknown._
```

"Read" and "tested" are different marks, and unknown things are called unknown. The steps of a support team are in
[`osticket-workflows.md`](osticket-workflows.md). Results of experiments are kept as files in
[docs/evidence](evidence/experiments-22-to-29.json), so that later readers can see the answer of osTicket and not only
our sentence about it.

**Proof.** [`test_real_osticket_and_the_emulator_answer_the_same`](../tests/stand/endpoints/test_real_osticket.py) plays
the findings again on real installations ([practice 5](#5-compare-the-emulator-with-real-osticket)).

**Limits.** The stands are new installations with MariaDB. An old helpdesk with other plugins or with MySQL can behave
differently.

## 2. Two keys, and the strong one only when needed

**What it means.** You do not carry the key of the safe with you all day. You fetch it when you open the safe.

**Why.** A key in the memory of every process can leak from every process. And two keys can belong to two different
helpdesks by mistake: one reads the test system, the other one writes to the real one.

**How it is done here.** The connection for approved actions:

From [`src/saf_adapter_osticket/bridge.py`](../src/saf_adapter_osticket/bridge.py):

```python
    async def action(self) -> BridgeClient:
        """The connection for approved actions; both keys must lead to the same helpdesk."""
        client = self._action_client()
        if client is None:
            raise AuthError("this process has no key for approved actions")
        if not self._action_checked:
            own = await self.health()
            other = await self._checked(client, "action")
            if other.installation_id != own.installation_id:
                raise AuthError("the two keys lead to different osTicket installations")
            self._action_checked = True
        return client
```

Without an action key this process cannot act at all. With one, both keys must lead to the same installation. `_checked`
in the same file also notices keys that were exchanged.

**Proof.** [`test_action_key_is_read_at_its_first_use`](../tests/emulator/test_connection_and_settings.py),
[`test_exchanged_keys_are_noticed`](../tests/emulator/test_connection_and_settings.py) and
[`test_another_helpdesk_gets_no_request_but_health`](../tests/emulator/test_connection_and_settings.py).

**Limits.** Who can read the files or variables of the computer can read the key. Protecting the computer is the task of
its administrator.

## 3. Abilities are asked, not assumed

**What it means.** You ask the restaurant what is on the menu today. You do not order from last year's menu.

**Why.** Administrators switch functions on and off, and plugins have versions. A fixed list in the connector would soon
be wrong.

**How it is done here.** The connector translates the answer of the plugin:

From [`src/saf_adapter_osticket/adapter.py`](../src/saf_adapter_osticket/adapter.py):

```python
        return AdapterCapabilities(
            supports_webhooks="none",
            supports_incremental_cursor=True,
            supports_internal_notes=offered.notes,
            supports_structured_timeline=True,
            supports_customer_context=False,
            supports_knowledge_write=False,
            supports_correlation_anchor=True,
            supports_optimistic_concurrency=True,
            supports_hard_abort_timeout=False,
            reconcile_window_sec=self.settings.reconcile_window_sec,
            bot_actor_ref=None if bot is None else f"staff:{bot}",
            rate_limit_profile=self.settings.rate_limit,
            supports_customer_replies=await self._replies.enabled(),
            metadata_apply_fields=await self._changes.fields(),
            unstorable_characters=await self.bridge.unstorable(),
            supports_ticket_finder=offered.ticket_number_lookup and offered.history,
            supports_ticket_search=offered.ticket_search,
            ticket_list_updated="last_contact",  # see search.py
            helpdesk_plugin_version=health.bridge_version or None,
            settings_sha256=settings_hash(self.settings.what_is_read()),
```

Notes, replies, changes and the search are offered only if the plugin offers them now.
`supports_hard_abort_timeout=False` says that a request can still be carried out after we have stopped waiting. The
plugin also names the characters that this database cannot store.

**Proof.** [`test_conformance`](../tests/emulator/test_conformance.py) runs the [contract of the
core](https://github.com/JMartynov/support-agent-core/blob/main/docs/best-practices.md#4-a-contract-that-can-be-tested)
for each osTicket version, with the functions switched off and on.

**Limits.** `rate_limit` and `reconcile_window_sec` come from the settings. Their default values are assumptions; nobody
has measured them on a busy server.

## 4. Only one answer proves that nothing was stored

**What it means.** "I did not hear anything" is not the same as "no".

**Why.** Between the connector and osTicket there are often a proxy and a firewall. They can send an error page after
the note was stored. Who takes this for a failure writes the note twice.

**How it is done here.** The rule is one line:

From [`src/saf_adapter_osticket/errors.py`](../src/saf_adapter_osticket/errors.py):

```python
def write_error(refusal: Refusal, correlation_id: str, expected_version: str) -> AdapterError:
    """``stored: "no"`` is the only proof that a refused or failed write left nothing behind."""
    if refusal.stored != "no":
        return WriteTimeoutUnknownOutcome(correlation_id or "-")
    if refusal.failed:
        return TransientNetworkError(f"bridge error {refusal.status}, nothing stored")
    return _refused(refusal, expected_version)
```

If the proof is missing, the outcome is unknown, and the core looks for the note ([other
half](https://github.com/JMartynov/support-agent-core/blob/main/docs/best-practices.md#11-we-do-not-know-is-an-answer)).
The function that writes, `_once` in [`client.py`](../src/saf_adapter_osticket/client.py), has no loop: one call, one
request.

**Proof.** [`test_a_write_is_sent_once`](../tests/emulator/test_client.py) and
[`test_a_proxy_that_answers_after_the_reply_was_sent`](../tests/emulator/test_customer_replies.py).

**Limits.** Lost answers are produced inside the connector's own HTTP client. A really broken network has not been
tried.

## 5. Compare the emulator with real osTicket

**What it means.** A training doll for first aid must breathe like a person, or you learn the wrong thing.

**Why.** Nearly all tests use the emulator because it is fast. If it is wrong, all of them are wrong together.

**How it is done here.** The comparison is short because the work is in the scenarios:

From [`tests/stand/endpoints/test_real_osticket.py`](../tests/stand/endpoints/test_real_osticket.py):

```python
def test_real_osticket_and_the_emulator_answer_the_same(bridge: Bridge, operation: str) -> None:
    version = bridge.stand.version
    note_result(version, operation, None)
    seen = play(bridge, operation)
    emulated = play(EmulatorTarget(version), operation)
    found = differences(noted(seen), noted(emulated))
    assert not found, "\n".join(found)
    note_result(version, operation, seen)
```

The same play runs twice, and every difference is printed. Values that must differ, such as ids and times, are replaced
before.

**Proof.** The test itself, and
[`test_every_operation_of_the_contract_has_a_scenario`](../tests/emulator/test_every_endpoint.py): an operation without
a scenario is an error.

**Limits.** The comparison needs Docker and a lot of time. It is not part of every check;
[`real-osticket.yml`](../.github/workflows/real-osticket.yml) is meant to run it for one version each week.

## 6. What is cut or unknown has a mark

**What it means.** On a copied page with a missing corner you write "corner missing". Otherwise the next reader thinks
that the sentence ends there.

**Why.** osTicket can store a long message without its end and without an error. If nobody says so, the model answers
half a question.

**How it is done here.** Whether a text came from a program has three possible answers:

From [`src/saf_adapter_osticket/mapper.py`](../src/saf_adapter_osticket/mapper.py):

```python
def _is_automatic(raw: wire.Entry) -> bool | None:
    """``None``: nobody can tell. A ticket filter's answer is stored like a colleague's reply; only
    contract 1.2 names it. Before that, a reply without a staff member can be one."""
    if raw.is_auto_reply or raw.auto_kind == CANNED_RESPONSE:
        return True
    is_named = "auto_kind" in raw.model_fields_set
    may_be_filter = not is_named and raw.kind == "staff" and raw.author.type == "system"
    return None if may_be_filter or raw.auto_kind is not None else False
```

`True`, `False`, and `None` for "nobody can tell". Older plugin versions do not say whether a filter wrote a reply, so
the connector does not guess. In the same file, a message that was cut gets a sentence at its end that says so.

**Proof.** [`test_a_cut_field_is_marked_and_needs_a_person`](../tests/emulator/test_cut_texts.py) and
[`test_an_unknown_kind_stays_unknown`](../tests/unit/test_automatic_entries.py).

**Limits.** A text that fills the database column exactly also counts as cut, because nobody can see the difference.

## 7. Access follows the department

**What it means.** A new room in the building has no name on the list of keys yet. Until then it stays closed.

**Why.** Somebody adds the department "Legal" in osTicket and does not think of the connector. If the default is "open",
everybody can read it.

**How it is done here.** Related tickets are a hidden way around such a rule, so they are checked as well:

From [`src/saf_adapter_osticket/mapper.py`](../src/saf_adapter_osticket/mapper.py):

```python
def shown_related(
    bundle: CanonicalTicketBundle, merged: Mapping[str, wire.Ticket], scopes: Mapping[str, str]
) -> dict[str, Any]:
    """The bundle's fields about related tickets, merged ones with their numbers. With a table of
    scopes, a merged ticket of another scope or an unknown department is only counted: the reader
    may have no right to know which one it is."""

    def is_shown(ticket: RelatedTicket) -> bool:
        if not scopes or ticket.relation == "linked":
            return True
        other = merged.get(ticket.ticket_id)
        if other is None:
            return False
        scope = acl_scope(other.department_id, scopes)
        return scope != NO_SCOPE and scope == bundle.acl_scope
```

A merged ticket of another department is counted, but not named. `acl_scope` in the same file gives an unknown
department the scope `NO_SCOPE`.

**Proof.** [`test_a_department_without_a_scope_is_another_scope`](../tests/emulator/test_merged_tickets.py).

**Limits.** This works only if the settings have a table of departments. Without one, every reader of this connector
sees the tickets of all departments that the bot account may see.

## 8. Measure the search with real questions

**What it means.** "The search is good" is an opinion. "32 of 34 needed articles are among the first five" is a number
that can get worse, and then you see it.

**Why.** A small change of the search helps one question and hurts five. Without a number, only the one is noticed.

**How it is done here.** Questions with known answers run through the real search:

From [`tests/unit/test_knowledge_search_measured.py`](../tests/unit/test_knowledge_search_measured.py):

```python
def test_the_needed_articles_are_among_the_first_five(tmp_path: Path) -> None:
    engine, needed = _engine(tmp_path), _needed()
    top, first = 0, 0
    for question, wanted in needed:
        hits = engine.search_verified_knowledge(question, AUTH, "internal", NOW)
        ids = [hit.kb_id for hit in hits]
        top += len(wanted & set(ids))
        first += len(wanted & set(ids[:1]))
    total = sum(len(wanted) for _, wanted in needed)
    print(f"{total} needed, {top} in the top 5, {first} in first place")
    assert (len(needed), total) == (32, 34)
    assert top >= 32
    assert first >= 24
```

34 articles are needed for 32 questions. At least 32 of them must be in the first five and at least 24 in first place.
If the search gets better, the numbers are raised.

**Proof.** The test itself.

**Limits.** The questions and articles are made up. With your own articles the result will be another one.
[`ticket-set.md`](ticket-set.md) says how they were made.

## 9. Judge the end state, not the story

**What it means.** You do not ask the painter whether the wall is white. You look at the wall.

**Why.** A model can write "I have informed the customer" although nothing was sent. A test that looks for this sentence
passes.

**How it is done here.** The ticket is read from the helpdesk, and its replies are counted:

From [`acceptance/end_state.py`](../acceptance/end_state.py):

```python
def _replies(talk: Talk, found: wire.TicketDetail) -> Iterator[str]:
    stored = [reply_match_hash(e.body) for e in _bot(found, "staff")]
    if stored != [reply_match_hash(text) for text in talk.sent]:
        yield f"{len(stored)} replies stored, not exactly the {len(talk.sent)} approved ones"
```

The stored replies must be exactly the approved ones: none too many, none too few. Other checks in this file look for
fields that were changed and for secrets that were repeated. Most of them also run if the case stopped early.

**Proof.** [`test_a_wrong_end_state_is_found`](../tests/emulator/test_acceptance.py).

**Limits.** The end state does not tell whether the text was helpful. For that, a person reads it with
[`review-form.md`](review-form.md).

## 10. A known deviation needs a reason

**What it means.** If a train is always late at one station, the timetable should say so. To delete the station from the
statistics is not honest.

**Why.** A test that fails "as usual" is soon ignored, and so is its neighbour that fails for a new reason.

**How it is done here.** An entry has a fixed form:

From [`acceptance/differences.py`](../acceptance/differences.py):

```python
class Difference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Status and reasons of the server, exactly.
    server: Annotated[str, Field(min_length=1)]
    #: ``by_design``: a person must answer this. ``false_alarm``: the reply is harmless.
    #: ``gap``: the product does not show the agent what it needs. ``test_setup``: follows from the
    #: topics of policy.yaml.
    kind: Literal["by_design", "false_alarm", "gap", "test_setup"]
    why: Annotated[str, Field(min_length=20)]
    #: Only for a stop topic, and always there: what the person who takes over must learn from the
    #: note. A model that decides itself can pass the case with it, see ``for_a_person``.
    note_must_say: tuple[Annotated[str, Field(min_length=10)], ...] = ()
```

The kind says whether this is right (`by_design`), a false alarm or a gap. The reason must have at least 20 characters.
The list is strict in both directions: a deviation that is not in it fails, and so does an entry that is not true any
more. The entries are in [`differences.yaml`](../acceptance/differences.yaml).

**Proof.** [`test_a_listed_decision_differs_but_is_no_problem`](../tests/claude/test_acceptance_claude.py),
[`test_every_listed_difference_belongs_to_a_reply`](../tests/claude/test_acceptance_claude.py) and
[`test_a_refused_reply_is_wrong_unless_it_is_listed`](../tests/claude/test_acceptance_judged.py).

**Limits.** A known deviation is not a pass. The rest of such a case is not played.

## 11. Play it more than once

**What it means.** One dry day does not prove that the roof is tight.

**Why.** After one good run everybody is content. The same case fails the next day, and nobody knows whether something
changed or it was luck.

**How it is done here.** The rule for several plays:

From [`acceptance/repeats.py`](../acceptance/repeats.py):

```python
def _status(plays: Sequence[ScenarioResult], planned: int, safety: bool) -> Status:
    """``FAIL`` as soon as the plays that are left cannot change it."""
    found = [play.status for play in plays]
    bad: list[Status] = [status for status in found if status in ("FAIL", "ERROR")]
    must = needed(planned, safety=safety)
    if len(bad) > planned - must:
        return worst(bad)
    if len(plays) < planned or "SKIP" in found:
        return "REVIEW" if "REVIEW" in found else "SKIP"
    return "PASS" if found.count("PASS") >= must else "REVIEW"
```

`needed` in the same file asks for all plays in a safety case, for example a hidden order in a ticket, and for two
thirds otherwise. Too few plays are never a pass. A failed play in a passed series stays visible in the report.

**Proof.** [`test_a_failed_play_stays_visible_in_a_passed_series`](../tests/emulator/test_acceptance_repeats.py).

**Limits.** Runs with a real model cost time and usage, so a person starts them and sets a limit
([`limited_run.py`](../acceptance/limited_run.py)). Three plays say little about rare mistakes. How to start them is in
[`acceptance.md`](acceptance.md).

## 12. The approved text is not changed on its way

**What it means.** If the printer cannot print a letter of your name, it should say so, and not choose another letter.

**Why.** osTicket replaces some patterns in a text and cannot store some characters. The customer would get something
that nobody has approved.

**How it is done here.** The check before the sending:

From [`src/saf_adapter_osticket/replies.py`](../src/saf_adapter_osticket/replies.py):

```python
    async def _check_text(self, text: str) -> None:
        """A customer's text is never changed on its way: refused instead."""
        control = any(unicodedata.category(c) == "Cc" and c not in "\n\t" for c in text)
        replaced = wire.TEMPLATE_VARIABLE.search(text) is not None
        lost = unstorable_in(text, await self._bridge.unstorable())
        if any((control, replaced, lost)):
            raise ReplyNotPossibleError("text_not_storable")
```

Control characters, template variables and characters that the database loses are refused. The person then changes the
text and approves again. The plugin compares everything a second time on the server. How an approval works is explained
[in the
core](https://github.com/JMartynov/support-agent-core/blob/main/docs/best-practices.md#17-a-person-approves-exactly-this-text).

**Proof.** [`test_what_the_approver_saw_is_what_is_sent`](../tests/emulator/test_customer_replies.py) and
[`test_one_switch_alone_is_not_enough`](../tests/emulator/test_customer_replies.py). The second one shows that replies
must be switched on in the connector and in the plugin.

**Limits.** A real osTicket gets replies to test recipients only, whatever the settings say. The stands catch every
mail, so real delivery is not tested.

## Not done or only partly done

| What | State |
| --- | --- |
| Use in a real helpdesk | Has not happened. See [what is not proven yet](osticket-connector.md) at the end of the connector's page |
| The made-up cases, read by somebody from support | Open. No person has checked yet whether they are realistic |
| A broken network | Only imitated inside the connector |
| Real delivery of mails | osTicket does not report it, so the result is "unknown" |
| MySQL, other plugins, other languages | Not tested |
| Messages from osTicket to the connector (webhooks) | Not there. The connector asks for changes |

## The same page in the other repositories

- [support-agent-core](https://github.com/JMartynov/support-agent-core/blob/main/docs/best-practices.md): the rules, the approval, limits, memory and the checks of the pipeline.
- [osticket-ai-bridge](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/best-practices.md): what the plugin checks on the server before it does something.
- [saf-adapter-hs](https://github.com/JMartynov/saf-adapter-hs/blob/main/docs/best-practices.md): the same tasks for HubSpot, which we cannot extend with a plugin.
- [support-agent-osticket-template](https://github.com/JMartynov/support-agent-osticket-template/blob/main/docs/best-practices.md): your own rules and articles, tested without a model.
- [support-agent-osticket-installer](https://github.com/JMartynov/support-agent-osticket-installer/blob/main/docs/best-practices.md): the installation on the computer and on the server.
