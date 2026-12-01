"""
check_readme.py - Step 10: make sure README.md matches the generated results.

The benchmark rule for this project is "never copy numbers by hand". The
README's results tables are copied from results/benchmark_report_<N>.md,
which report.py generates from the raw timings. This script checks that the
copy is still exact, so the README can never quietly drift from the data:

  1. Every table copied into README.md sits between two markers:
       <!-- copied from results/benchmark_report_255499.md -->
       ...
       <!-- end of copy -->
     Each line between them must appear, exactly, in that report file.
  2. Every link in README.md to a file in this repo points to a file that
     exists (so no broken links on GitHub).

Usage (run from the project root):
  python check_readme.py
  python check_readme.py --readme README.md
"""

import argparse
import re
import sys
from pathlib import Path

COPY_START = re.compile(r"^<!-- copied from (\S+) -->$")
COPY_END = "<!-- end of copy -->"
# [text](target) - the target stops at the first ")" or space
MAX_SHOWN = 10  # problems printed per check, so one missing marker can't flood the terminal
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


def check_copies(readme_lines: list[str], root: Path) -> list[str]:
    """Return a list of problems with the copied blocks (empty = all good)."""
    problems: list[str] = []
    blocks = 0
    source: str | None = None
    source_lines: set[str] = set()
    copied = 0
    for number, raw in enumerate(readme_lines, start=1):
        line = raw.rstrip()
        start = COPY_START.match(line)
        if start:
            if source is not None:
                problems.append(f"line {number}: new copy block starts before the last one ended")
            name = start.group(1)
            source = name
            copied = 0
            path = root / name
            if not path.is_file():
                problems.append(f"line {number}: {name} doesn't exist")
                source_lines = set()
            else:
                text = path.read_text(encoding="utf-8")
                source_lines = {s.rstrip() for s in text.splitlines()}
            continue
        if line == COPY_END:
            if source is None:
                problems.append(f"line {number}: 'end of copy' without a start")
            elif copied == 0:
                problems.append(f"line {number}: the copy block from {source} is empty")
            else:
                blocks += 1
            source = None
            continue
        if source is not None and line:
            copied += 1
            if source_lines and line not in source_lines:
                problems.append(f"line {number}: not found in {source} (out of date?):\n    {line}")
    if source is not None:
        problems.append(f"a copy block from {source} never ends (missing '{COPY_END}')")
    if blocks == 0 and not problems:
        problems.append("no copied tables found (expected <!-- copied from ... --> markers)")
    return problems


def check_links(readme_lines: list[str], root: Path) -> list[str]:
    """Return a list of links to repo files that don't exist."""
    problems: list[str] = []
    for number, line in enumerate(readme_lines, start=1):
        for target in LINK.findall(line):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            path_part = target.split("#", 1)[0]
            if path_part and not (root / path_part).exists():
                problems.append(f"line {number}: link to {path_part}, which doesn't exist")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="Check README.md against the generated report.")
    parser.add_argument("--readme", default="README.md", help="path to the README to check")
    args = parser.parse_args()

    readme = Path(args.readme)
    if not readme.is_file():
        print(f"ERROR: {readme} not found. Run this from the project root.")
        return 1
    root = readme.resolve().parent
    lines = readme.read_text(encoding="utf-8").splitlines()

    failed = False
    for name, problems in (
        ("copied tables match the report", check_copies(lines, root)),
        ("links to repo files", check_links(lines, root)),
    ):
        if problems:
            failed = True
            print(f"{name}: FAILED")
            for problem in problems[:MAX_SHOWN]:
                print(f"  {problem}")
            if len(problems) > MAX_SHOWN:
                print(f"  ... and {len(problems) - MAX_SHOWN} more")
        else:
            print(f"{name}: OK")

    if failed:
        print("README check failed")
        return 1
    print("README check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
