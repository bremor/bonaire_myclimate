"""The analytics report script (stdlib only)."""

import os
import tempfile
import unittest
from unittest import mock

from script import analytics_report as ar

SAMPLE = {
    "versions": {
        "2026.12.3": 600,
        "2026.12.0b1": 10,
        "2026.1.0": 300,
        "2025.6.1": 80,
        "2024.4.1": 5,
        "bogus": 9,
        "2026.13.0": 9,
        "2026.2.0": "x",
    }
}
LEVELS = [((2024, 5), 2), ((2025, 3), 1)]


class AnalyticsReportTest(unittest.TestCase):
    def test_parse_ignores_malformed_and_merges_betas(self) -> None:
        counts = ar.parse_versions(SAMPLE)
        self.assertEqual(counts[(2026, 12, 0)], 10)
        self.assertEqual(counts[(2026, 12, 3)], 600)
        self.assertEqual(len(counts), 5)

    def test_parse_rejects_bad_format(self) -> None:
        with self.assertRaises(ValueError):
            ar.parse_versions({"versions": {"x": 1}})
        with self.assertRaises(ValueError):
            ar.parse_versions([])

    def test_share_below(self) -> None:
        counts = ar.parse_versions(SAMPLE)
        total = 995
        self.assertAlmostEqual(ar.share_below(counts, (2024, 5)), 500 / total)
        self.assertAlmostEqual(ar.share_below(counts, (2026, 1)), 8500 / total)

    def test_candidate_and_render(self) -> None:
        counts = ar.parse_versions(SAMPLE)
        found = ar.candidate(counts, LEVELS, (2024, 4))
        self.assertEqual(found, ((2025, 3), 3))
        text = ar.render(counts, LEVELS, (2024, 4))
        self.assertLess(text.index("Compat levels"), text.index("### Years"))
        self.assertLess(text.index("### Years"), text.index("### Versions"))
        self.assertIn("under 3%", text)
        self.assertIn("retires 3 compat markers", text)
        self.assertLess(text.index("2026.12.3"), text.index("2024.4.1"))

    def test_retired_counts_only_above_the_floor(self) -> None:
        counts = ar.parse_versions(SAMPLE)
        levels = [((2024, 3), 7), *LEVELS]
        self.assertEqual(ar.candidate(counts, levels, (2024, 4)), ((2025, 3), 3))

    def test_no_candidate(self) -> None:
        counts = ar.parse_versions({"versions": {"2024.4.1": 50, "2026.1.0": 50}})
        self.assertIsNone(ar.candidate(counts, LEVELS, (2024, 4)))
        text = ar.render(counts, LEVELS, (2024, 4))
        self.assertIn("Candidate minimum: none", text)

    def test_unparsed_installs_noted(self) -> None:
        self.assertEqual(ar.unparsed_installs(SAMPLE), 18)
        counts = ar.parse_versions(SAMPLE)
        self.assertIn("18 further installs", ar.render(counts, LEVELS, (2024, 4), 18))
        self.assertNotIn("further installs", ar.render(counts, LEVELS, (2024, 4)))

    def test_unparsed_note_is_its_own_paragraph(self) -> None:
        counts = ar.parse_versions(SAMPLE)
        lines = ar.render(counts, LEVELS, (2024, 4), 18).splitlines()
        note = next(i for i, line in enumerate(lines) if "further installs" in line)
        self.assertEqual(lines[note - 1], "")
        self.assertTrue(lines[note - 2].startswith("Opted-in installs"))
        self.assertEqual(lines[note + 1], "")
        self.assertEqual(lines[note + 2], "### Compat levels")

    def test_report_download_failure_is_a_note(self) -> None:
        with mock.patch.object(ar.urllib.request, "urlopen", side_effect=OSError("x")):
            self.assertIn("No report this week", ar.report())

    def test_main_writes_step_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "summary.md")
            env = {"GITHUB_STEP_SUMMARY": path}
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(ar, "report", return_value="hello\n"),
            ):
                self.assertEqual(ar.main(), 0)
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "hello\n")


if __name__ == "__main__":
    unittest.main()
