"""Tests for MyClimate stream framing."""

import unittest

from myclimate import messages
from myclimate.messages import MessageFramer

MESSAGE_ONE = b"<myclimate><response>discovery</response></myclimate>"
MESSAGE_TWO = b"<myclimate><response>installation</response></myclimate>"


class TestMessageFramer(unittest.TestCase):
    """Verify that the framer emits complete XML documents."""

    def setUp(self):
        self.framer = MessageFramer()

    def test_complete_message(self):
        self.assertEqual(self.framer.feed(MESSAGE_ONE), [MESSAGE_ONE])

    def test_fragmented_message(self):
        split_at = 20

        self.assertEqual(self.framer.feed(MESSAGE_ONE[:split_at]), [])
        self.assertEqual(self.framer.feed(MESSAGE_ONE[split_at:]), [MESSAGE_ONE])

    def test_message_split_across_three_feeds(self):
        self.assertEqual(self.framer.feed(MESSAGE_ONE[:10]), [])
        self.assertEqual(self.framer.feed(MESSAGE_ONE[10:30]), [])
        self.assertEqual(self.framer.feed(MESSAGE_ONE[30:]), [MESSAGE_ONE])

    def test_concatenated_messages(self):
        self.assertEqual(
            self.framer.feed(MESSAGE_ONE + MESSAGE_TWO), [MESSAGE_ONE, MESSAGE_TWO]
        )

    def test_newline_between_messages(self):
        result = self.framer.feed(MESSAGE_ONE + b"\n" + MESSAGE_TWO + b"\n")

        self.assertEqual(result, [MESSAGE_ONE, MESSAGE_TWO])
        self.assertEqual(self.framer._buffer, b"")

    def test_trailing_newline_before_next_chunk(self):
        result = self.framer.feed(MESSAGE_ONE + b"\n")
        result += self.framer.feed(MESSAGE_TWO + b"\n")

        self.assertEqual(result, [MESSAGE_ONE, MESSAGE_TWO])
        self.assertEqual(self.framer._buffer, b"")

    def test_complete_message_followed_by_fragment(self):
        split_at = 24

        self.assertEqual(
            self.framer.feed(MESSAGE_ONE + MESSAGE_TWO[:split_at]), [MESSAGE_ONE]
        )
        self.assertEqual(self.framer.feed(MESSAGE_TWO[split_at:]), [MESSAGE_TWO])

    def test_junk_before_message(self):
        with self.assertLogs(messages._LOGGER, level="WARNING") as logs:
            result = self.framer.feed(b"\r\n\x00noise" + MESSAGE_ONE)

        self.assertEqual(result, [MESSAGE_ONE])
        output = "\n".join(logs.output)
        self.assertIn("repr=b'\\x00noise'", output)
        self.assertIn("hex=00 6e 6f 69 73 65", output)

    def test_message_cut_short_before_the_next(self):
        with self.assertLogs(messages._LOGGER, level="WARNING"):
            result = self.framer.feed(MESSAGE_ONE[:20] + MESSAGE_TWO)
        self.assertEqual(result, [MESSAGE_TWO])

    def test_oversized_message_without_end_tag_is_discarded(self):
        framer = MessageFramer(max_size=100)

        with self.assertLogs(messages._LOGGER, level="WARNING"):
            self.assertEqual(framer.feed(b"<myclimate>" + b"x" * 200), [])

        self.assertEqual(framer.feed(MESSAGE_ONE), [MESSAGE_ONE])

    def test_oversized_junk_without_start_tag_is_discarded(self):
        framer = MessageFramer(max_size=100)

        with self.assertLogs(messages._LOGGER, level="WARNING"):
            self.assertEqual(framer.feed(b"x" * 200), [])

        self.assertEqual(framer.feed(MESSAGE_ONE), [MESSAGE_ONE])

    def test_empty_feed(self):
        self.assertEqual(self.framer.feed(b""), [])


if __name__ == "__main__":
    unittest.main()
