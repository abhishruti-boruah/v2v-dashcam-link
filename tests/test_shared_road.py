import os
from contextlib import ExitStack
from io import BytesIO
import json
import unittest
from unittest.mock import patch

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import v2v_demo
from decision_coordinator import assess_scene
from evaluate_road import replay
from llm_proposal import ollama_proposer
from road_messages import PROTOCOL_VERSION, ROAD_FRAME, associate_road_report
from shared_road_env import SharedRoadEnvironment, VEHICLE_IDS
from shared_road_v2v import RoadV2VBridge
from udp_vehicle_simulation import decode_report


def road_report(**changes):
    return {
        "message_id": "peer-01", "event_id": "target", "sender": "VEHICLE_02",
        "sent_at_s": 2, "hazard_type": "POTHOLE_AHEAD", "hazard_position_m": 40, "hazard_lateral_m": 6,
        "version": PROTOCOL_VERSION, "coordinate_frame": ROAD_FRAME, "position_unit": "m",
        "event_scope": "shared", "severity": "MEDIUM", "confidence": 1.0, "heading": 1,
        **changes,
    }


class SharedRoadTests(unittest.TestCase):
    def test_udp_warning_is_issued_once(self):
        with ExitStack() as connections:
            bridge = RoadV2VBridge(connections, log=lambda _: None)
            world = SharedRoadEnvironment()
            snapshots = []
            for _ in range(7):
                bridge.update(world)
                snapshots.append((bridge.status, bridge.decision.level))
                world.step(1)

            self.assertEqual(snapshots[0], ("REMOTE_REPORT_NOT_CORROBORATED_LOCALLY", "MONITOR"))
            self.assertEqual(snapshots[4], ("REMOTE_REPORT_NOT_CORROBORATED_LOCALLY", "WARNING"))
            self.assertEqual(snapshots[5], ("CORROBORATED_HAZARD", "WARNING"))
            self.assertEqual((bridge.transport.accepted, bridge.transport.sent), (20, 20))
            self.assertEqual(len(bridge.notifications.events), 1)
            self.assertEqual(next(iter(bridge.notifications.events.values()))["time_s"], 4)

    def test_expiry_clears_warning_without_local_sight(self):
        with ExitStack() as connections:
            bridge = RoadV2VBridge(connections, log=lambda _: None)
            world = SharedRoadEnvironment()
            world.step(3)
            world.entities[VEHICLE_IDS[0]].x = 40
            bridge.update(world)
            self.assertEqual(bridge.decision.level, "WARNING")

            world.entities[VEHICLE_IDS[0]].vx = 0
            bridge.transport.exchange = lambda *_: None
            world.step(2)
            bridge.update(world)
            self.assertEqual(bridge.decision.level, "WARNING")
            world.step(1)
            bridge.update(world)
            self.assertEqual(bridge.decision.level, "CLEAR")
            self.assertIn("freshness", bridge.decision.reason)
            self.assertEqual(len(bridge.notifications.events), 1)

    def test_replayed_scenarios_and_total_packet_loss(self):
        expected = {"slow": (4, 5), "braking": (2, 4), "stopped": (2, 4), "crossing": (1, 4), "pothole": (3, 4)}
        for scenario, (peer_warning, local_warning) in expected.items():
            with self.subTest(scenario=scenario):
                for mode, first_warning in (("v2v", peer_warning), ("local", local_warning), ("packet-loss", local_warning)):
                    summary, ticks, network = replay(scenario, mode)
                    self.assertEqual(summary["first_correct_warning_s"], first_warning)
                    self.assertEqual(summary["correct_warnings"], 1)
                    self.assertEqual(summary["false_warnings"], 0)
                    self.assertEqual(summary["duplicate_warnings"], 0)
                    if mode == "packet-loss":
                        self.assertGreater(sum(row["attempted"] for row in network), 0)
                        self.assertEqual(sum(row["received"] for row in network), 0)
                    if scenario == "braking":
                        self.assertFalse(ticks[1]["target_braking"])
                        self.assertTrue(ticks[2]["target_braking"])
                        self.assertEqual(ticks[first_warning]["hazard_type"], "SUDDEN_BRAKING_AHEAD")
                    if scenario == "pothole":
                        self.assertEqual(ticks[first_warning]["target_x_m"], 70)
        for mode in ("v2v", "local", "packet-loss"):
            summary, _, _ = replay("roadside", mode)
            self.assertIsNone(summary["first_correct_warning_s"])
            self.assertEqual(summary["false_warnings"], 0)

    def test_packet_contract_and_geometry_association(self):
        endpoint = ("127.0.0.1", 12345)
        senders = {endpoint: "VEHICLE_02"}
        report = road_report(event_scope="observation", event_id="peer-track")
        encoded = json.dumps(report).encode()
        self.assertEqual(decode_report(encoded, endpoint, senders, require_position=True), report)
        for bad in (road_report(version=2), road_report(confidence=float("nan")), road_report(sender="VEHICLE_03"),
                    road_report(hazard_position_m=None), road_report(sent_at_s=float("inf"))):
            self.assertIsNone(decode_report(json.dumps(bad).encode(), endpoint, senders, require_position=True))
        self.assertIsNone(decode_report(b"{}", endpoint, senders, require_position=True))
        self.assertIsNone(decode_report(b"not json", endpoint, senders, require_position=True))
        ego = road_report(event_scope="observation", event_id="ego-track", sender="VEHICLE_01", hazard_position_m=41)
        self.assertEqual(associate_road_report(report, {"ego-track": ego})["event_id"], "ego-track")
        for remote in ({**report, "heading": -1}, {**report, "hazard_position_m": 80}, {**report, "sent_at_s": 6}):
            self.assertEqual(associate_road_report(remote, {"ego-track": ego})["event_id"], "VEHICLE_02/peer-track")
        collision = {**ego, "event_id": "other-ego-track"}
        self.assertEqual(associate_road_report(report, {"ego-track": ego, "other-ego-track": collision})["event_id"],
                         "VEHICLE_02/peer-track")

    def test_conflicting_or_missing_evidence_cannot_warn(self):
        first = road_report()
        second = road_report(sender="VEHICLE_03", message_id="peer-02", hazard_type="STOPPED_VEHICLE_AHEAD")
        pose = dict(x=0, y=6, heading=1, now=2)
        self.assertEqual(assess_scene({}, [first, second], **pose).decision.level, "CLEAR")
        self.assertEqual(assess_scene({}, [{"sent_at_s": 2}], **pose).decision.level, "CLEAR")
        local = {**first, "sender": "VEHICLE_01", "hazard_position_m": 29, "track_id": 1, "trigger_frame": ""}
        fallback = assess_scene({"target": local}, [second], **pose)
        self.assertEqual(fallback.decision.level, "WARNING")
        self.assertEqual(fallback.decision.evidence, "LOCAL_ONLY_HAZARD")

    def test_llm_proposal_validation_and_guardian(self):
        with patch("llm_proposal.urlopen", return_value=BytesIO(b'{"response":"{\\"action\\":\\"WARN\\"}"}')) as request:
            proposer = ollama_proposer("test-model")
            assessment = assess_scene({}, [road_report(hazard_position_m=60)], x=0, y=6, heading=1, now=2, proposer=proposer)
            self.assertEqual((assessment.proposal_source, assessment.decision.level), ("LLM", "MONITOR"))
            self.assertIn(b"distance_m", request.call_args.args[0].data)
        for response in (b'{"response":"{\\"action\\":\\"BRAKE\\"}"}', b'invalid'):
            with patch("llm_proposal.urlopen", return_value=BytesIO(response)):
                assessment = assess_scene({}, [road_report()], x=0, y=6, heading=1, now=2,
                                          proposer=ollama_proposer("test-model"))
                self.assertEqual((assessment.proposal_source, assessment.decision.level), ("RULES", "WARNING"))
        with patch("llm_proposal.urlopen", side_effect=TimeoutError):
            self.assertIsNone(ollama_proposer("test-model")({"hazard_type": "POTHOLE_AHEAD"}))


if __name__ == "__main__":
    unittest.main()
