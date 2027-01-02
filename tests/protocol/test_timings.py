"""The default reconnect schedule."""

import unittest

from myclimate.timings import Timings


class TestReconnectInterval(unittest.TestCase):
    def test_default_steps(self):
        # At once (one discovery timeout apart) for 2 minutes, then every
        # 30 s, then every 60 s from 5 minutes on, and never slower.
        timings = Timings()
        self.assertEqual(timings.discovery_timeout, 10.0)
        for failing_for, interval in [
            (0.0, 10.0),
            (119.9, 10.0),
            (120.0, 30.0),
            (299.9, 30.0),
            (300.0, 60.0),
            (86_400.0, 60.0),
        ]:
            with self.subTest(failing_for=failing_for):
                self.assertEqual(timings.reconnect_interval(failing_for), interval)

    def test_never_closer_than_a_discovery_timeout(self):
        timings = Timings(discovery_timeout=45.0)
        self.assertEqual(timings.reconnect_interval(150.0), 45.0)
        self.assertEqual(timings.reconnect_interval(300.0), 60.0)


if __name__ == "__main__":
    unittest.main()
