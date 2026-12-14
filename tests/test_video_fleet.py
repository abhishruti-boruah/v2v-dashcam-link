"""Check the three-camera demo with real UDP sockets and a controlled clock."""

import csv
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import v2v_demo  # Set the project module search path.
from fleet_road import DEFAULT_PRESET, FleetAgent, PEDESTRIAN, POTHOLE, PRESETS, RoadPlan, Route, VEHICLE
from video_clips import CameraPlayback
from video_fleet import FleetPeer, VideoRoom
from video_review import alert_rows, export_rows


# V1 and V3 face one another and both see the 42 m crossing. V2 is behind V1.
CROSSING = RoadPlan((Route(20, 6, 1, "1"), Route(2, 6, 1, "1"), Route(64, 6, -1, "2")))


def detection(kind=PEDESTRIAN, track=7, score=.82, at=0, rapid=False, update=False):
    return dict(frame=round(at * 24) + 1, video_time_s=at, track_id=track, hazard_type=kind,
                object_type={PEDESTRIAN: "person", POTHOLE: "pothole", VEHICLE: "car"}[kind],
                confidence=score, evidence="RAPID" if rapid else "FORWARD", is_update=update,
                frame_size_px=[1000, 600], bbox_px=[420, 100, 580, 230 if rapid else 490])


class RoadTests(unittest.TestCase):
    def test_sender_direction_uses_vehicle_positions_at_event_time(self):
        self.assertEqual(CROSSING.sender_direction(1, 2, 0), "ahead · same lane")
        self.assertEqual(CROSSING.sender_direction(2, 1, 0), "behind · same lane")
        self.assertEqual(CROSSING.sender_direction(3, 1, 0), "ahead-right · other lane")
        self.assertEqual(CROSSING.sender_direction(1, 3, 10), "behind-right · other lane")
        other = replace(CROSSING, routes=(Route(20, 0, -1, "1"), Route(20, 0, -1, "2"), CROSSING.route(3)))
        self.assertEqual(other.sender_direction(2, 1, 0), "left · other lane")
        crossing = replace(other, routes=(Route(0, 0, 1, "1"), Route(-10, 0, 1, "1", road="B", axis=90), other.route(3)))
        self.assertEqual(crossing.sender_direction(2, 1, 0), "left · different road")

    def setUp(self):
        self.agent = FleetAgent(2)

    def decide(self, sender=1, plan=CROSSING, now=100, age=.1, **kwargs):
        event = detection(**kwargs)
        eid = f"{sender}-{event['hazard_type']}-{event['track_id']}"
        packet = dict(event, sender=sender, receiver=self.agent.receiver, event_id=eid, echo=now-age,
                      message_id=eid + ("-update" if event["is_update"] else ""),
                      **plan.location(sender, event["video_time_s"], event["hazard_type"]))
        return self.agent.evaluate(packet, now, plan, event["video_time_s"])

    def test_presets_round_trip_and_opposite_cameras_at_crossing(self):
        for plan in PRESETS.values():
            self.assertEqual(RoadPlan.parse(plan.wire()), plan)
        plan = PRESETS[DEFAULT_PRESET]
        self.assertFalse(plan.nearby(1, 3, 0))
        self.assertTrue(plan.nearby(1, 3, 25))
        self.assertTrue(plan.nearby(3, 1, 30))
        for v in (1, 3):
            self.assertEqual(plan.location(v, 30, PEDESTRIAN)["hazard_m"], 192)
        self.assertEqual(plan.route(1).position(40), 170)
        self.assertEqual(plan.route(3).position(40), 214)
        for bad in (float("nan"), 0, 5001):
            with self.assertRaises(ValueError):
                replace(plan, radius=bad)

    def test_strong_and_weak_reports_in_either_order(self):
        self.assertEqual(self.decide(score=.55).code, "WEAK")
        decision = self.decide(3, track=9)
        self.assertEqual((decision.action, decision.sources), ("WARN", (1, 3)))
        self.assertEqual(self.decide(update=True, at=.2).action, "MERGED")
        self.assertEqual(len(self.agent.active), 1)
        self.agent.reset()
        self.assertEqual(self.decide(3).action, "WARN")
        self.assertEqual(self.decide(score=.55).action, "MERGED")
        self.assertEqual(len(self.agent.active), 1)
        self.agent.reset()
        self.assertEqual(self.decide(3, score=.55).code, "WEAK")
        self.assertEqual(self.decide(score=.56).code, "WEAK")
        self.assertIsNone(self.agent.current_warning(100))

    def test_crossing_reports_in_both_directions_and_uncertain_location(self):
        plan = PRESETS[DEFAULT_PRESET]
        for sender, receiver, at in ((1, 3, 25.75), (3, 1, 29.54)):
            self.agent = FleetAgent(receiver)
            self.assertTrue(plan.nearby(sender, receiver, at))
            self.assertEqual(self.decide(sender, plan, at=at).action, "WARN")
        # A fixed sight estimate can place a moving person just behind the receiver.
        near = RoadPlan((Route(20, 0, 1, "1"), Route(2, 0, 1, "1"), Route(35, 0, -1, "2")))
        self.assertEqual(self.decide(3, near, track=8).code, "NEAR_CROSSING")
        self.assertEqual(self.decide(3, near, track=9, kind=POTHOLE).code, "PAST")

    def test_intersection_range_arbitrary_bearing_and_passed_warning(self):
        plan = next(p for name, p in PRESETS.items() if name.startswith("Cross traffic"))
        self.assertFalse(plan.nearby(1, 3, 0))
        self.assertTrue(plan.nearby(1, 3, 6))
        self.assertEqual(self.decide(3, plan=plan, at=6).code, "ROAD")
        side = Route(-10, 6, -1, "12", axis=45)
        self.assertEqual(side.bearing, 225)
        other = RoadPlan((plan.route(1), plan.route(2), side))
        self.assertEqual(self.decide(3, other, track=8).code, "CROSS_TRAFFIC")
        self.decide()
        self.assertTrue(self.agent.current_warning(100, CROSSING.route(2), 0))
        self.assertIsNone(self.agent.current_warning(100.5, CROSSING.route(2), 7))

    def test_range_is_independent_of_relevance(self):
        self.assertEqual(self.decide(3, kind=POTHOLE).code, "LANE")
        self.assertEqual(self.decide(3, kind=POTHOLE).action, "MONITOR")
        self.assertEqual(self.decide(3, plan=replace(CROSSING, crossing=False)).code, "LANE")
        self.assertEqual(self.decide(kind=VEHICLE).code, "RELATIVE")
        self.assertEqual(self.decide(kind=VEHICLE, rapid=True, update=True, at=.2).action, "WARN")
        for route, code in ((Route(0, 0, 1, "1", road="B"), "ROAD"),
                            (Route(50, 0, 1, "1"), "PAST")):
            plan = RoadPlan((CROSSING.route(1), route, CROSSING.route(3)))
            self.assertEqual(self.decide(plan=plan, track=22 if code == "ROAD" else 23).code, code)
        self.assertEqual(self.decide(track=44, age=1.1).code, "OLD")
        with self.assertRaises(ValueError):
            self.decide(track=45, age=2.1)

    def test_separate_locations_and_ambiguous_matches(self):
        self.decide()
        self.assertEqual(self.decide(3, at=1.8).action, "WARN")
        self.assertEqual(len(self.agent.active), 2)
        self.agent.reset()
        self.decide()
        self.decide(track=8)
        self.assertEqual(self.decide(3).code, "AMBIGUOUS")
        self.assertEqual(len(self.agent.active), 2)
        self.agent.reset()
        self.decide()
        self.assertEqual(self.decide(3).action, "MERGED")
        self.assertEqual(self.decide(3, track=8).action, "WARN")
        self.assertEqual(self.decide(3, track=9, now=102.2).action, "WARN")
        self.assertEqual(len(self.agent.active), 3)
        self.assertEqual(self.agent.current_warning(104.99), next(iter(self.agent.decisions)))
        self.assertEqual(self.agent.current_warning(105), next(reversed(self.agent.decisions)))
        self.agent.reset()
        self.decide()
        self.assertEqual(self.decide(3, plan=replace(CROSSING, match=False)).sources, (3,))


class FleetTests(unittest.TestCase):
    def setUp(self):
        self.logs = Path(self.enterContext(TemporaryDirectory()))
        self.clock = self.enterContext(patch("video_fleet.monotonic", return_value=100.0))
        self.links = {}

    def start(self, plan=CROSSING, real=False):
        self.room = VideoRoom(plan)
        self.addCleanup(self.room.close)
        self.host = self.room.connection.getsockname()
        for v in (1, 2, 3):
            self.add(v, real)
        self.step(.25)
        self.assertTrue(all(p.connected and len(p.members) == 3 for p in self.links.values()))
        return self.links.values()

    def add(self, v, real=False):
        clip = ("pothole", "pedestrian", "vehicle")[v-1]
        if real:
            camera = CameraPlayback(clip)
            self.addCleanup(camera.close)
        else:
            camera = Mock(kind=clip, duration=12)
            camera.advance.return_value = []
        link = FleetPeer(v, camera, self.logs / f"{v}.jsonl", self.host)
        self.links[v] = link
        self.addCleanup(lambda: link.close() if link.connection.fileno() >= 0 else None)
        return link

    def step(self, seconds):
        for _ in range(round(seconds * 20)):
            self.clock.return_value += .05
            self.room.update()
            for link in self.links.values():
                link.update()

    def test_two_views_one_warning_and_independent_acks(self):
        first, follower, opposing = self.start()
        first.publish(detection())
        self.step(.15)
        opposing.publish(detection(track=44))
        self.step(.15)
        self.assertEqual(len(follower.received), 2)
        self.assertEqual([d.action for d in follower.agent.decisions.values()], ["WARN", "MERGED"])
        mid = follower.driver_warning["message_id"]
        self.assertEqual(follower.agent.support[mid], (1, 3))
        self.assertEqual(len(follower.agent.active), 1)
        self.assertEqual(len(first.delivered), 2)
        self.assertEqual(len(opposing.delivered), 2)
        rows = alert_rows(self.links.values())
        self.assertEqual(len(rows), 4)
        self.assertEqual({row["status"] for row in rows}, {"Delivered"})
        path = self.logs / "review.csv"
        export_rows(path, rows)
        with path.open(encoding="utf-8-sig") as stream:
            merged = [r for r in csv.DictReader(stream) if r["receiver_action"] == "MERGED"]
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["sources"], "V1 + V3")
        self.assertEqual(merged[0]["sender_direction"], "ahead-right · other lane")
        self.step(2.1)
        self.assertEqual(follower.driver_warning["message_id"], mid)
        self.step(3)
        self.assertIsNone(follower.driver_warning)
        self.room.control(True, replay=True)
        self.step(.2)
        for peer in self.links.values():
            self.assertEqual(peer.round, 2)
            self.assertFalse(peer.sent or peer.received or peer.agent.support)

    def test_lost_ack_reuses_decision_and_cannot_refresh_warning(self):
        first, follower, opposing = self.start()
        with patch.object(follower, "send"):
            first.publish(detection(POTHOLE))
            self.step(.2)
        self.assertEqual(len(first.delivered), 1)
        self.assertEqual(next(iter(opposing.agent.decisions.values())).code, "LANE")
        self.assertEqual(opposing.driver_monitor["hazard_type"], POTHOLE)
        self.assertIsNone(opposing.driver_warning)
        expires = next(iter(follower.agent.active.values()))[0]
        self.step(.35)
        self.assertEqual(len(first.delivered), 2)
        self.assertEqual(len(follower.received), 1)
        self.assertTrue(opposing.driver_monitor)
        self.assertEqual(first.delivery[follower.driver_warning["message_id"]].attempts, 2)
        self.assertEqual(next(iter(follower.agent.active.values()))[0], expires)
        self.step(2.1)
        self.assertIsNone(opposing.driver_monitor)

    def test_join_leave_while_playing_and_late_packets(self):
        first, follower, third = self.start()
        self.room.control(True)
        self.step(.2)
        third.close()
        self.links.pop(3)
        self.step(.6)
        self.assertTrue(first.playing and follower.connected)
        self.assertEqual(set(self.room.members), {1, 2})
        first.publish(detection(at=.8))
        self.step(.2)
        self.assertEqual(len(first.delivered), 1)
        new = self.add(3)
        self.step(.25)
        new.camera.join_at.assert_called_once()
        self.assertGreater(new.position, 1)
        self.assertFalse(new.received)
        follower.publish(detection(at=1.25))
        self.step(.2)
        self.assertEqual(len(new.received), 1)
        self.assertEqual(len(follower.delivered), 2)
        # A client that stops heartbeats disappears without a leave packet.
        self.links.pop(3)
        self.step(2.5)
        self.assertTrue(first.playing)
        self.assertEqual(set(follower.members), {1, 2})

    def test_invalid_or_stale_reports_and_old_round_are_dropped(self):
        first, follower, third = self.start()
        first.publish(detection())
        packet = next(p for p in first.sent.values() if p["receiver"] == 2)
        now = self.clock.return_value
        for edits in (dict(receiver=3), dict(peer_session=third.session), dict(round=2),
                      dict(hazard_m=12), dict(road="B"), dict(echo=now-3), dict(confidence=float("nan")),
                      dict(message_id="wrong"), dict(clip="vehicle"), dict(sender=True)):
            follower.process(dict(packet, **edits), self.host, now)
        self.assertFalse(follower.received)
        self.step(.2)
        self.assertEqual(len(follower.received), 1)
        self.room.control(False, replay=True)
        self.step(.2)
        follower.process(packet, self.host, self.clock.return_value)
        self.assertFalse(follower.received)

    def test_duplicate_role_cannot_replace_a_connected_peer(self):
        first, follower, third = self.start()
        extra = FleetPeer(3, Mock(kind="vehicle", duration=12), self.logs / "other.jsonl", self.host)
        extra.camera.advance.return_value = []
        self.addCleanup(extra.close)
        extra.update()
        self.step(.2)
        extra.update()
        self.assertIn("already in use", extra.problem)
        self.assertEqual(first.members[3].session, third.session)
        self.assertFalse(extra.connected)

    def test_stronger_update_out_of_order(self):
        first, follower, third = self.start()
        first.publish(detection(at=.2, update=True))
        first.publish(detection(score=.55))
        self.step(.25)
        for peer in (follower, third):
            self.assertEqual(len(peer.agent.active), 1)
            self.assertTrue(peer.driver_warning["is_update"])
            self.assertEqual(len(peer.received), 2)
            self.assertEqual([d.code for d in peer.agent.decisions.values()], ["PERSON", "SUPERSEDED"])
        self.assertEqual(len(first.delivered), 4)

    def test_only_currently_nearby_recipients_and_no_past_messages(self):
        first, follower, third = self.start(replace(CROSSING, radius=20))
        first.publish(detection())
        self.step(.2)
        self.assertEqual(len(first.sent), 1)
        self.assertTrue(follower.driver_warning)
        self.assertFalse(third.received)
        self.assertEqual(first.out_of_range[3]["hazard_type"], PEDESTRIAN)
        self.room.control(True)
        self.step(2.5)
        first.publish(detection(POTHOLE, at=2.5))
        self.step(.2)
        self.assertEqual(len(third.received), 1)
        self.assertEqual(len(first.delivered), 3)

    def test_original_videos_report_all_three_classes_over_six_routes(self):
        self.start(next(iter(PRESETS.values())), real=True)
        self.room.control(True)
        self.step(5.25)
        rows = alert_rows(self.links.values())
        self.assertEqual({row["hazard_type"] for row in rows}, {PEDESTRIAN, POTHOLE, VEHICLE})
        self.assertEqual({(r["sender"], r["receiver"]) for r in rows},
                         {(1, 2), (1, 3), (2, 1), (2, 3), (3, 1), (3, 2)})
        self.assertTrue(all(r["status"] == "Delivered" for r in rows))
        for v, action in ((2, "WARN"), (3, "MONITOR")):
            self.assertTrue(any(r["hazard_type"] == POTHOLE and r["receiver"] == v
                                and r["receiver_action"] == action for r in rows))


if __name__ == "__main__":
    unittest.main()
