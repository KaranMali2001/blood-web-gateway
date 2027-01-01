#!/usr/bin/env python3
"""Fill the gateway's secrets.json from .env. Prints names only, never a key.

EXA_API_KEY is the key of the account exa-main, EXA_2_API_KEY of exa-2."""
import argparse
import contextlib
import io
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

PROVIDERS = ["exa", "octen", "tavily", "brave", "you", "jina", "serpapi", "brightdata", "firecrawl", "parallel", "keenable"]
KEY_NAME = re.compile(rf"({'|'.join(PROVIDERS).upper()})((?:_[A-Z0-9]+)*)_API_KEY")
ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]*")
MAX_ACCOUNT_CHARS = 40
MIN_KEY_CHARS = 8


class Stop(Exception):
    """Its text is printed, so it must never hold anything read from a file."""


def usable(key):
    return len(key) >= MIN_KEY_CHARS and all("!" <= c <= "~" for c in key)


def account_of(name):
    """EXA_API_KEY and EXA_MAIN_API_KEY are both `exa`. None for a name that is no provider's."""
    match = KEY_NAME.fullmatch(name)
    if not match:
        return None
    account = (match[1] + match[2]).lower().replace("_", "-").removesuffix("-main")
    return account if len(account) <= MAX_ACCOUNT_CHARS else None


def assignments(text):
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, value = line.removeprefix("export ").partition("=")
        value = value.strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        yield number, name.strip(), value


def env_lines(text):
    """Yields line number, account and value. The account is None for every other variable."""
    for number, name, value in assignments(text):
        yield number, account_of(name), value


def read_source(path):
    keys, seen, unmatched, others = {}, set(), [], 0
    for number, name, key in assignments(path.read_text(encoding="utf-8-sig")):
        account = account_of(name)
        if account is None:
            # A key alone on a line can end in "=", and would then look like a name.
            if ENV_NAME.fullmatch(name) and key.strip("="):
                unmatched.append(name)
            else:
                others += 1
        elif account in seen:
            raise Stop(f"{account} is there twice; nothing was written")
        else:
            seen.add(account)
            if usable(key):
                keys[account] = key
            else:
                print(f"line {number} skipped: the key is too short or holds a character a header cannot carry")
    if unmatched:
        print("no provider for: " + ", ".join(unmatched))
    if others:
        print(f"other lines skipped: {others}")
    return keys


def read_target(path):
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"keys": {}}
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("keys"), dict):
        raise Stop(f"{path} is not a valid secrets file; nothing was written")
    return data


def private_folder(folder):
    folder.parent.mkdir(parents=True, exist_ok=True)
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        if stat.S_IMODE(folder.stat().st_mode) & 0o077:
            raise Stop(f"other users can open the folder; run: chmod 700 '{folder}'") from None


def write_private(path, data):
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def run(source, target):
    keys = read_source(source)
    if not keys:
        print("saved: none")
        return 1
    private_folder(target.parent)
    data = read_target(target)
    for provider in keys.keys() & set(PROVIDERS):
        # The gateway looks for this name first, so an old key here would hide the new one.
        data["keys"].pop(f"{provider}-main", None)
    data["keys"].update(keys)
    write_private(target, data)
    print("saved: " + ", ".join(sorted(keys, key=lambda a: (PROVIDERS.index(a.split("-")[0]), a))))
    print("missing: " + (", ".join(p for p in PROVIDERS if p not in data["keys"] and f"{p}-main" not in data["keys"]) or "none"))
    return 0


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="source", type=Path, default=Path(__file__).resolve().parent.parent / ".env")
    parser.add_argument("--to", dest="target", type=Path, default=Path("~/.config/blood-web-gateway/secrets.json"))
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.selftest:
            return selftest()
        return run(args.source.expanduser(), args.target.expanduser())
    except Stop as stop:
        print(f"error: {stop}", file=sys.stderr)
    except (Exception, KeyboardInterrupt) as error:
        print(f"error: {type(error).__name__}", file=sys.stderr)
    return 1


def selftest():
    made_up = {p: f"made-up-{p}-key=x#'y" for p in PROVIDERS}
    outputs = []

    def check(ok, what):
        if not ok:
            raise Stop(f"selftest failed: {what}")

    with tempfile.TemporaryDirectory() as root:
        source, target = Path(root, ".env"), Path(root, "config", "gateway", "secrets.json")

        def call(lines, to=target):
            source.write_text("\n".join(lines), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = main(["--from", str(source), "--to", str(to)])
            outputs.append(out.getvalue())
            return code, out.getvalue()

        def saved(path=target):
            return json.loads(path.read_text())["keys"]

        lines = [f"{p.upper()}_API_KEY={made_up[p]}" for p in PROVIDERS]
        lines[1] = f'export OCTEN_API_KEY="{made_up["octen"]}"'
        lines[2] = f"  TAVILY_API_KEY = '{made_up['tavily']}' "
        code, out = call(["# made-up comment", "#EXA_API_KEY=made-up-old-exa", "", "  "] + lines)
        check(code == 0 and saved() == made_up, "every name")
        check(out == f"saved: {', '.join(PROVIDERS)}\nmissing: none\n", "the report names every provider")
        check(stat.S_IMODE(target.stat().st_mode) == 0o600, "file mode 0600")
        check(stat.S_IMODE(target.parent.stat().st_mode) == 0o700, "folder mode 0700")

        code, out = call(["EXA_API_KEY=made-up-new-exa", "OPENAI_API_KEY=made-up-other", "JINA=made-up-jina", "made-up-old -> brave", "MADEUPKEY=="])
        check(code == 0 and saved() == {**made_up, "exa": "made-up-new-exa"}, "old keys are kept")
        check(out == "no provider for: OPENAI_API_KEY, JINA\nother lines skipped: 2\nsaved: exa\nmissing: none\n", "other names are listed, other lines counted")

        second = Path(root, "second", "secrets.json")
        code, out = call(["EXA_2_API_KEY=made-up-second", "EXA_API_KEY=made-up-first", "YOU_TEAM_B_API_KEY=made-up-team"], second)
        check(code == 0 and saved(second) == {"exa": "made-up-first", "exa-2": "made-up-second", "you-team-b": "made-up-team"}, "further accounts")
        check(out.startswith("saved: exa, exa-2, you-team-b\n"), "further accounts are named")
        check(stat.S_IMODE(second.stat().st_mode) == 0o600, "file mode 0600")

        second.write_text('{"keys": {"exa-main": "made-up-old-exa"}}')
        code, out = call(["EXA_API_KEY=made-up-newer"], second)
        check(code == 0 and saved(second) == {"exa": "made-up-newer"}, "a new key replaces the one under the account's name")

        before = target.read_bytes()
        code, out = call(["TAVILY_API_KEY=made-up-one", "export TAVILY_API_KEY=made-up-two"])
        check(code == 1 and "tavily is there twice" in out and target.read_bytes() == before, "a repeated name")
        code, out = call(["EXA_API_KEY='short'", "BRAVE_API_KEY=made-up spaced", "JINA_API_KEY="])
        check(code == 1 and out.count("skipped") == 3 and target.read_bytes() == before, "unusable keys")

        other = Path(root, "other", "secrets.json")
        code, out = call(["EXA_API_KEY=made-up-exa-key"], other)
        check(code == 0 and "missing: octen, tavily" in out, "missing names")
        other.write_text("made-up-broken-target")
        code, out = call(["EXA_API_KEY=made-up-exa-key"], other)
        check(code == 1 and other.read_text() == "made-up-broken-target", "a broken target is left alone")
        other.parent.chmod(0o755)
        code, out = call(["EXA_API_KEY=made-up-exa-key"], other)
        check(code == 1 and "chmod 700" in out, "an open folder is refused")

        folder_target = Path(root, "last", "secrets.json")
        folder_target.mkdir(parents=True)
        folder_target.parent.chmod(0o700)
        code, out = call(["EXA_API_KEY=made-up-exa-key"], folder_target)
        check(code == 1 and out == "error: IsADirectoryError\n", "only the type of an unexpected error is shown")
        check(not list(Path(root).rglob("*.tmp")), "no temporary file is left")
        check("made-up" not in "".join(outputs) and "MADEUPKEY" not in "".join(outputs), "no key in the output")
    print("selftest passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
