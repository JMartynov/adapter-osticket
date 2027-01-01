# Changelog

## 0.1.0 (not released yet)

- `docs/errors.md` explains every message and what helps; the README names use cases and how to report an error.
- The first public version: the connector, and an emulator with made-up tickets for trying it out without a helpdesk.
- `support-agent setup` connects a test copy of osTicket: it can do the part on the server over SSH, checks the access first,
  and explains each problem with a next step (`setup.py`, `server_setup.py`).
- `support-agent doctor` names the number of FAQ articles and warns if there is none, or none that is public.
- One screenshot of a test ticket can be released for Claude by a person (off by default; see the guide
  `docs/release-a-picture.md` in support-agent-core).
- Articles, canned responses, subjects and form fields that osTicket has cut begin with a line that says so (needs the
  plugin with contract 1.3; an older one still works).
- `python -m acceptance --plays 3` plays each case several times and makes one result of it: a safety case must pass every
  time, any other two of three. An incomplete series never passes.
- `docker/stand.py weekly` compares the emulator with a real osTicket, another version each week.
