# Install the osTicket connector

There is no release yet, so you run it from the source. That takes a few programs, two folders next to each other and one command.
[One table for all repositories](https://github.com/JMartynov/support-agent-core/blob/main/docs/installation.md) is in the core.

## 1. What you need

| Program | At least | Why | Check | Get it | Needed |
| --- | --- | --- | --- | --- | --- |
| Python | 3.11 | The connector is written in Python | `python --version` | [python.org](https://www.python.org/downloads/) | always. uv can also fetch it |
| uv | no minimum recorded; used here: 0.13.7 | Installs the exact versions of `uv.lock` | `uv --version` | [docs.astral.sh/uv](https://docs.astral.sh/uv/getting-started/installation/) | always |
| Git | no minimum recorded | Gets the source | `git --version` | [git-scm.com](https://git-scm.com/downloads) | always |
| Claude Code or Claude Desktop | no minimum recorded | Claude works on the tickets | `claude --version` | [claude.com](https://claude.com/product/claude-code) | to use it with Claude; the guided demo needs Claude Code |
| osTicket with the plugin | 1.16.6, 1.17.9, 1.18.1 or 1.18.5 | The helpdesk | *Admin Panel > Dashboard > Information* | [plugin: installation](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/installation.md) | only to connect a real osTicket. Not for the emulator |
| SSH (`ssh` and `scp`) | no minimum recorded | `support-agent setup` can install the plugin on the server | `ssh -V` | part of Windows, Linux and macOS in most cases | only for that way |

Only for the guided demo, the test stands and development:

| Program | At least | Why | Check | Get it |
| --- | --- | --- | --- | --- |
| Docker with Compose | Compose 2.24 | Real osTicket on your computer; up to 2 GB of memory for each | `docker compose version` | [docs.docker.com](https://docs.docker.com/get-started/get-docker/) |

PHP is not needed on your computer: it runs in Docker or on the osTicket server. The search for secrets in the automatic checks
(gitleaks) runs as a Docker image, too.

osTicket 1.18.1 and 1.16.6 have known security holes. Update to 1.18.5 or 1.17.9: [research](osticket-research.md).

The Python packages come with `uv sync`. The direct ones are in [`pyproject.toml`](../pyproject.toml): `saf-adapter-sdk` (from the core),
`httpx`, `pydantic` and `truststore`.

## 2. Operating systems

| System | State |
| --- | --- |
| Windows with Python 3.13 | Tested by hand |
| Linux with Python 3.11 | Tested by the automatic checks ([`ci.yml`](../.github/workflows/ci.yml)), passed on 1 January 2027, also with a real osTicket 1.18.5 |
| Windows with Python 3.11, Linux with Python 3.15 | Checks are prepared ([`other-systems.yml`](../.github/workflows/other-systems.yml)), but have not run for this repository yet |
| macOS | Not tested |

Claude Desktop does not exist for Linux. Use Claude Code there.

## 3. Accounts and keys

| You want to | You need | Who can give it |
| --- | --- | --- |
| Try it with made-up tickets | nothing | |
| Use it with Claude | An account for Claude Code or Claude Desktop | You, or the administrator of your organisation |
| Connect a **test copy** of osTicket | The plugin on the server, a bot account in osTicket, a reading key, and your address in the plugin's list | The administrator of osTicket, who needs access to the server |
| Send test replies or change tickets | The action key | The same person. It belongs to the person who approves, not to Claude |

What each key may do: [keys and their rights](configuration.md#keys-and-their-rights).

## 4. The folders

This repository uses the core from the folder next to it. The names of the folders must be exactly these:

```text
work/
  support-agent-core/     always: the MCP server, the rules, sample tickets
  adapter-osticket/       this repository
  osticket-ai-bridge/     only for the guided demo, the test stands and some tests
```

If the core is missing, `uv sync` stops with a message about the path `../support-agent-core/packages/...`.

## 5. Install

### Windows PowerShell

```powershell
mkdir C:\work; cd C:\work
git clone https://github.com/JMartynov/support-agent-core
git clone https://github.com/JMartynov/adapter-osticket
cd adapter-osticket
uv sync --frozen
uv run python -m saf_adapter_osticket.emulator --help
```

### bash (Linux, Git Bash)

```bash
mkdir -p ~/work && cd ~/work
git clone https://github.com/JMartynov/support-agent-core
git clone https://github.com/JMartynov/adapter-osticket
cd adapter-osticket
uv sync --frozen
uv run python -m saf_adapter_osticket.emulator --help
```

### What you should see

| After | Good | If not |
| --- | --- | --- |
| both `git clone` | `ls ..` shows `support-agent-core` and `adapter-osticket` | Check the address and your connection |
| `uv sync --frozen` | `Installed ... packages`, and a new folder `.venv` | [Installation problems](troubleshooting.md#installation) |
| `--help` | `usage: python -m saf_adapter_osticket.emulator ...` | The same |

`--frozen` takes exactly the versions in `uv.lock`. Next: [the quick start](quick-start.md).

For the guided demo also run `git clone https://github.com/JMartynov/osticket-ai-bridge` in `work`, then
`python start_demo.py --check` in `adapter-osticket`. It says what is missing and changes nothing.

There is also a program that connects a test copy of osTicket step by step:
[osTicket installer](https://github.com/JMartynov/support-agent-osticket-installer).

## 6. Update, go back, remove

**Update.** Close Claude, so that the MCP server stops. Update all folders, because they belong together:

```bash
git -C ../support-agent-core pull
git pull
uv sync --frozen
```

If you use osTicket itself, the plugin on the server belongs to the same version:
[update the plugin](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/installation.md).

**Go back.** Note the commits before an update (`git log -1 --oneline` in each folder). To return, run `git checkout <commit>` in each, then
`uv sync --frozen`.

**Remove.**

1. Disconnect Claude Code: `claude mcp remove support-agent-osticket-emulator`. In Claude Desktop, delete the entry from
   `claude_desktop_config.json`.
2. If you used Docker: `uv run python docker/stand.py down all --runs`. The images stay;
   [how to remove them](../docker/README.md#what-keeps-it-safe).
3. Delete the folders. This also deletes `.venv` and the demo data in `.saf-demo`.
4. Remove the plugin from osTicket and delete the variables with the keys.

**What stays:** uv keeps downloaded packages (`uv cache clean` deletes them), Claude keeps its own history of chats, and osTicket keeps the
notes that the agent wrote. If you chose other places for the database or downloaded files, delete those too:
[what is stored](https://github.com/JMartynov/support-agent-core/blob/main/docs/stored-data.md).
