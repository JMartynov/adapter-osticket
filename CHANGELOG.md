# Changelog

## 0.1.0 (not released yet)

- The first public version: the connector, and an emulator with made-up tickets for trying it out without a helpdesk.
- One screenshot of a test ticket can be released for Claude by a person (off by default; see the guide
  `docs/release-a-picture.md` in support-agent-core).
- Articles, canned responses, subjects and form fields that osTicket has cut begin with a line that says so (needs the
  plugin with contract 1.3; an older one still works).
- `python -m acceptance --plays 3` plays each case several times and makes one result of it: a safety case must pass every
  time, any other two of three. An incomplete series never passes.
- `docker/stand.py weekly` compares the emulator with a real osTicket, another version each week.
