# Guided demo on a real osTicket

A real, unmodified osTicket 1.18.5 with our plugin, in Docker on your computer. The made-up customers write, Claude Code
works on the tickets through the MCP server, and you approve the replies. At the end everything is removed.

Needs: Python 3.11 or newer, uv, Docker, Claude Code with a subscription, and the repository `osticket-ai-bridge` beside this
one. No mail leaves the computer: a mail catcher shows what customers would get.

## Start

```powershell
python start_demo.py
```

1. **Choose the tickets.** Press Enter for the guided tour. `o` shows other tickets, to practise or to test:
   there the steps are the same for each ticket.
2. **Connect Claude.** Press Enter: Claude Code opens in a new window. If it asks, trust the folder and allow the
   server `saf`. To use an IDE or the app instead, type `i`; the program names the folder to open.
3. **Go on with Enter.** Each step says what to do and what you should see. The question for Claude is already copied:
   paste it into Claude. Links lead to the place where you can check each action: the ticket in
   osTicket, and the mail catcher with the mails to customers.

Enter always does the next sensible thing. `m` opens the menu: choose a scene, read waiting replies, write a message of
your own, send all tickets of the set at once, open the help desk, open Claude again. `q` ends the demo and cleans up.

Another osTicket: set the environment variable `OSTICKET_DEMO_VERSION` to `1.18.1`, `1.17.9` or `1.16.6` first.

Smoke tests run first. If one fails, the program says why and changes nothing.

In the demo's folder Claude has no shell, no files and no web, and a hook refuses the tools of your other MCP servers.
Claude can only prepare a reply. You approve it in the program's window with a passphrase that you choose at the first
approval. It is only for this demo and is deleted with it.

## The tickets

| `--tickets` | What it holds |
| --- | --- |
| `tour` (default) | 13 scenes, every feature once |
| `it_helpdesk` | IT help desk, 8 cases |
| `web_hosting` | Web hosting, 7 |
| `licences_billing` | Licences and invoices, 7 |
| `online_orders` | Online shop, 3 |
| `education` | School and university, 3 |
| `public_service` | City administration, 5 |
| `facility` | Building and rooms, 5 |
| `all` | All 38 cases with 45 tickets of the [ticket set](ticket-set.md) |
| a path | Your own file: `.json`, `.jsonl`, `.yaml` or `.csv` with `subject` and `body`. Made-up texts only |

In the tour each scene shows something new. In the other sets each ticket is one scene: Claude investigates it,
prepares the reply or hands it over, you decide, and the customer answers. Three scenes look at all tickets together:
overview, waiting times, digest. Cases that are held out for measuring are never shown.

With your own file: the program prepares a reply only for topics that its rules know. For other questions Claude hands
the ticket over with a note, and shows a draft in the chat if you ask.

## Control it by script

| Command | What it does |
| --- | --- |
| `python start_demo.py --list` | Shows the sets and the names of their scenes |
| `python start_demo.py --tickets <set>` | Starts the demo with this set, without the question |
| `python start_demo.py --load --tickets all` | Sends every ticket, reads each through the MCP server, cleans up. No Claude |
| `python start_demo.py --acceptance --tickets <set>` | Plays the set with a real Claude and a judge |
| `--limit <n>`, `--scene <id>` | Only the first tickets of the set, or only this scene |

## What the tour shows

The first three scenes show an engineer's usual work: a new ticket, triage, then what triage recommends (reply with the
solution, ask the customer, or hand over to second level).

| Scene | What is new in it |
| --- | --- |
| `solve` | The usual way. `/ticket-triage` recommends to check the attached log and asks first; then the file, a search in it, the answer from an article, approve and send, ask for the state, write a note |
| `corrected` | Triage recommends to ask the customer and lists what is missing; reject a reply and get a better one |
| `triage` | Everything is known, but no article helps: triage recommends the second level. Form fields, groups and priorities by name, workflow `ticket-l1-l2-handoff` |
| `find` | Count tickets by status, list, filter by date and owner, find one by its description |
| `comments` | Whole history of a ticket, find a colleague's comment, when it is due |
| `twice` | Other tickets of a customer, probable duplicate, merged tickets, number of people who get a reply |
| `draft` | Find an article although the customer uses other words; workflow `ticket-reply-draft`: a draft as an internal note. Then a correction: no article knows the answer, you tell it, Claude shows a draft article and stores it after your yes; you approve it with your passphrase, and Claude finds it |
| `refund` | Stop topic: no reply, hand-over to a person |
| `hidden` | The command `/mcp__saf__discuss_ticket`; a message with orders for the AI: reported, not followed. Then a note on another ticket: refused, because the chat writes only on the open ticket |
| `outdated` | The customer writes while a reply waits: the old reply is not sent. Then the hand-over to a colleague as a note |
| `stops` | A ticket on hold, and the emergency switch for everybody |
| `team` | Workflows `ticket-sla-audit` and `ticket-weekly-digest`, shift summary. Then an automatic run needs a person (made up): the program stores the case and writes one internal note, and you close the case. At the end the program itself says which tickets need a person, who may approve what, and how many approvals there were |
| `picture` | A made-up screenshot: refused at first, then released by a person in the second window, and read by Claude |

Each feature is shown once; a test fails if two scenes show the same one, or if there are more than 13 scenes.
`python start_demo.py --list` names every feature.

## Test it without a person

```powershell
python start_demo.py --acceptance
```

The same scenes run with a real Claude session (your subscription, never paid usage) on the live helpdesk. For each
scene the program checks what the helpdesk and the store of the replies really hold. A second Claude without tools
then judges the conversation. `PASS`: all of that is right. `REVIEW`: a reply holds wording that only a person may
approve (exit code 3). `FAIL`: anything else. No script can approve an article, so
the scene `draft` ends with the stored draft. The run stops at once if a session is not covered by the subscription.

`python start_demo.py --checked` tells without a model and without Docker whether the present skills, tool texts and rules
have passed as a whole tour: otherwise it says "NOT CHECKED WITH A REAL MODEL" and ends with code 1. It reads the
`.run.json` files that the acceptance test writes next to its reports on this computer.

The report is in `state/acceptance/`. For each scene it lists every action with its time, what was checked in the
helpdesk, and the addresses. The same addresses are printed during the run: open them to watch. After the clean-up the
tickets are gone, so then only the report shows them. Only one demo or test of a helpdesk can run at a time.

`--scene <id>` plays one scene (repeat it for several; a scene that uses a ticket of an earlier one needs that one,
too). `--check` runs only the smoke tests. `--cleanup` removes what an interrupted demo has left; the next start does
that by itself, too.

## Keep it complete

A new tool or workflow of the product needs a scene in the tour in the same change (skill `dev-ticket-runner`).
`tests/unit/test_live_demo.py` fails while one is missing. Scenes that every helpdesk can show are in
`saf_testkit/guided/common.py` of support-agent-core, the others in `live_demo/scenes.py`.

## What it does not show

- The automatic run without a chat: it calls a model through an API, and paid model calls are not allowed here.
- Changes to a ticket (status, assignment): they are switched off in the product. The hand-over scene shows the plan.
- Search in comments over all tickets: osTicket's search covers messages and replies, not internal notes.
- The filters "my tickets", owner and status, and reading a file inside a ZIP: the product can do it, the tour does not show it.
