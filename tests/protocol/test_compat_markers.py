"""Fallbacks for older Home Assistant must go once they are unused.

Every fallback carries a comment `compat(YYYY.M): <what to delete>` where it
lives; once hacs.json's minimum is that release or later, the test below
fails and lists every such place. The scanner is tests/compat_markers.py.

Stdlib only: nothing from Home Assistant is imported.
"""

import json
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.compat_markers import (
    ROOT,
    Marker,
    describe_gaps,
    expired,
    list_markers,
    minimum,
    pinned_legs,
    pinned_versions,
    scan,
    untested_old_sides,
)


class TestMarkers(unittest.TestCase):
    def test_no_fallback_older_than_the_minimum(self) -> None:
        markers, _ = scan()
        floor = minimum()
        gone = expired(markers, floor)
        self.assertFalse(
            gone,
            f"hacs.json's minimum is {floor[0]}.{floor[1]}, so these "
            "fallbacks are never used; delete each as it says:\n"
            + "\n".join(map(str, gone)),
        )

    def test_markers_are_well_formed(self) -> None:
        markers, malformed = scan()
        self.assertTrue(markers, "no compat markers found: is SCANNED right?")
        self.assertFalse(
            malformed,
            "a marker is a comment of the form compat(YYYY.M): what to delete\n"
            + "\n".join(malformed),
        )


class TestMechanism(unittest.TestCase):
    """The scan, on a tree of its own (the sample markers are built here, so
    this file holds none)."""

    def tree(self, files: dict[str, str], floor: str) -> Path:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "hacs.json").write_text(json.dumps({"homeassistant": floor}))
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return root

    def test_expires_at_and_after_its_release(self) -> None:
        tag = "# " + "compat({}): drop it"
        root = self.tree(
            {
                "custom_components/a.py": f"x = 1\ny = 2  {tag.format('2024.4')}\n",
                "tests/b.py": tag.format("2024.12") + "\n",
                ".github/workflows/ci.yml": "  " + tag.format("2024.3") + "\n",
                "pyproject.toml": tag.format("2025.1") + "\n",
                "docs/c.py": tag.format("2020.1") + "\n",  # not scanned
            },
            floor="2024.4.1",
        )
        markers, malformed = scan(root)
        self.assertEqual(malformed, [])
        self.assertEqual(len(markers), 4)
        self.assertEqual(
            sorted(str(marker) for marker in expired(markers, minimum(root))),
            [
                ".github/workflows/ci.yml:1: compat(2024.3): drop it",
                "custom_components/a.py:2: compat(2024.4): drop it",
            ],
        )
        self.assertEqual(
            [str(marker) for marker in expired(markers, (2024, 3))],
            [".github/workflows/ci.yml:1: compat(2024.3): drop it"],
        )
        self.assertEqual(expired(markers, (2024, 2)), [])

    def test_months_compare_as_numbers(self) -> None:
        marker = Marker("a.py:1", (2024, 10), "x")
        self.assertEqual(expired([marker], (2024, 9)), [])
        self.assertEqual(expired([marker], (2024, 10)), [marker])
        self.assertEqual(expired([marker], (2025, 1)), [marker])

    def test_malformed_marker_reported(self) -> None:
        root = self.tree(
            {
                "tests/a.py": "x = 1  # " + "compat(2024): no month\n",
                "tests/b.py": "x = 1  # " + "compat(2024.13): no such month\n",
            },
            floor="2024.1.0",
        )
        markers, malformed = scan(root)
        self.assertEqual(markers, [])
        self.assertEqual(len(malformed), 2)
        self.assertTrue(malformed[0].startswith("tests/a.py:1: "))
        self.assertTrue(malformed[1].startswith("tests/b.py:1: "))

    def test_markers_counted_per_release(self) -> None:
        root = self.tree(
            {
                "tests/a.py": "x = 1  # " + "compat(2025.3): one\n",
                "tests/b.py": "x = 1  # " + "compat(2024.12): two\n",
                "tests/c.py": "x = 1  # " + "compat(2025.3): three\n",
            },
            floor="2024.1.0",
        )
        self.assertEqual(list_markers(root), [((2024, 12), 1), ((2025, 3), 2)])


class TestOldSides(unittest.TestCase):
    """The check the latest Home Assistant leg runs (test_compat.py) with
    its installed release; here with releases given."""

    def marker(self, where: str, release: tuple[int, int]) -> Marker:
        return Marker(where, release, "drop it")

    def test_latest_covers_the_old_side_until_it_passes(self) -> None:
        native = self.marker("custom_components/climate.py:1", (2026, 11))
        legs = {(2024, 4), (2026, 9)}
        floor = (2024, 4)
        self.assertEqual(untested_old_sides([native], legs, (2026, 10), floor), {})
        gaps = untested_old_sides([native], legs, (2026, 12), floor)
        self.assertEqual(gaps, {(2026, 10): [native]})
        self.assertIn('{ha: "2026.10"', describe_gaps(gaps, (2026, 12)))
        self.assertIn("climate.py:1", describe_gaps(gaps, (2026, 12)))
        legs.add((2026, 10))
        self.assertEqual(untested_old_sides([native], legs, (2026, 12), floor), {})

    def test_january_needs_december(self) -> None:
        marker = self.marker("tests/a.py:1", (2025, 1))
        gaps = untested_old_sides([marker], set(), (2025, 2), (2024, 4))
        self.assertEqual(list(gaps), [(2024, 12)])

    def test_ignores_ci_markers_and_expired_fallbacks(self) -> None:
        leg = self.marker(".github/workflows/ci.yml:1", (2025, 1))
        old = self.marker("custom_components/a.py:1", (2024, 4))
        self.assertEqual(
            untested_old_sides([leg, old], set(), (2026, 12), (2024, 4)), {}
        )

    def test_repository_legs_cover_every_fallback_today(self) -> None:
        # Holds while the latest leg is below every fallback it covers; the
        # latest leg re-checks with its installed release.
        markers, _ = scan()
        floor = minimum()
        newest = max(pinned_legs())
        self.assertEqual(untested_old_sides(markers, pinned_legs(), newest, floor), {})


class TestMinimum(unittest.TestCase):
    def test_ci_tests_the_minimum(self) -> None:
        hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
        floor = str(hacs["homeassistant"])
        self.assertIn(floor, pinned_versions(), "ci.yml needs a leg on it")

    def test_readme_states_minimum(self) -> None:
        hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
        floor = str(hacs["homeassistant"])
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        stated = f"Home Assistant {floor} or newer"
        self.assertTrue(stated in readme, f"README.md must say {stated!r}")
        # Stated once, so no other sentence can go stale: elsewhere the
        # README links to the "Supported Home Assistant versions" section.
        versions = re.findall(r"\b20\d\d\.\d+\.\d+\b", readme)
        self.assertEqual(versions, [floor], "full versions in README.md")


if __name__ == "__main__":
    unittest.main()
