# When osTicket and the program do not understand each other

Only errors of the connection to osTicket. Errors of Claude and the MCP server:
[guide of the core](https://github.com/JMartynov/support-agent-core/blob/main/docs/errors.md). Installed with one line?
Then `support-agent doctor --fix` finds and solves most of this.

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
| **text_not_storable** | osTicket would silently change a character, for example some emoji | Write the reply without it |
| **the bridge refused (VALIDATION_ERROR)** | Program and plugin do not fit, or a wrong value | Install both from the same release |

**`WriteTimeoutUnknownOutcome`:** the note may be there. Look into the ticket, and never simply write it again.

## Protection of a real helpdesk

| You see | Why | What helps |
| --- | --- | --- |
| **the address is not on this computer**, **live backend needs --allow-live-sandbox** or **does not hold a test key** | `ticket-sim` makes and deletes tickets, so it runs only on test stands | Use the emulator or a [stand in Docker](../docker/README.md) |
| **no test endpoints** (`TestModeDisabledError`) | This osTicket is no test stand. Nothing was written | The same. Never switch the test mode on in a real helpdesk |

## Reporting an error

Open an [issue](https://github.com/JMartynov/adapter-osticket/issues/new/choose) with the message, what you did, and the versions of osTicket, PHP and this
program. Never send a key, the address of your server, a name of a customer or the text of a real ticket. A security problem goes the way in
[SECURITY.md](../SECURITY.md).
