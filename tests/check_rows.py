#!/usr/bin/env python3
"""Checks that every test in required.md is proven. Use: check_rows.py REQUIRED ROWS LOG_DIR

ROWS is tab-separated: area, required.md's "Test" text, part, exact test name.
LOG_DIR holds NAME.log and NAME.code for each part, and NAME.list for a Blood package.
"""
import re
import sys
from pathlib import Path


def required_rows(path):
    cells = [tuple(c.strip() for c in line.strip("|").split("|"))[:2] for line in Path(path).read_text().splitlines() if line.startswith("|")]
    return cells[2:]


def result(logs, part, name):
    """`ok`, `SKIP`, or what is wrong."""
    log, code, listed = (logs / f"{part}.{end}" for end in ("log", "code", "list"))
    if not code.exists():
        return f"no part {part}"
    lines = log.read_text(errors="replace").splitlines()
    if listed.exists():
        if not re.search(rf"^{re.escape(part)}\.{re.escape(name)} \(depth ", listed.read_text(), re.M):
            return f"{part} has no test {name}"
        return "ok" if code.read_text().strip() == "0" else f"{part} failed"
    if f"ok   {name}" in lines or f"PASS {name}" in lines:
        return "ok"
    if any(line.startswith(f"SKIP {name}:") for line in lines):
        return "SKIP"
    return f"{part} did not pass {name}"


def main(required, rows, logs):
    wanted = required_rows(required)
    proofs, problems = {}, []
    for number, line in enumerate(Path(rows).read_text().splitlines(), 1):
        area, text, part, name = line.split("\t")
        if (area, text) not in wanted:
            problems.append(f"line {number} matches no required row: {area} | {text}")
        proofs.setdefault((area, text), []).append(result(Path(logs), part, name))
    proven = skipped = 0
    for row in wanted:
        found = proofs.get(row, ["no line in rows.tsv"])
        bad = [f for f in found if f not in ("ok", "SKIP")]
        if bad:
            problems += [f"{row[0]} | {row[1]}: {b}" for b in bad]
        elif "SKIP" in found:
            skipped += 1
            print(f"SKIP {row[0]} | {row[1]}")
        else:
            proven += 1
    for problem in problems:
        print(f"FAIL {problem}")
    print(f"{proven} of {len(wanted)} required rows proven" + (f", {skipped} skipped" if skipped else ""))
    return 1 if problems or not wanted else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
