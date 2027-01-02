"""Every reason a command can fail with has a translated message.

Home Assistant looks the message up by the reason's value, so a reason
without an `exceptions` entry in strings.json would show as a bare key.
Stdlib only: the JSON file is read as text.
"""

import json
import unittest
from pathlib import Path

from myclimate.errors import CommandFailure, InvalidCommandReason

STRINGS = (
    Path(__file__).parents[2]
    / "custom_components"
    / "bonaire_myclimate"
    / "strings.json"
)


class ErrorStringsTest(unittest.TestCase):
    def test_every_reason_has_a_message(self) -> None:
        exceptions = json.loads(STRINGS.read_text(encoding="utf-8"))["exceptions"]
        reasons = [*InvalidCommandReason, *CommandFailure]
        missing = [reason.value for reason in reasons if reason.value not in exceptions]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
