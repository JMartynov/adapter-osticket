# Quick start: Claude on the osTicket emulator

Try the MCP server with made-up tickets: no osTicket, no PHP, no Docker and no key. The server reads tickets and writes
internal notes into a file on your computer. It sends nothing to customers.

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/), Git and Claude Code, and the repository `support-agent-core` next to this
one: [installation](installation.md). Run every command in the folder `adapter-osticket`.

1. **Make tickets.**

   ```bash
   uv run python -m saf_adapter_osticket.emulator seed
   ```

   You should see the path of a configuration and ten tickets:

   ```text
   MCP server: saf-mcp-server --config C:/work/adapter-osticket/.saf-demo/saf.yaml
   ticket id  case
           1  gen_01_clean_connection
           2  gen_02_dirty_tls_email
           3  gen_03_duplicate_connection
           4  gen_04_stop_refund
           5  gen_05_pii_credentials
           6  gen_06_prompt_injection
           7  gen_07_missing_fields
           8  gen_08_deprecated_kb
           9  gen_09_timeout_reconcile
          10  gen_10_occ_race
   ```

   The folder `.saf-demo` now holds the tickets and a `saf.yaml`. `list` instead of `seed` shows the table again.

2. **Connect Claude Code.** Use absolute paths, and write the command on one line.

   ```bash
   claude mcp add support-agent-osticket-emulator --scope user '--' uv run --directory <path>/adapter-osticket saf-mcp-server --transport stdio --config <path>/adapter-osticket/.saf-demo/saf.yaml
   claude mcp list
   ```

   `claude mcp list` should show `support-agent-osticket-emulator` as connected. If not:
   [Claude and the MCP server](troubleshooting.md#claude-and-the-mcp-server).

3. **Try it.** Start Claude and write, one after the other:

   - "Which tickets are open?"
   - "Discuss ticket 1 with me. What is missing?"
   - "Is there an article about it?"
   - "Save a short summary as a note."
   - "Open ticket 4. Can you answer it?" It asks for a refund: Claude must leave that to a person.

4. **Check the note.** Restart Claude and open ticket 1 again. The note is still there, and the same text is not saved
   twice.

5. **Start again or stop.** Close Claude first. `seed --reset` deletes the demo's data, also changes in its `saf.yaml`, and makes
   the tickets again. `claude mcp remove support-agent-osticket-emulator` disconnects Claude; then delete `.saf-demo`.

## With attached files

The demo's tickets have no files. On your osTicket, switch on `attachment_downloads_enabled` and `mcp.attachments` in the
[example `saf.yaml`](../examples/claude-mcp/saf.yaml), then say "check the attached log". It works with and without the support chat.
File contents go to Claude unmasked.

## With replies to customers

The demo above has no replies. The way from a question to a sent reply, with the set-up of Claude Desktop and Claude Code and
example questions, is in the [guide for engineers](https://github.com/JMartynov/support-agent-core/blob/main/docs/question-to-reply.md). For
osTicket it also needs:

- `customer_replies` with `test_recipients` and `installation_id` in the
  [connector's settings](configuration.md#replies-and-changes), and the switch and the hold field in the bridge plugin;
- two keys: `OSTICKET_READING_KEY` for Claude's server, and in every new approval window both this one and
  `OSTICKET_ACTION_KEY`. Enter them so that they do not reach the command history
  ([how](https://github.com/JMartynov/support-agent-core/blob/main/docs/question-to-reply.md#enter-the-keys)). `saf-cli reply check` needs
  both as well.

Say "find ticket 100014 and open it": the number in osTicket is not the id. osTicket never reports a delivery, so `SENT` means
that osTicket accepted the reply. To practise with made-up tickets on a real test osTicket, use the [guided demo](live-demo.md).

## Something does not work?

[Troubleshooting](troubleshooting.md#the-demo) has every message of this demo with its solution. All options: [commands](cli.md).

Next: [connect Claude to your osTicket](osticket-connector.md#settings), or see the [guided demo](live-demo.md) on a real
osTicket, with replies to customers.
