"""Scanner for the `compat(YYYY.M)` fallback markers (stdlib only).

Every fallback for older Home Assistant carries a comment
`compat(YYYY.M): <what to delete>` where it lives (code, tests, CI legs,
tool settings), YYYY.M being the release that made it unnecessary. The
marker test (tests/protocol/test_compat_markers.py), the CI-leg check
(tests/integration/test_compat.py) and the analytics report
(script/analytics_report.py) use this module.
Nothing from Home Assistant is imported; files are read as text.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).parents[1]
# Where fallbacks live, relative to the repository root.
SCANNED = ("custom_components", "tests", ".github/workflows", "pyproject.toml")
SUFFIXES = {".py", ".yml", ".yaml", ".toml"}

MARKER = re.compile(r"#\s*compat\((\d{4})\.(\d{1,2})\):\s*(\S.*)")
# A comment that starts like a marker, to catch a malformed one.
LOOSE = re.compile(r"#\s*compat\b")


@dataclass(frozen=True)
class Marker:
    where: str
    release: tuple[int, int]
    text: str

    def __str__(self) -> str:
        year, month = self.release
        return f"{self.where}: compat({year}.{month}): {self.text}"


def minimum(root: Path = ROOT) -> tuple[int, int]:
    """hacs.json's minimum as (year, month): '2024.4.1' -> (2024, 4)."""
    hacs = json.loads((root / "hacs.json").read_text(encoding="utf-8"))
    year, month = str(hacs["homeassistant"]).split(".")[:2]
    return int(year), int(month)


def _files(root: Path) -> list[Path]:
    found: list[Path] = []
    for name in SCANNED:
        path = root / name
        if path.is_file():
            found.append(path)
        elif path.is_dir():
            found += sorted(p for p in path.rglob("*") if p.suffix in SUFFIXES)
    return found


def scan(root: Path = ROOT) -> tuple[list[Marker], list[str]]:
    """Every marker under `root`, and the lines that look like a bad one."""
    markers: list[Marker] = []
    malformed: list[str] = []
    for path in _files(root):
        lines = path.read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines, start=1):
            where = f"{path.relative_to(root).as_posix()}:{number}"
            match = MARKER.search(line)
            if match and 1 <= int(match.group(2)) <= 12:
                year, month, text = match.groups()
                markers.append(Marker(where, (int(year), int(month)), text))
            elif match or LOOSE.search(line):
                malformed.append(f"{where}: {line.strip()}")
    return markers, malformed


def expired(markers: list[Marker], floor: tuple[int, int]) -> list[Marker]:
    return [marker for marker in markers if marker.release <= floor]


# The Home Assistant releases CI pins, e.g. ha_version: "2024.4.1".
PINNED = re.compile(r'ha_version:\s*"(\d{4}\.\d{1,2}\.\d+)"')


def pinned_versions(root: Path = ROOT) -> set[str]:
    text = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    return set(PINNED.findall(text))


# The pinned Home Assistant legs in CI, e.g. {ha: "2024.10", ...}.
LEG = re.compile(r'\{\s*ha:\s*"(\d{4})\.(\d{1,2})"')
# Fallbacks in the integration and its tests; CI's own markers are legs.
CODE = ("custom_components/", "tests/")


def pinned_legs(root: Path = ROOT) -> set[tuple[int, int]]:
    text = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    return {(int(year), int(month)) for year, month in LEG.findall(text)}


def month_before(release: tuple[int, int]) -> tuple[int, int]:
    year, month = release
    return (year, month - 1) if month > 1 else (year - 1, 12)


def untested_old_sides(
    markers: list[Marker],
    legs: set[tuple[int, int]],
    installed: tuple[int, int],
    floor: tuple[int, int],
) -> dict[tuple[int, int], list[Marker]]:
    """Fallbacks no CI leg runs the old side of, by the leg each needs.

    The latest leg runs the old side of a fallback until its release
    reaches the fallback's; from then the month before needs a pinned leg.
    """
    gaps: dict[tuple[int, int], list[Marker]] = {}
    for marker in markers:
        if not marker.where.startswith(CODE):
            continue
        if floor < marker.release <= installed:
            needed = month_before(marker.release)
            if needed not in legs:
                gaps.setdefault(needed, []).append(marker)
    return gaps


def describe_gaps(
    gaps: dict[tuple[int, int], list[Marker]], installed: tuple[int, int]
) -> str:
    lines = [
        f"Home Assistant {installed[0]}.{installed[1]} has passed these "
        "fallbacks, so no CI leg runs their old side. Add to ci.yml's "
        "matrix, with the test-plugin version that this update replaced in "
        "requirements_test.txt:"
    ]
    for (year, month), markers in sorted(gaps.items()):
        lines.append(f'  - {{ha: "{year}.{month}", plugin: "<replaced>", ...}}')
        lines += [f"      for {marker}" for marker in markers]
    return "\n".join(lines)


def list_markers(root: Path = ROOT) -> list[tuple[tuple[int, int], int]]:
    """[(release, marker count)] for every release in use, oldest first."""
    markers, _ = scan(root)
    counts: dict[tuple[int, int], int] = {}
    for marker in markers:
        counts[marker.release] = counts.get(marker.release, 0) + 1
    return sorted(counts.items())
