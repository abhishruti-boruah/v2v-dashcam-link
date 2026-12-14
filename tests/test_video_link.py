"""Exercise the real video sources and UDP endpoints without opening a window."""

from concurrent.futures import CancelledError
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import numpy as np
import cv2

import v2v_demo
from motion_analysis import motion_rows, write_motion_report
from video_clips import CLIPS, CameraPlayback, prepare_clip, project_videos, recording_sets
from video_hazards import HAZARDS, CameraEvidence, visible, write_camera_events
from road_detection import Detector, Tracker
from video_peer import VideoPeer
from video_review import alert_rows, export_rows, observation_rows, preview_frame


class RecordingSetTests(unittest.TestCase):
    def test_project_sets_map_every_camera_to_its_file(self):
        folder = Path(__file__).resolve().parents[1] / "Videos"
        paths = project_videos(folder)
        pairs = recording_sets(folder, paths, 2)
        triples = recording_sets(folder, paths, 3)
        self.assertIn("Ford_SameRoad", pairs)
        self.assertNotIn("data2_3veh", pairs)
        self.assertNotIn("data3_2veh", triples)
        self.assertEqual([pairs["data3_2veh"][v].name for v in (1, 2)],
                         ["V1_Steady.mp4", "V2_Steady.mp4"])
        for name in ("data1_3veh", "data2_3veh"):
            self.assertEqual(set(triples[name]), {1, 2, 3})
            for v, path in triples[name].items():
                self.assertEqual(path.parent, folder / name)
                self.assertTrue(path.name.startswith(f"V{v}_"))
        self.assertNotIn(folder / "animated.mp4", paths)

    def test_discovery_keeps_nested_and_ambiguous_files_selectable(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        files = ["V1.mp4", "V2.mp4", "Day/Pair/V2.MOV", "Day/Pair/v1.mp4",
                 "Other/V1.mp4", "Other/V2.mp4", "Other/V2_extra.webm",
                 "Other/Class1_Vehicles.mp4", "Class1_Vehicles.mp4", "notes.txt"]
        for name in files:
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        paths = project_videos(folder)
        self.assertEqual(set(paths), {folder / name for name in files[:-2]})
        self.assertEqual(recording_sets(folder, paths, 2),
                         {"Day/Pair": {1: folder / "Day/Pair/v1.mp4", 2: folder / "Day/Pair/V2.MOV"}})
        self.assertFalse(recording_sets(folder, paths, 3))

    def test_switching_set_only_changes_local_cameras_and_defers_scanning(self):
        from video_link import VideoLinkApp
        app = VideoLinkApp.__new__(VideoLinkApp)
        app.fleet = True
        app.group = Mock(local=(3,))
        app.selected = {1: "vehicle", 2: "pedestrian", 3: "pothole"}
        app.set_picker = Mock()
        app.set_picker.get.return_value = "clips"
        app.sets = {"clips": {v: Path(f"V{v}.mp4") for v in (1, 2, 3)}}
        app.refresh_choices = Mock()
        app.address = Mock()
        app.address.get.return_value = "127.0.0.1"
        app.scan_videos = Mock()
        app.choose_set()
        app.scan_videos.assert_not_called()
        self.assertEqual(app.selected, {1: "vehicle", 2: "pedestrian", 3: Path("V3.mp4")})
        app.start()
        self.assertEqual(app.scan_videos.call_args.args[0], {3: Path("V3.mp4")})
        app.fleet, app.mode = False, 0
        app.choose_set()
        app.start()
        self.assertEqual(app.scan_videos.call_args.args[0], {1: Path("V1.mp4"), 2: Path("V2.mp4")})

    def test_lfs_placeholder_explains_how_to_download_the_clip(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        path = folder / "V1.mp4"
        path.write_bytes(b"version https://git-lfs.github.com/spec/v1\n")
        with self.assertRaisesRegex(ValueError, "git lfs pull"):
            prepare_clip(path, folder / "cache")


class VideoLinkTests(unittest.TestCase):
    def setUp(self):
        self.logs = Path(self.enterContext(TemporaryDirectory()))
        self.clock = self.enterContext(patch("video_peer.monotonic", return_value=100.0))

    def endpoint(self, number, kind, host=None, context="UNKNOWN"):
        camera = CameraPlayback(kind)
        self.addCleanup(camera.close)
        peer = VideoPeer(number, camera, self.logs / f"{number}.jsonl",
                         bind="127.0.0.1", port=0, host=host, road_context=context)
        self.addCleanup(peer.close)
        return peer

    def pair(self, first, second, *, host_context="UNKNOWN", guest_context="UNKNOWN"):
        self.host = self.endpoint(1, first, context=host_context)
        self.address = self.host.connection.getsockname()
        self.guest = self.endpoint(2, second, self.address, guest_context)
        self.advance(0.5)
        self.assertTrue(self.guest.connected and self.host.connected)
        self.host.control(True)

    def advance(self, seconds):
        for _ in range(round(seconds * 10)):
            self.clock.return_value += 0.1
            self.host.update()
            self.guest.update()

    def set_track(self, camera, label, scores):
        camera.tracks.clear()
        for frame, score in enumerate(scores, start=2):
            if score is None:
                continue
            camera.tracks[frame] = [dict(
                vehicle_type=label, frame_number=frame, track_id=29, confidence=score,
                center_x=camera.width // 2, x_min=camera.width // 2 - 40, x_max=camera.width // 2 + 40,
                y_min=200, y_max=camera.height * 3 // 4, movement="APPARENTLY_CLOSING",
            )]

    def test_stronger_evidence_upgrades_monitor_once_and_survives_replay(self):
        # V1's context is intentionally different. V2 chooses whether it needs updates.
        self.pair("vehicle", "pedestrian", host_context="SEPARATE", guest_context="V1_LEADS")
        self.set_track(self.host.camera, "person", [.5811, .5906, .5996, .6605, .6271, .8, .5, .9, .95])
        self.advance(.1)
        self.assertIsNone(self.guest.driver_warning)
        self.advance(.4)
        original, update = self.guest.received.values()
        self.assertEqual((original["frame"], update["frame"]), (3, 6))
        self.assertEqual(original["event_id"], update["event_id"])
        self.assertNotEqual(original["message_id"], update["message_id"])
        self.assertEqual((original["confidence"], update["confidence"]), (.5906, .6271))
        self.assertEqual(self.guest.driver_warning, update)
        self.assertEqual([d.action for d in self.guest.agent.decisions.values()], ["MONITOR", "WARN"])
        self.assertEqual(self.host.peer_decisions, self.guest.agent.decisions)
        self.assertEqual(self.host.delivered, set(self.guest.received))
        history = alert_rows([self.host, self.guest])
        self.assertEqual([(r["is_update"], r["receiver_action"]) for r in history],
                         [(True, "WARN"), (False, "MONITOR")])
        export_rows(self.logs / "updates.csv", history)
        with (self.logs / "updates.csv").open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r["is_update"] for r in rows], ["True", "False"])
        self.assertEqual({r["event_id"] for r in rows}, {original["event_id"]})
        self.host.control(False)
        self.advance(.6)
        self.guest.process(update, self.address, self.clock.return_value)
        self.advance(3.9)
        self.assertEqual(self.guest.driver_warning, update)
        self.advance(.6)
        self.assertIsNone(self.guest.driver_warning)
        self.assertEqual(len(self.guest.agent.decisions), 2)
        self.host.control(True, replay=True)
        self.advance(.5)
        self.assertEqual(len(self.guest.received), 2)
        self.assertNotEqual(self.guest.driver_warning["event_id"], original["event_id"])

    def test_reverse_update_needs_two_consecutive_strong_frames_in_path(self):
        self.pair("vehicle", "pothole", host_context="V2_LEADS")
        camera = self.guest.camera
        self.set_track(camera, "pothole", [.48, .42, .75, None, .79, .8, .73, .6, .85, .9])
        camera.tracks[7][0].update(x_min=0, x_max=40)
        self.advance(.8)
        first, update = self.host.received.values()
        self.assertEqual((first["frame"], update["frame"]), (3, 9))
        self.assertEqual(self.host.driver_warning, update)
        self.assertEqual(self.guest.delivered, set(self.host.received))

    def test_update_can_arrive_first_and_a_late_initial_packet_cannot_warn(self):
        self.pair("vehicle", "pedestrian", guest_context="V1_LEADS")
        self.set_track(self.host.camera, "person", [.55, .57, .7, .8])
        with patch.object(self.guest, "accept_alert"):
            self.advance(.25)
        first, update = self.host.sent.values()
        now = self.clock.return_value
        for changes in ({"confidence": .57}, {"is_update": 1}, {"evidence": "RAPID"},
                        {"echo": now - 3}, {"message_id": update["message_id"] + "-extra"}):
            self.guest.process({**update, **changes}, self.address, now)
        self.assertFalse(self.guest.received)
        self.guest.process(update, self.address, now)
        self.guest.process({**first, "confidence": .95}, self.address, now)
        self.assertEqual(len(self.guest.received), 1)
        self.advance(.6)  # Original is retried after the update was acknowledged.
        self.assertEqual(self.host.delivered, set(self.host.sent))
        self.assertEqual(self.guest.driver_warning, update)
        self.assertEqual([d.action for d in self.guest.agent.decisions.values()], ["WARN", "MONITOR"])

    def test_no_update_for_an_already_strong_report_or_unrelated_vehicle(self):
        self.pair("vehicle", "pedestrian", host_context="V1_LEADS", guest_context="V1_LEADS")
        self.set_track(self.host.camera, "person", [.8, .8, .9, .91])
        self.set_track(self.guest.camera, "person", [.51, .56, .9, .91])
        self.advance(.8)
        self.assertEqual(len(self.host.sent), 1)
        self.assertEqual(len(self.guest.sent), 1)
        self.assertIsNotNone(self.guest.driver_warning)
        self.assertIsNone(self.host.driver_warning)
        self.assertFalse(self.guest.peer_wants_updates)

    def test_vehicle_update_requires_rapid_approach_not_just_a_larger_score(self):
        self.pair("vehicle", "pedestrian", guest_context="V1_LEADS")
        camera = self.host.camera
        self.set_track(camera, "car", [.56, .57, .9, .91, .92, .93])
        for frame in (6, 7):
            camera.tracks[frame][0].update(y_min=140, y_max=250, box_width=80, box_height=110,
                                           area_growth_percent=25, min_edge_growth_percent=10,
                                           bottom_shift_px=15)
        self.advance(.6)
        first, update = self.guest.received.values()
        self.assertEqual((first["evidence"], update["evidence"]), ("FORWARD", "RAPID"))
        self.assertEqual(self.guest.driver_warning["frame"], 7)

    def test_relevance_is_local_and_returned_with_receipt(self):
        self.pair("pothole", "pedestrian", host_context="SEPARATE", guest_context="V1_LEADS")
        self.advance(1.2)  # Before the next two reports at frame 31.
        packet = self.guest.driver_warning
        self.assertEqual(packet["frame"], 23)
        mid = packet["message_id"]
        decision = self.guest.agent.decisions[mid]
        self.assertEqual(decision.action, "WARN")
        self.assertEqual(self.host.peer_decisions[mid], decision)
        self.assertIsNone(self.host.driver_warning)
        self.host.control(False)
        self.advance(0.8)
        self.guest.process(packet, self.address, self.clock.return_value)
        self.advance(1.0)
        self.assertEqual(self.guest.driver_warning, packet)
        self.advance(3.3)
        self.assertIsNone(self.guest.driver_warning)
        self.assertEqual(len(self.guest.agent.decisions), 1)
        for links in ([self.host], [self.guest], [self.host, self.guest]):
            row, = alert_rows(links)
            self.assertEqual(row["receiver_action"], "WARN")
            self.assertEqual(row["road_context"], "V1_LEADS")
            self.assertEqual(row["receiver_reason"], decision.reason)
            self.assertEqual(row["driver_advisory"], "Check the road surface. Slow down if safe.")
        path = self.logs / "warning.csv"
        export_rows(path, [row])
        with path.open(encoding="utf-8-sig", newline="") as f:
            self.assertEqual(next(csv.DictReader(f))["driver_advisory"], decision.driver_advisory)
        self.host.control(True, replay=True)
        self.advance(0.5)
        self.assertFalse(self.guest.agent.decisions or self.host.peer_decisions)
        self.advance(4.5)
        self.assertTrue(self.guest.sent)
        self.assertEqual(set(self.guest.sent), self.guest.delivered)
        self.assertEqual(self.host.agent.decisions, self.guest.peer_decisions)
        self.assertEqual({d.action for d in self.host.agent.decisions.values()}, {"IGNORE"})
        self.assertIsNone(self.host.driver_warning)

    def test_default_context_acknowledges_without_a_driver_warning(self):
        self.pair("pothole", "vehicle")
        self.advance(1.2)
        self.assertIsNone(self.guest.driver_warning)
        self.assertEqual(set(self.host.sent), self.host.delivered)
        row, = alert_rows([self.host])
        self.assertEqual(row["receiver_action"], "MONITOR")
        self.assertEqual(row["road_context"], "UNKNOWN")
        path = self.logs / "session.csv"
        export_rows(path, [row])
        with path.open(encoding="utf-8-sig", newline="") as f:
            saved, = csv.DictReader(f)
        self.assertEqual(saved["receiver_reason"], row["receiver_reason"])
        self.assertEqual(saved["driver_advisory"], "")
        self.assertEqual(int(saved["age_bound_ms"]), row["age_bound_ms"])

    def test_ack_without_valid_decision_only_confirms_delivery(self):
        self.pair("pothole", "vehicle", guest_context="V1_LEADS")
        send = self.guest.send

        def legacy_ack(kind, **fields):
            if kind == "ack":
                fields.pop("decision")
            return send(kind, **fields)

        with patch.object(self.guest, "send", side_effect=legacy_ack):
            self.advance(1.2)
        self.assertEqual(set(self.host.sent), self.host.delivered)
        self.assertFalse(self.host.peer_decisions)
        row, = alert_rows([self.host])
        self.assertEqual((row["status"], row["receiver_action"]), ("Delivered", ""))
        self.assertEqual(row["driver_advisory"], "")
        self.assertIsNone(self.host.driver_warning)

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
        self.assertEqual(len(self.guest.received), 19)
        self.assertEqual(self.host.delivered, set(self.guest.received))
        self.assertNotIn(first["message_id"], self.guest.received)

    def test_different_laptop_clocks_lost_ack_retry_and_timeout(self):
        host = self.endpoint(1, "vehicle")
        guest = self.endpoint(2, "pedestrian", host.connection.getsockname())
        dropped = []
        host_send, guest_send = host.send, guest.send

        def drop_first(kind, **fields):
            if kind == "ack" and not dropped:
                dropped.append(fields["message_id"])
                return
            return guest_send(kind, **fields)

        def drop_all(kind, **fields):
            if kind != "ack":
                return host_send(kind, **fields)

        # Both directions share a network but their uptime clocks differ by hours.
        with patch.object(guest, "send", side_effect=drop_first), patch.object(host, "send", side_effect=drop_all):
            for tick in range(80):
                self.clock.return_value = 50000 + tick / 10
                if tick == 6:
                    self.assertTrue(host.connected)
                    host.control(True)
                host.update()
                self.clock.return_value = 100 + tick / 10
                guest.update()

        message_id, = dropped
        self.assertEqual(set(guest.received), {message_id})
        self.assertEqual(host.delivered, {message_id})
        self.assertEqual(host.delivery[message_id].attempts, 2)
        self.assertGreaterEqual(host.delivery[message_id].ack_ms, 250)
        self.assertFalse(guest.pending or guest.delivered)
        self.assertEqual(len(guest.sent), 2)
        rows = [json.loads(line) for line in (self.logs / "2.jsonl").read_text().splitlines()]
        self.assertEqual(sum(r["action"] == "received" for r in rows), 1)
        expired = [r for r in rows if r["action"] == "unconfirmed"]
        self.assertEqual(len(expired), 2)
        self.assertTrue(all(1 < r["attempts"] <= 8 for r in expired))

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

    def test_review_keeps_both_directions_without_replaying_or_duplicating(self):
        self.pair("vehicle", "pedestrian")
        self.advance(5.0)
        self.host.control(False)
        links = [self.host, self.guest]
        before = [(p.camera.frame, p.camera.capture.get(1), len(p.sent)) for p in links]
        events = alert_rows(links)
        self.assertEqual(len(events), 3)
        self.assertEqual({r["sender"] for r in events}, {1, 2})
        self.assertTrue(all(r["status"] == "Delivered" and r["ack_ms"] >= 0 for r in events))
        crossing = next(r for r in events if r["object_type"] == "person")
        self.assertIn("moving into", crossing["reason"])
        self.assertEqual(preview_frame(self.guest.camera.clip, crossing, 320, 180).shape, (180, 320, 3))
        objects = observation_rows(links)
        self.assertTrue(any(r["status"] == "Monitoring" and r["reason"] for r in objects))
        self.assertTrue(any(r["status"] == "Alerted" for r in objects))
        self.assertEqual(before, [(p.camera.frame, p.camera.capture.get(1), len(p.sent)) for p in links])
        incoming = [r for r in alert_rows([self.host]) if r["sender"] == 2]
        self.assertEqual(len(incoming), 2)
        self.assertTrue(all(r["status"] == "Received" and r["ack_ms"] == "" for r in incoming))
        for name, data in (("alerts", events), ("objects", objects)):
            path = self.logs / f"{name}.csv"
            export_rows(path, data)
            with path.open(encoding="utf-8-sig", newline="") as stream:
                saved = list(csv.DictReader(stream))
            self.assertEqual([r["reason"] for r in saved], [r["reason"] for r in data])
            self.assertEqual(int(saved[0]["x_min"]), data[0]["bbox_px"][0])
        self.host.control(True, replay=True)
        self.advance(0.5)
        self.assertEqual(alert_rows(links), [])
        self.assertFalse(self.host.delivery or self.guest.delivery)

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

    def test_supplemental_potholes_merge_before_tracking(self):
        def network(rows):
            net = Mock()
            net.forward.return_value = np.array(rows, dtype=np.float32).T[None, :, :]
            return net

        # Each row gives the center, dimensions and class scores at model resolution.
        road_users = network([[300, 350, 80, 40, 0.1]])
        road_damage = network([[300, 350, 80, 40, 0.47]])
        potholes = network([[301, 350, 80, 40, 0.88], [450, 355, 70, 40, 0.79],
                            [200, 360, 40, 30, 0.51]])
        # The second pass on the cropped road sees no additional damage.
        road_damage.forward.side_effect = [road_damage.forward.return_value, road_users.forward.return_value]
        with patch("road_detection.cv2.dnn.readNetFromONNX", side_effect=[road_users, road_damage, potholes, road_users]):
            detector = Detector()
        found = list(detector(np.zeros((640, 640, 3), dtype=np.uint8)))
        self.assertEqual([(name, score) for name, score, _ in found], [("pothole", 0.88), ("pothole", 0.79)])

    def test_imported_dashcam_roadside_pits_and_auto_rickshaw(self):
        detector = Detector()
        for filename, frame, expected, center in [
            ("V1_Leader(1).mp4", 128, None, None),
            ("V3_Opposite (1).mp4", 128, None, None),
            ("V1_Leader(1).mp4", 268, "pothole", (.28, .70)),
            ("V1_Leader(1).mp4", 465, "pothole", (.23, .82)),
            ("V1_Leader(1).mp4", 344, "auto-rickshaw", (.69, .46)),
            ("V2_Follower(1).mp4", 730, "SUV", (.49, .46)),
        ]:
            with self.subTest(filename=filename, frame=frame):
                path = Path(__file__).resolve().parents[1] / "Videos" / "data2_3veh" / filename
                self.assertTrue(path.is_file(), f"Missing test video {path}")
                if path.stat().st_size < 1024:
                    self.skipTest("Dashcam footage requires the Git LFS videos")
                capture = cv2.VideoCapture(str(path))
                try:
                    capture.set(cv2.CAP_PROP_POS_FRAMES, frame - 1)
                    ok, image = capture.read()
                    self.assertTrue(ok)
                finally:
                    capture.release()
                found = list(detector(image))
                if expected is None:
                    self.assertFalse(any(label == "pothole" for label, _, _ in found))
                else:
                    h, w = image.shape[:2]
                    x, y = center
                    labels = [label for label, _, (l, u, r, b) in found if l <= x*w <= r and u <= y*h <= b]
                    self.assertIn(expected, labels)
                    self.assertNotIn("truck", labels)
                    if expected == "pothole":
                        self.assertEqual(sum(label == "pothole" for label, _, _ in found), 1)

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
        # Dashboard in ALL_obs.mp4 frame 52. Preserve high-score foreground objects.
        dash = dict(vehicle_type="car", x_min=1, x_max=1247, y_min=339, y_max=712, confidence=0.4173)
        self.assertFalse(visible(dash, 1280, 720))
        self.assertTrue(visible(dict(dash, confidence=0.9), 1280, 720))

    def test_explanations_follow_the_same_evidence_as_the_warning(self):
        evidence = CameraEvidence(100, 100)
        item = dict(vehicle_type="person", track_id=7, confidence=0.9, x_min=40, x_max=60, y_max=80)
        for frame, (changes, code) in enumerate([
            (dict(confidence=0.25), "LOW_SCORE"), (dict(x_min=75, x_max=90), "OUTSIDE"),
            ({}, "FIRST_FRAME"), ({}, "FORWARD"), (dict(confidence=0.25), "FORWARD"),
        ], 1):
            row = dict(item, frame_number=frame)
            row.update(changes)
            warning = evidence.observe(row)
            self.assertEqual(evidence.reason_code(row), code)
            self.assertEqual(warning is not None, frame == 4)

    def test_cancelled_scan_leaves_no_reusable_partial_results(self):
        path = Path(__file__).resolve().parents[1] / "Evaluation" / "mixed-road-test.mp4"

        def cancel(frame, total):
            if frame == 1:
                raise CancelledError()

        with self.assertRaises(CancelledError):
            prepare_clip(path, self.logs, progress=cancel)
        self.assertFalse(list(self.logs.glob("*.csv")))
        self.assertFalse(list(self.logs.glob("*.sha256")))
