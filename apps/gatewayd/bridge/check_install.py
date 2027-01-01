#!/usr/bin/env python3
"""Checks of install.sh and uninstall.sh in a temporary home. A stand-in `launchctl` keeps the real one out of reach."""
import contextlib
import json
import os
import plistlib
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import traceback
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from daemon_client import MADE_UP_KEYS, ROOT, Daemon
from fake_providers import FakeProviders

MAIN = Path(subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                           check=True, capture_output=True, text=True).stdout.strip()).parent
USAGE = MAIN / "evals/usage.jsonl"

LAUNCHCTL = """#!/bin/bash
cd "$(dirname "$0")/../launchd" || exit 1
echo "$1" >>../launchctl-calls
case $1 in
    print) [ -e loaded ] || exit 113 ;;
    bootout) rm -f loaded ;;
    bootstrap)
        touch loaded
        python3 "$(dirname "$0")/refuser.py" "$(cat port)" answering >/dev/null 2>&1 &
        echo $! >pid
        until [ -e answering ]; do /bin/sleep 0.05; done ;;
    list) printf 'PID\\tStatus\\tLabel\\n%s\\t0\\tlocal.blood-web-gateway\\n' "$(cat shown 2>/dev/null || cat pid)" ;;
esac
"""
# Answers every call with 401, as gatewayd does without a token.
REFUSER = """
import http.server, pathlib, sys
class Refuse(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.send_error(401)
server = http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), Refuse)
pathlib.Path(sys.argv[2]).touch()
server.serve_forever()
"""


class Home:
    def __init__(self, folder):
        self.path = folder / "a home"
        self.path.mkdir()
        self.config = self.path / ".config/blood-web-gateway"
        self.data = self.path / ".local/share/blood-web-gateway"
        self.binary = self.path / ".local/bin/gatewayd"
        self.plist = self.path / "Library/LaunchAgents/local.blood-web-gateway.plist"
        self.keys = folder / "keys.txt"
        self.write_keys(MADE_UP_KEYS["exa"])
        self.calls = folder / "launchctl-calls"
        tools = folder / "tools"
        tools.mkdir()
        self.launchd = folder / "launchd"
        self.launchd.mkdir()
        (tools / "refuser.py").write_text(REFUSER)
        # A short `sleep`, so that giving up after 20 s takes less here.
        for name, text in [("launchctl", LAUNCHCTL), ("sleep", "#!/bin/bash\nexec /bin/sleep 0.02\n")]:
            (tools / name).write_text(text)
            (tools / name).chmod(0o755)
        self.tools = f"{tools}:{os.environ['PATH']}"

    def write_keys(self, exa):
        self.keys.write_text(f"EXA_API_KEY={exa}\n")

    def script(self, name, *options, **env):
        return subprocess.run(["/bin/bash", str(ROOT / f"scripts/{name}.sh"), "--home", str(self.path), *options],
                              env={**os.environ, "PATH": self.tools, **env}, capture_output=True, text=True, timeout=120)

    def install(self, *options, **env):
        return self.script("install", "--keys", str(self.keys), *options, **env)

    def quick_install(self, *options, **env):
        """With a stand-in compiler, which `scripts/b` finds through HOME, for checks that never run the program."""
        compiler = self.path / ".local/share/blood-toolchain/0.0.29/blood"
        compiler.parent.mkdir(parents=True, exist_ok=True)
        compiler.write_text('#!/bin/bash\necho program >"${@: -1}"\n')
        compiler.chmod(0o755)
        return self.install(*options, **{"HOME": str(self.path), **env})

    def use_free_port(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        settings = self.config / "gateway.toml"
        settings.write_text(re.sub(r"(?m)^port = \d+", f"port = {port}", settings.read_text()))
        (self.launchd / "port").write_text(str(port))
        return port

    @contextlib.contextmanager
    def service(self):
        """Ends what the stand-in `launchctl bootstrap` started."""
        try:
            yield
        finally:
            if (self.launchd / "pid").exists():
                os.kill(int((self.launchd / "pid").read_text()), signal.SIGKILL)

    def files(self):
        return sorted((str(p), p.lstat().st_mtime_ns) for p in self.path.rglob("*"))


def mode(path):
    return stat.S_IMODE(path.lstat().st_mode)


def worked(done):
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout + done.stderr


def a_dry_run_changes_nothing(home, folder):
    before = home.files()
    # With HOME set too, because --load refuses any other home.
    shown = worked(home.install("--dry-run", "--load", HOME=str(home.path)))
    assert "launchctl bootstrap" in shown and home.files() == before
    assert set(home.calls.read_text().split()) == {"print"}


def loading_into_another_home_is_refused(home, folder):
    assert home.install("--load").returncode == 2
    assert home.files() == [] and not home.calls.exists()


def a_fresh_install_is_private_and_runs(home, folder):
    assert MADE_UP_KEYS["exa"] not in worked(home.install())
    assert (mode(home.config), mode(home.data)) == (0o700, 0o700)
    assert mode(home.config / "secrets.json") == 0o600
    subprocess.run(["/usr/bin/plutil", "-lint", str(home.plist)], check=True, capture_output=True)
    job = plistlib.loads(home.plist.read_bytes())
    assert job["ProgramArguments"] == [str(home.binary), "serve", "--launchd"]
    assert job["StandardErrorPath"] == str(home.data / "gatewayd.log")
    with FakeProviders() as fake:
        run_folder = folder / "run"
        run_folder.mkdir()
        d = Daemon(home.binary, run_folder, fake.url)
        d.env.update(GATEWAY_CONFIG_DIR=str(home.config), GATEWAY_DATA_DIR=str(home.data))
        try:
            d.start()
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{d.port}/mcp", data=b"{}", timeout=10)
                raise AssertionError("a call without a token was accepted")
            except urllib.error.HTTPError as refused:
                assert refused.code == 401
            loaded = d.events("usage_import")[0]["loaded"]
            assert (loaded > 0) == USAGE.exists(), f"{loaded} lines of spending loaded"
        finally:
            d.kill()


def a_second_install_keeps_settings_and_keys(home, folder):
    worked(home.install())
    settings = home.config / "gateway.toml"
    settings.write_text(settings.read_text() + "# mine\n")
    home.write_keys("another-made-up-key-0123456789")
    worked(home.install())
    assert settings.read_text().endswith("# mine\n")
    assert json.loads((home.config / "secrets.json").read_text())["keys"]["exa"] == MADE_UP_KEYS["exa"]


def uninstall_keeps_data_unless_told(home, folder):
    worked(home.install())
    worked(home.script("uninstall"))
    assert not home.plist.exists() and not home.binary.exists()
    assert (home.config / "secrets.json").exists() and home.data.is_dir()
    worked(home.script("uninstall", "--delete-data"))
    assert not home.config.exists() and not home.data.exists()
    worked(home.script("uninstall"))
    assert not home.calls.exists()


def loading_stops_when_another_program_holds_the_port(home, folder):
    worked(home.quick_install())
    port = home.use_free_port()
    with home.service(), socket.create_server(("127.0.0.1", port)):
        done = home.quick_install("--load")
        assert done.returncode == 1 and str(port) in done.stderr, done.stdout + done.stderr
        assert "bootstrap" not in home.calls.read_text()


def loading_succeeds_only_when_launchd_runs_the_program_that_answers(home, folder):
    worked(home.quick_install())
    home.use_free_port()
    with home.service():
        # The same folder in other letters, and a proxy that is not there.
        worked(home.quick_install("--load", HOME=str(folder / "A HOME"), http_proxy="http://127.0.0.1:1"))
    for shown in ["-", str(os.getpid())]:
        home.use_free_port()
        (home.launchd / "answering").unlink()
        (home.launchd / "shown").write_text(shown)
        with home.service():
            assert home.quick_install("--load").returncode == 1, f"launchd shows {shown}"


def uninstall_stops_the_service_of_a_home_in_other_letters(home, folder):
    (home.launchd / "loaded").touch()
    worked(home.script("uninstall", HOME=str(folder / "A HOME")))
    assert "bootout" in home.calls.read_text()


def folders_and_links_in_the_way_are_safe(home, folder):
    home.binary.mkdir(parents=True)
    assert home.quick_install().returncode == 1
    assert list(home.binary.iterdir()) == [] and not home.config.exists()
    home.binary.rmdir()
    mine = folder / "mine"
    mine.write_text("mine")
    home.plist.parent.mkdir(parents=True)
    for target in [home.binary, home.plist]:
        Path(f"{target}.new").symlink_to(mine)
    worked(home.quick_install())
    assert mine.read_text() == "mine" and not home.binary.is_symlink() and not home.plist.is_symlink()


CHECKS = [
    a_dry_run_changes_nothing, loading_into_another_home_is_refused, a_fresh_install_is_private_and_runs,
    a_second_install_keeps_settings_and_keys, uninstall_keeps_data_unless_told,
    loading_stops_when_another_program_holds_the_port, loading_succeeds_only_when_launchd_runs_the_program_that_answers,
    uninstall_stops_the_service_of_a_home_in_other_letters, folders_and_links_in_the_way_are_safe,
]


def run(check):
    with tempfile.TemporaryDirectory(dir="/tmp") as root:
        folder = Path(root).resolve()
        try:
            check(Home(folder), folder)
        except Exception:
            return traceback.format_exc()


def main():
    with ThreadPoolExecutor(3) as pool:
        problems = list(pool.map(run, CHECKS))
    for check, problem in zip(CHECKS, problems):
        print(f"FAIL {check.__name__}\n{problem}" if problem else f"ok   {check.__name__}", flush=True)
    return 1 if any(problems) else 0


if __name__ == "__main__":
    sys.exit(main())
