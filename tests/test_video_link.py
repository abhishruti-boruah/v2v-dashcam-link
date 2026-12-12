"""Exercise the real video sources and UDP endpoints without opening a window."""

from concurrent.futures import CancelledError
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import v2v_demo
from motion_analysis import motion_rows, write_motion_report
from video_clips import CLIPS, CameraPlayback, prepare_clip
from video_hazards import HAZARDS, CameraEvidence, visible, write_camera_events
from road_detection import Tracker
from video_peer import VideoPeer


class VideoLinkTests(unittest.TestCase):
    def setUp(self):
        self.logs = Path(self.enterContext(TemporaryDirectory()))
        self.clock = self.enterContext(patch("video_peer.monotonic", return_value=100.0))

    def endpoint(self, number, kind, host=None):
        camera = CameraPlayback(kind)
        self.addCleanup(camera.close)
        peer = VideoPeer(number, camera, self.logs / f"{number}.jsonl",
                         bind="127.0.0.1", port=0, host=host)
        self.addCleanup(peer.close)
        return peer

    def pair(self, first, second):
        self.host = self.endpoint(1, first)
        self.address = self.host.connection.getsockname()
        self.guest = self.endpoint(2, second, self.address)
        self.advance(0.5)
        self.assertTrue(self.guest.connected and self.host.connected)
        self.host.control(True)

    def advance(self, seconds):
        for _ in range(round(seconds * 10)):
            self.clock.return_value += 0.1
            self.host.update()
            self.guest.update()

    def test_alerts_follow_frames_in_both_directions(self):
        self.pair("vehicle", "pedestrian")
        self.advance(3.0)
        self.assertFalse(self.host.sent or self.guest.sent)
        self.advance(2.0)
        first = next(iter(self.host.sent.values()))
        self.assertEqual(first["frame"], 107)
        self.assertEqual(first["clip"], "vehicle")
        self.assertEqual(set(self.host.sent), set(self.guest.received))
        self.assertEqual([(packet["object_type"], packet["frame"]) for packet in self.host.received.values()],
                         [("car", 86), ("person", 101)])

        self.host.control(False)
        self.advance(3.0)
        self.assertFalse(self.guest.playing)
        self.assertAlmostEqual(self.host.position, 5.0)
        self.host.control(True)
        self.advance(15.0)
        self.assertEqual(self.host.camera.frame, 240)
        self.assertEqual(self.guest.camera.frame, 466)
        self.assertEqual(len(self.host.received), 3)
        self.assertEqual(self.guest.delivered, set(self.host.received))
        self.assertEqual(self.host.delivered, set(self.guest.received))
        self.assertTrue(all(report["clip"] == "pedestrian" for report in self.host.received.values()))

    def test_bad_stale_duplicate_and_previous_playback_alerts(self):
        self.pair("pothole", "vehicle")
        self.advance(1.2)
        first = next(iter(self.host.sent.values()))
        self.assertEqual(first["frame"], 23)
        now = self.clock.return_value
        self.guest.process(first, self.address, now)
        self.assertEqual(len(self.guest.received), 1)
        other_id = f"{self.host.session}-1-{first['hazard_type']}-999"
        other = {**first, "track_id": 999, "message_id": other_id, "event_id": other_id}
        for bad in ({"echo": now - 3}, {"confidence": -1}, {"confidence": 0.3}, {"frame": 0},
                    {"sender": 2}, {"bbox_px": []}, {"object_type": "person"}, {"object_type": []}):
            self.guest.process({**other, **bad}, self.address, now)
        self.assertEqual(len(self.guest.received), 1)
        self.host.control(True, replay=True)
        self.advance(0.3)
        self.guest.process(first, self.address, self.clock.return_value)
        self.assertFalse(self.guest.received)
        self.advance(10.0)
        self.assertEqual(len(self.guest.received), 17)
        self.assertEqual(self.host.delivered, set(self.guest.received))
        self.assertNotIn(first["message_id"], self.guest.received)

    def test_three_classes_at_once_do_not_overwrite_each_other(self):
        self.pair("vehicle", "pothole")
        # Frame fixture with matching numeric IDs, as two separate detectors might produce.
        camera = self.host.camera
        for number in (2, 3):
            camera.tracks[number] = [
                {"vehicle_type": label, "movement": "APPARENTLY_CLOSING", "frame_number": number,
                 "confidence": 0.87, "track_id": 77, "center_x": 625, "x_min": 550, "x_max": 700,
                 "y_min": 280, "y_max": 470} for label in ("car", "person", "pothole")
            ]
        self.advance(0.5)
        reports = list(self.guest.received.values())
        self.assertEqual(len(reports), 3)
        self.assertEqual({packet["frame"] for packet in reports}, {3})
        self.assertEqual({packet["hazard_type"] for packet in reports}, set(HAZARDS.values()))
        self.assertEqual(self.host.delivered, set(self.guest.received))

    def test_damaged_road_warns_once_when_the_distant_van_approaches(self):
        self.pair("pothole", "pedestrian")
        camera = self.host.camera
        self.advance(6.3)
        self.assertEqual(set(camera.counts), set(HAZARDS))
        self.assertEqual({packet["object_type"] for packet in self.guest.received.values()}, {"pothole"})
        self.assertEqual({packet["object_type"] for packet in self.host.received.values()}, {"person", "car"})

        self.advance(4.0)
        vehicles = [p for p in self.guest.received.values() if p["hazard_type"] == HAZARDS["vehicle"]]
        self.assertEqual([(p["sender"], p["receiver"], p["track_id"], p["frame"]) for p in vehicles],
                         [(1, 2, 116, 226)])
        self.assertEqual(vehicles[0]["video_time_s"], 9.375)
        self.assertIn(vehicles[0]["message_id"], self.host.delivered)
        self.assertEqual(camera.frame, 240)
        van = next(row for row in camera.tracks[240] if row["track_id"] == "116")
        self.assertTrue(camera.evidence.warned(van))

    def test_offline_report_agrees_with_video_on_approaching_van(self):
        tracks = self.logs / "damaged_road_tracks.csv"
        tracks.write_bytes(CLIPS["pothole"].tracks.read_bytes())
        with patch("builtins.print"):
            report = write_camera_events(write_motion_report(tracks), 1280, 720)
        with report.open(encoding="utf-8") as stream:
            vehicles = [r for r in csv.DictReader(stream) if r["hazard_type"] == HAZARDS["vehicle"]]
        self.assertEqual([(r["track_id"], r["first_evidence_frame"], r["trigger_frame"]) for r in vehicles],
                         [("116", "225", "226")])

    def test_early_approach_requires_persistent_central_growth_and_downward_motion(self):
        def approach(center=500, start=80, downward=3, increment=3, missed=0, confidence=0.8):
            evidence = CameraEvidence(1000, 800)
            tracks = []
            for i in range(7):
                if i + 1 == missed:
                    continue
                size = start + i * increment
                bottom = 230 + downward * i
                tracks.append(dict(frame_number=i + 1, track_id=5, vehicle_type="car" if i % 2 else "truck",
                                   confidence=confidence, x_min=center - size / 2, x_max=center + size / 2,
                                   y_min=bottom - size, y_max=bottom))
            return [event for row in motion_rows(tracks) if (event := evidence.observe(row))]

        self.assertEqual([e["trigger_frame"] for e in approach()], [7])
        self.assertFalse(approach(center=300))
        self.assertFalse(approach(start=25))
        self.assertFalse(approach(downward=0))
        self.assertFalse(approach(increment=1))
        self.assertFalse(approach(increment=-2))
        self.assertFalse(approach(missed=4))
        self.assertFalse(approach(confidence=0.4))

    def test_imported_file_runs_both_detectors_and_delivers_all_classes(self):
        # Newly encoded excerpts from all three cameras. No embedded predictions.
        path = Path(__file__).resolve().parents[1] / "Evaluation" / "mixed-road-test.mp4"
        clip = prepare_clip(path, self.logs)
        self.assertTrue(clip.key.startswith("user-"))
        with patch("video_clips.scan_video", side_effect=AssertionError("cache missed")):
            self.assertEqual(prepare_clip(path, self.logs), clip)
        self.pair("vehicle", clip)
        self.advance(11.0)
        self.assertEqual({packet["hazard_type"] for packet in self.host.received.values()}, set(HAZARDS.values()))
        self.assertEqual(set(self.guest.sent), set(self.host.received))
        self.assertEqual(set(self.guest.sent), self.guest.delivered)
        self.assertEqual(set(self.host.sent), self.host.delivered)
        self.assertTrue(all(packet["clip"] == clip.key for packet in self.host.received.values()))

    def test_confidence_position_motion_and_persistence_gate_warnings(self):
        evidence = CameraEvidence(100, 100)
        base = dict(x_min=40, x_max=60, center_x=50, y_max=80, track_id=1, confidence=0.9)
        for frame in range(1, 6):
            row = dict(base, frame_number=frame)
            self.assertIsNone(evidence.observe(dict(row, vehicle_type="car", movement="SIZE_STABLE")))
            self.assertIsNone(evidence.observe(dict(row, vehicle_type="person", x_min=5, x_max=15)))
            self.assertIsNone(evidence.observe(dict(row, vehicle_type="pothole", confidence=0.3)))
        for frame in (6, 8, 9, 10):
            result = evidence.observe(dict(base, frame_number=frame, vehicle_type="person"))
            self.assertEqual(bool(result), frame == 9)

    def test_person_entering_from_either_side_warns_before_box_center_crosses(self):
        # Actual person #1 boxes from ALL_obs.mp4, frames 43 through 52.
        boxes = [
            (851, 184, 1039, 440), (854, 174, 1001, 437), (860, 165, 978, 433),
            (841, 159, 975, 432), (819, 157, 966, 440), (812, 158, 958, 450),
            (815, 160, 952, 458), (811, 166, 947, 469), (796, 172, 939, 475),
            (801, 174, 934, 475),
        ]
        for mirror in (False, True):
            evidence = CameraEvidence(1280, 720)
            events = []
            for frame, (left, top, right, bottom) in enumerate(boxes, 43):
                if mirror:
                    left, right = 1280 - right, 1280 - left
                row = dict(frame_number=frame, track_id=1, vehicle_type="person", confidence=0.88,
                           x_min=left, y_min=top, x_max=right, y_max=bottom)
                if event := evidence.observe(row):
                    events.append((event["first_evidence_frame"], event["trigger_frame"]))
            self.assertEqual(events, [(48, 49)])
            self.assertTrue(evidence.warned(row))

    def test_roadside_pedestrian_requires_inward_motion_overlap_and_continuity(self):
        def check(centers, height=300, weak_frame=None):
            evidence = CameraEvidence(1000, 600)
            for frame, x in enumerate(centers):
                row = dict(frame_number=frame, track_id=1, vehicle_type="person",
                           confidence=0.4 if frame == weak_frame else 0.9,
                           x_min=x-50, x_max=x+50, y_min=400-height, y_max=400)
                self.assertIsNone(evidence.observe(row))

        check([680] * 10)  # Close to the boundary but stationary.
        check(range(658, 690, 4))  # Moving away.
        check(range(750, 718, -4))  # Entirely outside.
        check(range(690, 658, -4), height=90)  # Small distant box.
        check(range(690, 658, -4), weak_frame=4)  # Insufficient continuous evidence.

    def test_overlapping_objects_keep_independent_track_ids(self):
        tracker = Tracker()
        boxes = [(label, 0.9, (10, 20, 40, 50)) for label in ("car", "person", "pothole")]
        first = {row[2]: row[1] for row in tracker.update(1, boxes)}
        second = {row[2]: row[1] for row in tracker.update(2, reversed(boxes))}
        self.assertEqual(len(set(first.values())), 3)
        self.assertEqual(first, second)

    def test_camera_hood_is_excluded_from_view_and_alerts(self):
        hood = dict(vehicle_type="car", x_min=4, x_max=98, y_min=85, y_max=99)
        self.assertFalse(visible(hood, 100, 100))
        self.assertTrue(visible(dict(hood, y_min=30), 100, 100))
        self.assertTrue(visible(dict(hood, vehicle_type="pothole"), 100, 100))

    def test_cancelled_scan_leaves_no_reusable_partial_results(self):
        path = Path(__file__).resolve().parents[1] / "Evaluation" / "mixed-road-test.mp4"

        def cancel(frame, total):
            if frame == 1:
                raise CancelledError()

        with self.assertRaises(CancelledError):
            prepare_clip(path, self.logs, progress=cancel)
        self.assertFalse(list(self.logs.glob("*.csv")))
        self.assertFalse(list(self.logs.glob("*.sha256")))
