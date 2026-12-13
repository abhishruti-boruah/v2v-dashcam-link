"""Regression tests for malformed timestamps at the fusion boundary."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "04_V2V_Communication"))
from cooperative_fusion import fuse_reports


class FusionTimestampTests(unittest.TestCase):
    def result(self, timestamp):
        packet = {
            "message_id": "peer-01", "event_id": "target",
            "sender": "VEHICLE_02", "hazard_type": "POTHOLE_AHEAD",
            "sent_at_s": timestamp,
        }
        return next(fuse_reports({}, [packet], 10))

    def test_invalid_timestamps_are_rejected_without_crashing(self):
        for value in (None, "", "9.5", True, False, float("nan"),
                      float("inf"), -float("inf"), 10**1000):
            with self.subTest(timestamp_type=type(value).__name__, value=repr(value)[:30]):
                row = self.result(value)
                self.assertEqual(row["fusion_status"], "INSUFFICIENT_EVIDENCE")
                self.assertEqual(row["remote_age_s"], "")

    def test_valid_boundary_and_stale_reports(self):
        for timestamp in (10, 9.5, 8):
            self.assertEqual(self.result(timestamp)["fusion_status"],
                             "REMOTE_REPORT_NOT_CORROBORATED_LOCALLY")
        self.assertEqual(self.result(7.9)["fusion_status"], "STALE_REMOTE_REPORT")
        self.assertEqual(self.result(11)["fusion_status"], "INSUFFICIENT_EVIDENCE")


if __name__ == "__main__":
    unittest.main()
