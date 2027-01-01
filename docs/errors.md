# When osTicket and the program do not understand each other

Only errors of the connection to osTicket. Errors of Claude and the MCP server:
[guide of the core](https://github.com/JMartynov/support-agent-core/blob/main/docs/errors.md). Errors on the server:
[errors of the plugin](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/errors.md). You do not know the message, only what
goes wrong? [Troubleshooting](troubleshooting.md). Set up with `support-agent setup`? Then `support-agent doctor --fix` finds and solves
most of this.

**First check:** open `https://<your osTicket>/api/ai-bridge/v1/health` in a browser. Without a key it has to refuse you. Any answer in JSON
proves that the plugin is there. A page of osTicket or of the web server means that it is not reached.

## The plugin refuses the program

The message is `the bridge refused the request (…)`. The word in brackets says why:

| Word | Why | What helps |
| --- | --- | --- |
| `UNAUTHORIZED` | The key is wrong or was replaced | Make a new pair, and check the variable in `reading_key_env` |
| `FORBIDDEN_IP` | Your computer is not in the list of the plugin. Typical after a change of network or VPN | Add the address in the settings of the plugin. An empty list means nobody |
| `HTTPS_REQUIRED` | The address starts with `http://`, or osTicket does not know its proxy | Use `https://`. Behind a proxy set `TRUSTED_PROXIES` in `ost-config.php` |
| `KEY_NOT_ALLOWED` | The reading key was used for an approved action, or the other way round | Do not swap the two variables |

## Settings and keys

| You see | Why | What helps |
| --- | --- | --- |
| **invalid osticket adapter settings: …** | A name or value under `adapter.settings` does not fit. The words after the colon say which | [Settings](configuration.md) |
| **environment variable … is not set** | The key is not visible for this program | Set the variable in the same window |
| **does not hold a key of 43 to 128 letters, digits, _ or -** | The key was not copied completely, or with a space | Copy it again |
| **the reading key and the action key must differ** | Both variables hold the same key | Use the two different keys |
| **the … key is configured with another kind of key** | The two keys are exchanged | Exchange the two variables |
| **the two keys lead to different osTicket installations** | One key belongs to another osTicket | Take both from the same one |
| **the address leads to another osTicket installation than configured** | `installation_id` is that of another osTicket | Check the address, then the id at `/health` |
| **this process has no key for approved actions** | `OSTICKET_ACTION_KEY` is missing in the window of the person who approves | Set it there, never for Claude's server |

## Reading and writing

| You see | Why | What helps |
| --- | --- | --- |
| **osticket object not found** | The ticket does not exist, or the bot account has no access to its department | Admin Panel > Agents > the bot > Access |
| **switched off in the bridge**, also for reading | The bot account is missing or locked, or two instances of the plugin are active | Unlock the account. Keep exactly one active instance |
| **switched off in the bridge**, only for replies and changes | They are off after the installation | Leave it so for a test |
| **stale context** | Somebody worked on the ticket meanwhile | Nothing was written. Read the ticket again |
| **rate limited** | The plugin is busy with this ticket, or the web server limits requests | Wait a moment |
| **the text search took too long** | More than five seconds, often with one very common word | Rarer or more words |
| **bridge error 5…** | A fault in PHP or the database | Look for `ai-bridge` in the PHP error log of the server |
| **the bridge refused (…)** with another word | The plugin refuses for a reason that this program does not know | Look for the word in the [errors of the plugin](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/errors.md) |
| **bridge not available**, **the bridge speaks contract …, not 1.x** | No plugin answers, or a version that does not fit | The first check above. Then install plugin and program from the same version |
| **unusable …** | The answer of the plugin lacks something | The same |
| **the bridge cannot search tickets**, **the bridge is too old for the ticket search** | The plugin is older than contract 1.1 | Update the plugin |
| **a filter names something that osTicket does not have**, **a filter has more than … values** | A wrong or too long filter | Search again with names from the list |
| **the ticket changes while it is read** | Somebody is working on it right now. Three tries failed | Wait a moment |
| **no such attachment**, **the file did not arrive completely**, **the file arrived in a compressed answer**, **the file arrived without its length** | The file is gone, or the web server changes the answer | Open the file in osTicket |
| **the note is empty** | There was no text | Nothing was written |
| **correlation_id must be 8 to 128 of …** | A program passed a mark that does not fit | An error of that program. Nothing was written |
| **note sent but not confirmed**, **note acknowledged but not readable** | The note could not be read back. It may be there | Look into the ticket. Do not write it again |
| **changes need an approval** | A program tried to change a ticket by the old way | On purpose |
| **customer replies are switched off**, **field changes are switched off** | Off in the settings of this connector | [Replies and changes](configuration.md#replies-and-changes) |
| **text_not_storable** | osTicket would silently change a character, for example some emoji | Write the reply without it |
| **the bridge refused (VALIDATION_ERROR)** | Program and plugin do not fit, or a wrong value | Install both from the same release |

**`WriteTimeoutUnknownOutcome`:** the note may be there. Look into the ticket, and never simply write it again.

## A reply or a ticket change is refused

Nothing was sent or changed. The screen for approving and `saf-cli` show the short name.

| Short name | Why |
| --- | --- |
| `not_a_test_target` | The customer is not in `test_recipients`, or osTicket is not in test mode |
| `approval_expired` | Too much time has passed since the approval. Approve again |
| `conversation_too_long` | The ticket is too long or cannot be read completely |
| `ticket_closed`, `ticket_archived`, `ticket_merged` | The state of the ticket does not allow it |
| `locked` | A colleague has the ticket open for writing |
| `on_hold` | The field for a legal or billing hold is set |
| `additional_recipients`, `recipient_blocked`, `recipient_invalid`, `no_customer_message` | It is not certain who would get the reply, or this person may not get one |
| `no_sender_address`, `no_template` | The department has no address or no template for mails |
| `no_permission` | The role of the bot account does not allow it |
| `text_not_storable` | osTicket would change a character |
| `field_not_enabled:…`, `target_not_available`, `status_not_allowed` | The field is off, or the new value does not exist or is never allowed |
| `required_field_missing`, `open_tasks`, `topic_missing` | osTicket does not let this ticket be closed yet |

## Messages of the setup

`support-agent setup` and `support-agent doctor` explain each problem in words and say what to do. The codes are for error reports:

| Code | Meaning |
| --- | --- |
| `host_unknown`, `no_connection`, `timeout`, `certificate`, `moved` | The way to the server: name, network, time, certificate, or it sends every request to another address |
| `plugin_not_found`, `notes_impossible`, `contract` | The plugin is missing, has no working bot account, or does not fit |
| `server_error` | osTicket reports an internal error |
| `FORBIDDEN_IP`, `HTTPS_REQUIRED`, `UNAUTHORIZED`, `FEATURE_DISABLED` | As [above](#the-plugin-refuses-the-program) |
| `other_helpdesk` | It is another osTicket than before |
| `actions_on` | Replies or changes are switched on in the plugin, and the setup does not use them |
| `bot_role_can_delete`, `allowed_ips_any`, `proxy_not_declared`, `intl_missing`, `tables_without_transactions` | Warnings about the server; the advice is shown with them |
| `osticket_version_untested`, `osticket_version_outdated` | This osTicket was not tested, or has known security holes |
| `articles_internal`, `articles_none` | Claude will find no article for customers, or none at all |

## Protection of a real helpdesk

| You see | Why | What helps |
| --- | --- | --- |
| **the address is not on this computer**, **live backend needs --allow-live-sandbox** or **does not hold a test key** | `ticket-sim` makes and deletes tickets, so it runs only on test stands | Use the emulator or a [stand in Docker](../docker/README.md) |
| **no test endpoints** (`TestModeDisabledError`) | This osTicket is no test stand. Nothing was written | The same. Never switch the test mode on in a real helpdesk |

## Reporting an error

Open an [issue](https://github.com/JMartynov/adapter-osticket/issues/new/choose) with the message, what you did, and the versions of
osTicket, PHP and this program. Never send a key, the address of your server, a name of a customer or the text of a real ticket. A security
problem goes the way in [SECURITY.md](../SECURITY.md).
