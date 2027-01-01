# Documentation of the osTicket connector

New here? Start with [the installation](installation.md), then the [quick start](quick-start.md). You need no osTicket for it.

## I want to ...

| I want to ... | Page |
| --- | --- |
| install it | [Installation](installation.md) |
| try it with Claude and made-up tickets | [Quick start](quick-start.md) |
| see everything on a real osTicket in Docker | [Guided demo](live-demo.md) |
| understand what happens inside | [How it works](how-it-works.md) |
| look up a setting, or what a key may do | [Configuration](configuration.md) |
| look up a command | [Commands](cli.md) |
| solve a problem | [Troubleshooting](troubleshooting.md) |
| understand an error message | [Errors](errors.md) |
| start an osTicket for tests | [Test stands](../docker/README.md) |
| know what is not proven | [Not proven yet](osticket-connector.md#not-proven-yet) |
| report a security problem | [SECURITY.md](../SECURITY.md) |
| change the code | [CONTRIBUTING.md](../CONTRIBUTING.md) |

## All documents

| Document | Content |
| --- | --- |
| [README.md](../README.md) | Overview |
| [installation.md](installation.md) | Prerequisites, installing, updating, removing |
| [quick-start.md](quick-start.md) | First result with Claude |
| [how-it-works.md](how-it-works.md) | Parts, way of a ticket, stored data, protection |
| [configuration.md](configuration.md) | Every setting, variable and file |
| [cli.md](cli.md) | Every command and option |
| [troubleshooting.md](troubleshooting.md) | What you see, and what to do |
| [errors.md](errors.md) | Every error message of this connector |
| [osticket-connector.md](osticket-connector.md) | What it can do, safety rules, details for developers |
| [emulator.md](emulator.md) | The made-up osTicket: imitated errors, differences |
| [live-demo.md](live-demo.md) | Guided demo on a real osTicket |
| [acceptance.md](acceptance.md) | Whole cases, played without a model, with a script, with real Claude |
| [ticket-set.md](ticket-set.md) | The made-up cases |
| [review-form.md](review-form.md) | Form with which a colleague judges replies |
| [docker/README.md](../docker/README.md) | Test stands |
| [osticket-research.md](osticket-research.md) | Versions of osTicket, what it offers, known holes |
| [osticket-workflows.md](osticket-workflows.md) | How support works in osTicket, and experiments |
| [threats.md](threats.md) | What can happen, what protects, which test proves it |
| [best-practices.md](best-practices.md) | Why it is built this way |
| [evidence/](evidence/) | Stored results of measurements |
| [examples/claude-mcp/](../examples/claude-mcp/) | Files for Claude Code to copy |
| [CONTRIBUTING.md](../CONTRIBUTING.md), [SECURITY.md](../SECURITY.md), [CHANGELOG.md](../CHANGELOG.md) | Taking part, security, changes |

## The other repositories

| Repository | What it is | Start here |
| --- | --- | --- |
| [support-agent-core](https://github.com/JMartynov/support-agent-core) | The core: MCP server, rules, approval. Needed by this connector | [Documentation](https://github.com/JMartynov/support-agent-core/blob/main/docs/README.md), [commands](https://github.com/JMartynov/support-agent-core/blob/main/docs/cli.md), [settings](https://github.com/JMartynov/support-agent-core/blob/main/docs/configuration.md) |
| [osticket-ai-bridge](https://github.com/JMartynov/osticket-ai-bridge) | The plugin in osTicket. Needed for a real osTicket | [Documentation](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/README.md), [installation](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/installation.md), [settings](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/configuration.md) |
| [support-agent-osticket-installer](https://github.com/JMartynov/support-agent-osticket-installer) | Connects a test copy of osTicket step by step | [Installation](https://github.com/JMartynov/support-agent-osticket-installer/blob/main/docs/installation.md), [errors](https://github.com/JMartynov/support-agent-osticket-installer/blob/main/docs/ERRORS.md) |
| [support-agent-osticket-template](https://github.com/JMartynov/support-agent-osticket-template) | A starting point for your own settings and rules | [Documentation](https://github.com/JMartynov/support-agent-osticket-template/blob/main/docs/README.md) |
| [saf-adapter-hs](https://github.com/JMartynov/saf-adapter-hs) | The same kind of connector for HubSpot | [Documentation](https://github.com/JMartynov/saf-adapter-hs/blob/main/docs/README.md) |
| [support-agent-hubspot-installer](https://github.com/JMartynov/support-agent-hubspot-installer), [support-agent-hubspot-template](https://github.com/JMartynov/support-agent-hubspot-template) | The same two for HubSpot | Their READMEs |
