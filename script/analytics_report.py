"""Weekly Home Assistant analytics report (stdlib only, report-only).

Downloads the opted-in install counts per Home Assistant version and writes
a markdown job summary: compat levels, years, individual versions, and the
candidate minimum. It never exits non-zero: errors become a note.
"""

import json
import os
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))

from tests import compat_markers  # noqa: E402

URL = "https://analytics.home-assistant.io/current_data.json"
# A guide for the maintainer, not a rule (CONTRIBUTING.md).
THRESHOLD = 3.0  # percent
VERSION = re.compile(r"^(\d{4})\.(\d{1,2})\.(\d+)(?:b\d+|\.dev\d*|\.?rc\d+)?$")

Release = tuple[int, int]


def parse_versions(data: object) -> dict[tuple[int, int, int], int]:
    """Counts per (year, month, patch); betas count with their release."""
    if not isinstance(data, dict) or not isinstance(data.get("versions"), dict):
        raise ValueError("no 'versions' object")
    counts: dict[tuple[int, int, int], int] = {}
    for key, count in data["versions"].items():
        match = VERSION.match(str(key))
        if not match or isinstance(count, bool) or not isinstance(count, int):
            continue
        year, month, patch = (int(g) for g in match.groups())
        if 1 <= month <= 12 and count >= 0:
            full = (year, month, patch)
            counts[full] = counts.get(full, 0) + count
    if not counts or sum(counts.values()) == 0:
        raise ValueError("no usable versions")
    return counts


def unparsed_installs(data: dict) -> int:
    """Installs under version keys parse_versions ignores."""
    good = parse_versions(data)
    total = sum(n for n in data["versions"].values() if type(n) is int and n >= 0)
    return total - sum(good.values())


def share_below(counts: dict[tuple[int, int, int], int], release: Release) -> float:
    """Percent of installs on a release older than year.month."""
    total = sum(counts.values())
    below = sum(n for (y, m, _), n in counts.items() if (y, m) < release)
    return 100.0 * below / total


def candidate(
    counts: dict[tuple[int, int, int], int],
    levels: list[tuple[Release, int]],
    floor: Release,
) -> tuple[Release, int] | None:
    """Newest compat level or year start above the floor under THRESHOLD."""
    options = {level: n for level, n in levels}
    for year in {y for y, _, _ in counts}:
        options.setdefault((year, 1), 0)
    best = None
    for release in sorted(options):
        if release > floor and share_below(counts, release) < THRESHOLD:
            best = release
    if best is None:
        return None
    retired = sum(n for level, n in levels if floor < level <= best)
    return best, retired


def render(
    counts: dict[tuple[int, int, int], int],
    levels: list[tuple[Release, int]],
    floor: Release,
    unparsed: int = 0,
) -> str:
    total = sum(counts.values())

    def flag(percent: float) -> str:
        return f"under {THRESHOLD:g}%" if percent < THRESHOLD else ""

    out = ["## Home Assistant analytics", "", f"Opted-in installs: {total}", ""]
    if unparsed:
        out += [
            f"{unparsed} further installs had unparsable version keys and "
            "are not counted in the shares.",
            "",
        ]
    out += ["### Compat levels", ""]
    out += ["| Level | Markers | Installs below | |", "|---|---|---|---|"]
    for (y, m), n in levels:
        pct = share_below(counts, (y, m))
        out.append(f"| {y}.{m} | {n} | {pct:.2f}% | {flag(pct)} |")
    out += [
        "",
        "### Years",
        "",
        "| Year | Share | Installs below | |",
        "|---|---|---|---|",
    ]
    for year in sorted({y for y, _, _ in counts}):
        share = 100.0 * sum(n for (y, _, _), n in counts.items() if y == year) / total
        pct = share_below(counts, (year, 1))
        note = flag(pct)
        out.append(f"| {year} | {share:.2f}% | {pct:.2f}% | {note} |")
    out += ["", "### Versions", "", "| Version | Share |", "|---|---|"]
    for (y, m, p), n in sorted(counts.items(), reverse=True):
        out.append(f"| {y}.{m}.{p} | {100.0 * n / total:.2f}% |")
    found = candidate(counts, levels, floor)
    out.append("")
    if found:
        (y, m), retired = found
        out.append(
            f"Candidate minimum: {y}.{m}.0 (under {THRESHOLD:g}% of installs "
            "below it); "
            f"it retires {retired} compat markers."
        )
    else:
        out.append(
            f"Candidate minimum: none; current minimum {floor[0]}.{floor[1]} stays."
        )
    return "\n".join(out) + "\n"


def report() -> str:
    try:
        with urllib.request.urlopen(URL, timeout=30) as response:
            data = json.load(response)
        counts = parse_versions(data)
        return render(
            counts,
            compat_markers.list_markers(ROOT),
            compat_markers.minimum(ROOT),
            unparsed_installs(data),
        )
    except Exception as err:  # report-only: never fail the job
        return f"## Home Assistant analytics\n\nNo report this week: {err!r}\n"


def main() -> int:
    text = report()
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(text)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
