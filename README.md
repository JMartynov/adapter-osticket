# adapter-osticket

[![tests](https://github.com/JMartynov/adapter-osticket/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/JMartynov/adapter-osticket/actions/workflows/ci.yml) [![licence: MIT](https://img.shields.io/badge/licence-MIT-blue)](LICENSE) [![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue)](docs/installation.md)

osTicket connector, a **plugin** for the Support Agent Framework: with it, Claude reads osTicket tickets and writes internal notes through
[`support-agent-core`](https://github.com/JMartynov/support-agent-core) and the PHP plugin
[`osticket-ai-bridge`](https://github.com/JMartynov/osticket-ai-bridge). It brings an **emulator**, a made-up osTicket on your computer, so
you can try everything without a server.

_Status: tested with the emulator and, in Docker, with the real plugin on an unmodified osTicket 1.16.6, 1.17.9, 1.18.1 and 1.18.5. The
[guided demo](docs/live-demo.md) with real Claude passed on 2026-12-25 with the 12 scenes of that day; [what was not tested](docs/osticket-connector.md#not-proven-yet).
Not used with a real helpdesk yet; replies to real customers are blocked. There is no release yet: run it from the source._

## Which problem do you have?

| Problem | How this helps | Start here |
| --- | --- | --- |
| A new ticket is long and unclear | Claude reads it, says what is missing and looks for an article | [Quick start](docs/quick-start.md) |
| The next colleague has to read everything again | Claude writes an internal note with the facts, once and never twice | [How a note is written](docs/how-it-works.md#writing-a-note-step-by-step) |
| You cannot find a ticket, or do not know what to take next | Lists, numbers and search in words: "Which tickets wait longest?" | [Ticket search](docs/osticket-connector.md#ticket-search) |
| You are afraid that an AI writes to customers | It cannot. A person approves each reply in another program, with another key | [Who sees what](docs/osticket-connector.md#customer-replies-who-sees-what) |
| You do not want to change osTicket's code | The plugin only adds a folder; the connector talks to it over HTTP | [How it works](docs/how-it-works.md) |
| You want to see it before you install anything on a server | Emulator, or a real osTicket in Docker | `python start_demo.py` |
| You need an osTicket for tests | One command starts it, one removes it | [Test stands](docker/README.md) |

## Quick start

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/), Git and Claude Code. No osTicket, no PHP, no Docker.
[All prerequisites and the same for PowerShell](docs/installation.md).

```bash
git clone https://github.com/JMartynov/support-agent-core
git clone https://github.com/JMartynov/adapter-osticket
cd adapter-osticket
uv sync --frozen
uv run python -m saf_adapter_osticket.emulator seed
```

The last command shows ten made-up tickets. Then [connect Claude](docs/quick-start.md) and write: "Discuss ticket 1 with me. What is
missing?"

## Most used commands

| You want to | Command |
| --- | --- |
| see the made-up tickets again | `uv run python -m saf_adapter_osticket.emulator list` |
| start again with fresh ones | `uv run python -m saf_adapter_osticket.emulator seed --reset` |
| play a whole run and clean up | `uv run ticket-sim all --adapter osticket --backend emulator --fixtures ../support-agent-core/fixtures/generic_suite_v1.jsonl` |
| see the guided demo (Docker) | `python start_demo.py` |
| start an osTicket for tests (Docker) | `uv run python docker/stand.py up 1.18.5` |
| connect a test copy of osTicket step by step | `uv run support-agent setup` |

Every command and option: [commands](docs/cli.md). To connect your osTicket by hand, copy
[the example](examples/claude-mcp/saf.yaml). The part for this connector:

```yaml
adapter:
  plugin: osticket
  settings:
    mode: live                              # emulator | live
    bridge_url: https://helpdesk.example.test/api/ai-bridge/v1
    reading_key_env: OSTICKET_READING_KEY   # names of variables, never the keys
    action_key_env: OSTICKET_ACTION_KEY     # set only in the window of the person who approves
```

Every setting: [configuration](docs/configuration.md).

## Something does not work

| You see | Do this |
| --- | --- |
| `uv sync` names a path with `../support-agent-core` | Clone the core next to this folder, with exactly this name |
| Claude does not show the server as connected | Run the command of the server by hand in a terminal; it says why. Use absolute paths |
| `FORBIDDEN_IP` | Your computer is not in the plugin's list of addresses. Add it in osTicket |
| `UNAUTHORIZED` | The key is wrong or was replaced: [keys](docs/configuration.md#keys-and-their-rights) |
| A page of osTicket instead of an answer | The plugin is missing, or the address needs `/api/http.php/ai-bridge/v1` |
| Almost every ticket goes to a person | Name your form fields in the plugin: [why](docs/osticket-connector.md#tickets-that-cannot-be-read-completely) |

More: [troubleshooting](docs/troubleshooting.md) and [all error messages](docs/errors.md). Not there?
[Report it](https://github.com/JMartynov/adapter-osticket/issues/new/choose), without keys and without text of real tickets.

## Documentation

| Page | Content |
| --- | --- |
| [Index](docs/README.md) | All documents |
| [Installation](docs/installation.md), [quick start](docs/quick-start.md), [guided demo](docs/live-demo.md) | The first hour |
| [How it works](docs/how-it-works.md) | Parts, way of a ticket, what protects what |
| [Why it is built this way](docs/best-practices.md) | Practices behind the code |
| [Configuration](docs/configuration.md), [commands](docs/cli.md) | To look things up |
| [Connector](docs/osticket-connector.md), [emulator](docs/emulator.md), [acceptance](docs/acceptance.md) | For developers |

## Related repositories

| Repository | Why it matters here |
| --- | --- |
| [support-agent-core](https://github.com/JMartynov/support-agent-core) | Needed: MCP server, rules and approval ([commands](https://github.com/JMartynov/support-agent-core/blob/main/docs/cli.md)) |
| [osticket-ai-bridge](https://github.com/JMartynov/osticket-ai-bridge) | The plugin in osTicket ([installation](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/installation.md)). GPL-2.0; this connector talks to it only over HTTP and JSON |
| [support-agent-osticket-installer](https://github.com/JMartynov/support-agent-osticket-installer) | Connects a test copy of osTicket step by step |
| [support-agent-osticket-template](https://github.com/JMartynov/support-agent-osticket-template) | Starting point for your own rules and settings |
| [saf-adapter-hs](https://github.com/JMartynov/saf-adapter-hs) | The same for HubSpot |

## Tested systems and compliance

Windows with Python 3.13 by hand. The automatic checks on Linux with Python 3.11 passed on 1 January 2027. macOS is not tested.
[More](docs/installation.md#2-operating-systems). osTicket 1.16.6 and 1.18.1 have known vulnerabilities
([research](docs/osticket-research.md)): we support them, but recommend an update to 1.17.9 or 1.18.5.

A release is allowed only when the **Conformance Suite** of the core (CONF-01…CONF-31) passes against the emulator and against the Docker
stands with the real plugin: [how it works](docs/osticket-connector.md#conformance-suite-in-ci).

## Security and privacy

- Use a **test copy** of osTicket. What Claude reads goes to your AI provider; recognised personal data is masked first. Contents of
  attached files are not masked; reading them is off at first.
- The key for replies and changes never belongs to the program that Claude uses.
- [Threats and protection](docs/threats.md),
  [what is stored](https://github.com/JMartynov/support-agent-core/blob/main/docs/stored-data.md), [report a vulnerability](SECURITY.md).
  Taking part: [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

MIT, like the core. See [LICENSE](LICENSE).

## Names and disclaimer

osTicket is a trademark of Enhancesoft; HubSpot is a trademark of HubSpot, Inc. Other names belong to their owners. They are
used only to say what this software works with. This is an independent project: it is not authorized, endorsed or sponsored
by these companies, nor affiliated with them.

This software is given away free of charge, as is and without warranty. The [licence](LICENSE) applies; this text does not limit
the rights that it grants. No support, updates or availability are promised.

The software is made for work with AI. Results can be wrong, incomplete or unsafe and need review by a person before use. It
is not designed for emergencies or for medical, legal, financial or other high-risk decisions. You choose which data goes to an
AI provider.
You are responsible for data protection, your accounts and the terms of the connected services.

Anyone may use, change and share it under the MIT licence, privately or in a company.
