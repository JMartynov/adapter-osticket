# adapter-osticket

osTicket adapter **plugin** for the Support Agent Framework. It connects the adapter-agnostic
[`support-agent-core`](https://github.com/JMartynov/support-agent-core) to osTicket 1.16.6, 1.17 and 1.18 through the PHP plugin
[`osticket-ai-bridge`](https://github.com/JMartynov/osticket-ai-bridge), and ships a bridge **emulator** for offline
development and tests.

_Status: the connector and the emulator are built and pass the core's Conformance Suite on the emulator.
The [guided demo](docs/live-demo.md) with real Claude and
the real plugin passed on 2026-12-25 on an unmodified osTicket in Docker; [what was and was not
tested](docs/osticket-connector.md#not-proven-yet). Not used with a real helpdesk yet; replies to real customers are blocked._

osTicket 1.16.6 and 1.18.1 have known vulnerabilities ([research](docs/osticket-research.md)). We support them, but recommend an
update to 1.17.9 or 1.18.5.

**Tested systems:** Windows with Python 3.13, by hand. Checks for Linux with Python 3.11, Windows with Python 3.11 and Linux
with Python 3.15 are ready, but have not run yet.

## Quick start

> **There is no release yet.** Until then, run it from the source: [Claude with the emulator](docs/quick-start.md).

With a release: download the files of the newest [core release](https://github.com/JMartynov/support-agent-core/releases) and the `.whl` file
of this repository's [release](https://github.com/JMartynov/adapter-osticket/releases) into one new folder. Then follow the
[quick start of the core](https://github.com/JMartynov/support-agent-core#quick-start). It uses made-up tickets on your own
computer. Install only from these files: the package names are not on PyPI.

## What you can do with it

| You want to | Start here |
| --- | --- |
| Try everything without osTicket | [Claude with the emulator](docs/quick-start.md) |
| Connect a **test copy** of osTicket with one line | [Installer](https://github.com/JMartynov/support-agent-osticket-installer) |
| Connect it by hand | [Settings](docs/osticket-connector.md) and [examples](examples/claude-mcp/) |
| See it with real Claude on osTicket in Docker | [Guided demo](docs/live-demo.md) |
| Understand an error | [All errors and what helps](docs/errors.md) |

Not there? [Report it](https://github.com/JMartynov/adapter-osticket/issues/new/choose), without keys and without text of real tickets.

## What it contains

| Part | Purpose |
| --- | --- |
| **Connector** (`saf_adapter_osticket`) | Implements `TicketSystemAdapter` as an HTTP/JSON client of `osticket-ai-bridge`: allowlisted DTOs, `dept_matrix` ACL, optimistic concurrency, correlation IDs, echo suppression, streamed attachments, no blind retry of writes, `supports_customer_context=False` |
| **Bridge emulator** (`saf_adapter_osticket.emulator`) | Local stand-in for the bridge API (same endpoints and responses as [api-contract.md](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/api-contract.md)), fed from a **JSONL fixture file** or a **SQLite database**, with fault injection |
| **Sim backend** | Seed / verify / cleanup for the generic `ticket-sim` CLI (manifest of the run, fail-closed guard) |

The core has **no knowledge** of this plugin. It is found through Python entry points and selected only by configuration.

## How it plugs in

```toml
[project.entry-points."saf.adapters"]
osticket = "saf_adapter_osticket.adapter:create_adapter"

[project.entry-points."saf.sim_backends"]
osticket = "saf_adapter_osticket.emulator.sim_backend:create_sim_backend"
```

```yaml
# saf.yaml
adapter:
  plugin: osticket
  settings:
    mode: live                        # emulator | live
    bridge_url: https://helpdesk.example.test/api/ai-bridge/v1
    reading_key_env: OSTICKET_READING_KEY   # names of variables, never the keys
    action_key_env: OSTICKET_ACTION_KEY     # set only in the approver's process
```

```bash
uv run ticket-sim all --adapter osticket --backend emulator --run-id demo \
  --fixtures ../support-agent-core/fixtures/generic_suite_v1.jsonl
```

Licensing: this plugin talks to the GPL-2.0 bridge **only over HTTP/JSON** and never touches the osTicket database.

## Compliance

A release is allowed only when the core's **Conformance Suite** (CONF-01…CONF-28) passes against the emulator and
against the Docker stands with the real plugin. The guided demo has passed there; a release still needs the whole suite.
[How CI runs it and where the report is](docs/osticket-connector.md#conformance-suite-in-ci).

## Documentation

| Document | What it covers |
| --- | --- |
| [docs/osticket-connector.md](docs/osticket-connector.md) | Capabilities, settings, safety rules, what is not proven yet |
| [docs/quick-start.md](docs/quick-start.md) | Try it with Claude on the emulator, in five steps |
| [examples/claude-mcp/](examples/claude-mcp/) | `saf.yaml` and `.mcp.json` to connect Claude to your osTicket |
| [docs/emulator.md](docs/emulator.md) | Bridge emulator: settings, faults, ticket-sim |
| [docs/live-demo.md](docs/live-demo.md) | Guided demo with Claude Code on a real osTicket: `python start_demo.py` |
| [docs/acceptance.md](docs/acceptance.md) | Acceptance run on the emulator: without a model, scripted, with real Claude |
| [docs/review-form.md](docs/review-form.md) | Form with which a support colleague judges tickets and prepared replies |
| [docs/ticket-set.md](docs/ticket-set.md) | Made-up tickets for the acceptance runs: scenarios, format, limits |
| [docker/README.md](docker/README.md) | Test stands: real osTicket in Docker, smoke tests |
| [docs/osticket-research.md](docs/osticket-research.md) | Versions, API needs, existing plugins, changes needed to the bridge contract |
| [docs/osticket-workflows.md](docs/osticket-workflows.md) | Complete workflows in osTicket, the API access they need, experiments E-… |
| [Decision records](https://github.com/JMartynov/support-agent-core/blob/main/docs/adr/README.md) | Decisions for all repositories of the project; they are kept in the core |
| [docs/threats.md](docs/threats.md) | What can happen, what protects against it, which test proves it |
| [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) | How to contribute, how to report a vulnerability |
| [Adapter interface](https://github.com/JMartynov/support-agent-core/blob/main/docs/adapter-interface.md) | The contract this plugin implements |
| [ADR-012](https://github.com/JMartynov/support-agent-core/blob/main/docs/adapter-plugins.md) | Why adapters are plugins; config, compliance tests |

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
