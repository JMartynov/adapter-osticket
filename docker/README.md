# osTicket test stands

Real osTicket in Docker for local tests, in the four supported versions. The images are our own;
osTicket's code is downloaded from the official release, checked by SHA-256 and never changed.

```bash
uv run python docker/stand.py list
uv run python docker/stand.py up 1.18.5      # prints the addresses
uv run python docker/stand.py smoke 1.18.5   # start, test, remove one version
uv run python docker/stand.py smoke all      # all versions, one after the other
uv run python docker/stand.py bridge 1.18.5  # the same with the tests of osticket-ai-bridge
uv run python docker/stand.py endpoints all  # every endpoint: emulator and all versions, one table
uv run python docker/results.py              # that table again
uv run python docker/stand.py weekly         # endpoints and bridge of one version, another one each week
uv run python docker/stand.py down 1.18.5    # removes containers, networks, volume, passwords
```

`smoke` and `bridge` refuse to run while a stand of that version exists, because they would delete its data; `--replace`
allows it. `down` needs a version or `all`. It leaves the stands of acceptance runs and demos alone and names them; add
`--runs` to remove those of killed runs, when nobody uses one.

`--tmpfs` keeps the database in memory. Needed: Docker with Compose 2.24 or later, Python 3.11.

| osTicket | PHP / MariaDB | osTicket at 127.0.0.1 | Mailpit at 127.0.0.1 | Notes |
| --- | --- | --- | --- | --- |
| 1.18.5 | 8.4 / 11.8 | 18185 | 19185 | current |
| 1.17.9 | 8.3 / 11.4 | 18179 | 19179 | second maintained line |
| 1.18.1 | 8.2 / 10.11 | 18181 | 19181 | known vulnerabilities; recommend an update |
| 1.16.6 | 8.1 / 10.11 | 18166 | 19166 | supported by us, no longer maintained by osTicket; known vulnerabilities; recommend an update |

Versions, checksums and image digests are in [versions.toml](versions.toml). Several versions can run
side by side; each may use up to 2 GB of memory.

## The plugin

The plugin folder is mounted read-only as `include/plugins/ai-bridge`. It is, in this order:
`OST_BRIDGE_PATH`, the checkout of `osticket-ai-bridge` next to this repository, or the empty
[stub](plugin-stub/plugin.php) (CI). For an experiment, point `OST_BRIDGE_PATH` to a folder with your
own `plugin.php`.

The tests in `tests/stand/bridge/` need the plugin with its `dev-only/` folder. Its test endpoints exist only on a
stand: they need `OSTICKET_TEST_MODE=1` and a key that is generated for each stand.

**Once a week:** `docker/stand.py weekly` compares the emulator with a real osTicket and the real plugin, and removes what
it started. It needs `osticket-ai-bridge` and `support-agent-core` next to this repository. A difference, a missing
repository or a stopped run ends with an exit code that is not 0. It took 21 minutes with `--tmpfs` on 2026-12-30.
The workflow `real-osticket` starts it every Monday; it has not run on GitHub yet (1 January 2027). **Before a release:**
`endpoints all` and `bridge all`. The versions are fixed in `versions.toml`; look for new ones of osTicket before each release.

## What keeps it safe

- osTicket, database and Mailpit are only in a network without a way out. A small gateway publishes two
  ports, on 127.0.0.1 only. All mail ends in Mailpit.
- The passwords are generated per stand and stored in `docker/.run/<version>.env` (ignored by git).
  **For local tests only.** They are visible to everybody who may use Docker on this computer.
- The installer runs before the web server starts and is then deleted.
- `check_core.sh` compares every file with the official archive. Allowed differences: the
  configuration file, the removed `setup/` folder and our plugin folder.
- Everything is named `saf-ost-…`. `down` removes nothing else. Images stay; remove them with
  `docker image rm saf-ost-osticket:<version>`.

## Limits

- Not for production, and never with customer data.
- Only the PHP extensions of the base image plus `mysqli` and `gettext`. `gd`, `intl`, `zip` and `imap` are
  missing, so thumbnails, some translations and fetching mail over IMAP cannot be tested here.
- Two settings differ from a new installation: "Verify Email Addresses" is off (it needs DNS), and the
  automatic answer for new tickets is on.
- The database is MariaDB. MySQL is not tested.
