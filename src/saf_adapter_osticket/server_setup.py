"""Runs the plugin's setup script on the osTicket server over SSH, so that nobody copies files.

It uses the ``ssh`` and ``scp`` of this computer. Passwords and questions about an unknown server
go directly between these programs and the person. The connection code stays inside this program.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from saf_adapter_sdk.setup import Dialog

from .config import check_bridge_url

#: Set by the installer: the folder with ``setup.php`` and the plugin.
FILES_VARIABLE = "SUPPORT_AGENT_SERVER_FILES"
FOLDER = "support-agent-setup"
#: How the script names an address without HTTPS.
PLAIN = re.compile(r"The address of osTicket is (\S+), without HTTPS")
CODE = re.compile(r"saf1\.[A-Za-z0-9_-]+")
#: user@server or a name from ~/.ssh/config, with an optional port. Never an option of ssh.
TARGET = re.compile(r"(?:[A-Za-z0-9_][\w.-]*@)?[A-Za-z0-9][\w.-]*(?::[0-9]{1,5})?")
#: The usual places of osTicket, as in setup.php.
PLACES = (
    *("/var/www/html", "/var/www/osticket", "/var/www/html/osticket", "/var/www/osticket/upload"),
    *("/usr/share/nginx/html", "/usr/share/nginx/osticket", "/srv/osticket", "/srv/www/osticket"),
)
WEB_ROOT = re.compile(r"/[\w./-]+")
#: Looks at everything in one connection and changes nothing. A line "saf:NAME" says what is there.
LOOK = (
    "echo; echo saf:signed-in; command -v php >/dev/null && echo saf:php;"
    ' if [ "$(id -u)" = 0 ]; then echo saf:root;'
    " elif sudo -n true 2>/dev/null; then echo saf:sudo;"
    " elif command -v sudo >/dev/null; then echo saf:sudo-password; fi;"
    " [ \"$(df -Pk . | awk 'NR == 2 { print $4 }')\" -gt 20480 ] && [ -w . ] && echo saf:space;"
    f" for f in {' '.join(PLACES)}; do"
    ' if test -f "$f/include/ost-config.php" || sudo -n test -f "$f/include/ost-config.php"'
    ' 2>/dev/null; then echo "saf:osticket=$f"; fi; done; exit 0'
)
# sudo removes SSH_CLIENT, therefore the address of this computer goes along as an argument.
RUN = (
    'S=; [ "$(id -u)" = 0 ] || S=sudo; $S php {folder}/{name}/setup.php {command}'
    ' --web-root "{root}" --yes --allow {address}'
)
#: Where the SSH connection comes from. Not always the address of the later requests.
CALLER = '"${SSH_CLIENT%% *}"'
ADDRESS = re.compile(r"[0-9A-Fa-f.:]{3,45}(?:/[0-9]{1,3})?")


@dataclass(frozen=True)
class Tools:
    ssh: str
    scp: str
    files: Path


def find_tools() -> Tools | None:
    """None: this computer has no SSH, or the program was not installed from the package."""
    folder = os.environ.get(FILES_VARIABLE, "")
    ssh, scp = shutil.which("ssh"), shutil.which("scp")
    if not (folder and ssh and scp and os.path.isabs(ssh) and os.path.isabs(scp)):
        return None
    files = Path(folder)
    return Tools(ssh, scp, files) if (files / "setup.php").is_file() else None


class ServerSetup:
    """Each step looks at its precondition, works, and looks at the result."""

    def __init__(self, dialog: Dialog, tools: Tools) -> None:
        self._dialog = dialog
        self._tools = tools
        self._root = ""

    def ask_target(self) -> str | None:
        """Empty: the person does it by hand."""
        while True:
            target = self._dialog.ask(
                "  Do this over SSH now? Type user@server, or press Enter to do it by hand"
            )
            if not target or TARGET.fullmatch(target):
                return target or None
            self._dialog.say("  Type it like this: admin@help.example.org or admin@192.0.2.5:2222")

    def install(self, target: str) -> str | None:
        """The connection code, or None if the person has to do it by hand."""
        self._dialog.say(
            "  This adds to osTicket: the plugin, and an agent 'support-agent' without a password\n"
            "  and without rights. Replies to customers stay off. It can be taken back."
        )
        if not self._dialog.confirm("  Install it on this server?", default=True):
            return None
        if not self._prepare(target):
            return None
        code, text = self._script(target, "install")
        if code != 0 and "--plain-http" in text and self._may_be_plain(text):
            code, text = self._script(target, "install --plain-http")
        if code == 0 and not CODE.search(text):  # it was installed before
            if not self._dialog.confirm(
                "  The plugin is installed already. A new code stops the old one, also on every\n"
                "  other computer. Make a new code?"
            ):
                return None
            code, text = self._script(target, "new-code")
        found = CODE.search(text)
        return found[0] if code == 0 and found else self._failed()

    def allow(self, target: str, address: str = "") -> bool:
        """Without ``address``: the one from which the SSH connection comes."""
        return self._prepare(target) and self._script(target, "allow", address)[0] == 0

    def new_code(self, target: str) -> str | None:
        if not self._dialog.confirm(
            "  A new code stops the old one, also on every other computer. Go on?", default=True
        ):
            return None
        if not self._prepare(target):
            return None
        code, text = self._script(target, "new-code")
        found = CODE.search(text)
        return found[0] if code == 0 and found else self._failed()

    def _may_be_plain(self, text: str) -> bool:
        """Only for the same computer: the program refuses every other address without HTTPS."""
        address = PLAIN.search(text)
        try:
            check_bridge_url(f"{address[1]}/api/ai-bridge/v1" if address else "")
        except ValueError:
            return False
        return self._dialog.confirm("  osTicket has no HTTPS. Is this only a test on one computer?")

    def _failed(self) -> str | None:
        self._dialog.say(
            "  X   The part on the server is not finished.\n"
            "      -> Solve what is named above. You can also do this part by hand now."
        )
        return None

    def _prepare(self, target: str) -> bool:
        """First every condition, shown as one list. The files are copied only if all are met."""
        if not self._examine(target):
            return False
        host, _, port = target.partition(":")
        name = self._tools.files.name
        # Without the files of an earlier try: old and new ones must not mix.
        fresh = f"rm -rf {FOLDER}/{name} && mkdir -p -m 700 {FOLDER}"
        code, _ = self._run(self._ssh(target, fresh))
        if code == 0:
            words = [self._tools.scp, *(("-P", port) if port else ()), "-q", "-r"]
            code, _ = self._run([*words, "--", self._tools.files.as_posix(), f"{host}:{FOLDER}/"])
        if code == 0:
            code, _ = self._run(self._ssh(target, f"test -f {FOLDER}/{name}/setup.php"))
        if code != 0:
            return self._missing("The files did not arrive on the server", "Try it once more.")
        self._dialog.say("  ok  The files are on the server.")
        return True

    def _examine(self, target: str) -> bool:
        self._dialog.say("  Looking at the server. SSH may ask for your password more than once.")
        code, text = self._run(self._ssh(target, LOOK))
        there = set(re.findall(r"^saf:(\S+)\s*$", text, re.MULTILINE))
        host, _, port = target.partition(":")
        by_hand = f"ssh -p {port} {host}" if port else f"ssh {host}"
        if code != 0 or "signed-in" not in there:
            return self._missing(
                "Signing in to the server did not work",
                f"Try it yourself: {by_hand}\n"
                "         Ask the administrator of the server for a user name and SSH access.",
            )
        self._dialog.say("  ok  Signed in to the server.")
        good = [
            self._check(
                "php" in there,
                "PHP can be started there.",
                "The command 'php' is missing on the server",
                "Install it there, for example: sudo apt-get install php-cli",
            ),
            self._check(
                bool({"root", "sudo"} & there) or ("sudo-password" in there and sys.stdin.isatty()),
                "This user may act as administrator."
                if "sudo-password" not in there
                else "The administrator's password (sudo) will be asked there.",
                "This user cannot act as administrator (sudo)",
                "Sign in as another user, or ask the administrator to run the command by hand.",
            ),
            self._check(
                "space" in there,
                "There is room for the files.",
                "The home folder of this user is full or cannot be written",
                "Make 20 MB free there.",
            ),
        ]
        return all(good) and self._find_osticket(target, there)

    def _find_osticket(self, target: str, there: set[str]) -> bool:
        found = sorted(item.partition("=")[2] for item in there if item.startswith("osticket="))
        root = found[0] if len(found) == 1 else ""
        if not root:
            known = f" There are: {', '.join(found)}" if found else ""
            root = self._dialog.ask(f"  In which folder of the server is osTicket?{known}\n ")
            if not WEB_ROOT.fullmatch(root):
                return self._missing(
                    "This folder cannot be used here",
                    "Give the complete path, from / on, without spaces or special characters."
                    " Is there one in it? Then do this part by hand.",
                )
            files = f"test -f {root}/main.inc.php -a -f {root}/include/ost-config.php"
            inside = f"{files} || sudo -n {files} 2>/dev/null"
            # With a password for sudo nobody can look yet: the script itself checks it then.
            if self._run(self._ssh(target, inside))[0] != 0 and "sudo-password" not in there:
                return self._missing(
                    "There is no installed osTicket in this folder",
                    "Ask the administrator for the folder that has main.inc.php in it.",
                )
        if not {"root", "sudo"} & there and not self._may_be_administrator(target, root):
            return self._missing(
                "The administrator's password (sudo) was refused, or osTicket is not in this"
                " folder",
                "Sign in as another user, or ask the administrator to run the command by hand.",
            )
        self._root = root
        self._dialog.say(f"  ok  The folder of osTicket is {root}.")
        return True

    def _may_be_administrator(self, target: str, root: str) -> bool:
        """Proves the password and the folder at once, before anything is copied."""
        self._dialog.say("  The administrator's password (sudo) is needed there.")
        look = f"sudo test -f {root}/main.inc.php -a -f {root}/include/ost-config.php"
        return self._run(self._ssh(target, look, terminal=True), show=True)[0] == 0

    def _check(self, is_right: bool, good: str, bad: str, next_step: str) -> bool:
        if is_right:
            self._dialog.say(f"  ok  {good}")
            return True
        return self._missing(bad, next_step)

    def _missing(self, what: str, next_step: str) -> bool:
        self._dialog.say(f"  X   {what}.\n      -> {next_step}")
        return False

    def _script(self, target: str, command: str, address: str = "") -> tuple[int, str]:
        words = {"folder": FOLDER, "name": self._tools.files.name, "root": self._root}
        remote = RUN.format(command=command, address=address or CALLER, **words)
        return self._run(self._ssh(target, remote, terminal=sys.stdin.isatty()), show=True)

    def _ssh(self, target: str, remote: str, *, terminal: bool = False) -> list[str]:
        host, _, port = target.partition(":")
        words = [self._tools.ssh, "-o", "ConnectTimeout=20", *(("-p", port) if port else ())]
        return [*words, "-t" if terminal else "-T", "--", host, remote]

    def _run(self, words: Sequence[str], *, show: bool = False) -> tuple[int, str]:
        source = None if sys.stdin.isatty() else subprocess.DEVNULL
        with subprocess.Popen(words, stdin=source, stdout=subprocess.PIPE) as process:  # noqa: S603
            assert process.stdout is not None
            text = ""
            shown = 0
            while piece := os.read(process.stdout.fileno(), 4096):
                text += piece.decode("utf-8", "replace")
                if show:
                    shown = _show(text, shown)
        return process.returncode, text


def _show(text: str, shown: int) -> int:
    """Shows new text at once, also a question without a line end, but never the code."""
    start = text.rfind("\n") + 1
    last = text[start:].strip()
    end = start if last and ("saf1.".startswith(last) or last.startswith("saf1.")) else len(text)
    if end > shown:
        clean = CODE.sub("(the connection code; this program takes it)", text[shown:end])
        encoding = sys.stdout.encoding or "utf-8"
        print(clean.encode(encoding, "replace").decode(encoding), end="", flush=True)
    return max(end, shown)
