"""Decisions made at the receiving dashcam, independently of delivery status."""

import unittest

import v2v_demo
from video_hazards import HAZARDS
from video_relevance import RelevanceAgent, RelevanceDecision, pair_sender_direction


def report(mid="a", kind="pedestrian", **changes):
    data = dict(message_id=mid, sender=1, receiver=2, echo=100.0, confidence=0.80,
                hazard_type=HAZARDS[kind], evidence="FORWARD",
                frame_size_px=[1000, 600], bbox_px=[400, 100, 600, 500])
    data.update(changes)
    return data


class RelevanceTests(unittest.TestCase):
    def test_pair_sender_direction_uses_the_selected_relationship(self):
        for context, sender, direction in (
            ("V1_LEADS", 2, "behind · same lane"), ("V2_LEADS", 2, "ahead · same lane"),
            ("V1_LEFT", 1, "left · other lane"), ("V1_LEFT", 2, "right · other lane"),
            ("V1_RIGHT", 1, "right · other lane"), ("ADJACENT", 2, "other lane · side unknown"),
            ("SEPARATE", 1, "different road"), ("UNKNOWN", 1, "direction unknown"),
        ):
            self.assertEqual(pair_sender_direction(context, sender), direction)

    def test_direction_and_road_relationship(self):
        for context, expected in (("UNKNOWN", "MONITOR"), ("V1_LEADS", "WARN"),
                                  ("V2_LEADS", "MONITOR"), ("ADJACENT", "MONITOR"), ("V1_LEFT", "MONITOR"),
                                  ("SEPARATE", "IGNORE")):
            with self.subTest(context=context):
                agent = RelevanceAgent(2, context)
                # A sender cannot choose the receiver's road relationship or action.
                decision = agent.evaluate(report(road_context="V1_LEADS", receiver_action="WARN"), 100.1)
                self.assertEqual(decision.action, expected)
                self.assertEqual(bool(decision.driver_advisory), expected == "WARN")
                self.assertEqual(decision.context, context)
                self.assertEqual(agent.current_warning(100.2), "a" if expected == "WARN" else None)
        reverse = RelevanceAgent(1, "V2_LEADS")
        self.assertEqual(reverse.evaluate(report(sender=2, receiver=1), 100.1).action, "WARN")
        adjacent = RelevanceAgent(2, "ADJACENT")
        self.assertEqual(adjacent.evaluate(report(kind="pothole"), 100.1).action, "MONITOR")

    def test_sender_evidence_and_receiver_thresholds(self):
        examples = [
            (report(confidence=0.60), "PERSON"),
            (report(confidence=0.59), "SCORE"),
            (report(evidence="CROSSING", bbox_px=[610, 150, 730, 470]), "PERSON"),
            (report(evidence="CROSSING", bbox_px=[800, 150, 900, 470]), "EVIDENCE"),
            (report(evidence="RAPID"), "EVIDENCE"),
            (report(evidence=[]), "EVIDENCE"),
            (report(evidence=None), "EVIDENCE"),
            (report(bbox_px=[75, 100, 240, 500]), "EVIDENCE"),
            (report(kind="vehicle"), "RELATIVE"),
            (report(kind="vehicle", evidence="RAPID"), "EVIDENCE"),
            (report(kind="vehicle", evidence="RAPID", bbox_px=[450, 90, 550, 200]), "RAPID"),
            (report(kind="pothole", confidence=0.49), "SCORE"),
            (report(kind="pothole"), "POTHOLE"),
        ]
        for packet, expected in examples:
            with self.subTest(expected=expected, packet=packet):
                decision = RelevanceAgent(2, "V1_LEADS").evaluate(packet, 100.25)
                self.assertEqual(decision.code, expected)
                self.assertEqual(decision.age_bound_ms, 250)
                self.assertEqual(RelevanceDecision.from_ack(decision.acknowledgment()), decision)

    def test_age_and_expiry_use_receiver_clock(self):
        agent = RelevanceAgent(2, "V1_LEADS")
        self.assertEqual(agent.evaluate(report(sent_at_s=999999), 101).action, "WARN")
        self.assertEqual(agent.evaluate(report("b"), 101.01).code, "AGE")
        self.assertEqual(agent.current_warning(101.9), "a")
        self.assertIsNone(agent.current_warning(102))
        self.assertEqual(agent.evaluate(report("c"), 102).action, "MONITOR")
        for now in (99, 102.1):
            with self.assertRaises(ValueError):
                agent.evaluate(report("bad"), now)
        with self.assertRaises(ValueError):
            agent.evaluate(report("wrong", receiver=1), 100.5)
        self.assertEqual(set(agent.decisions), {"a", "b", "c"})

    def test_priority_repeat_potholes_and_reset(self):
        agent = RelevanceAgent(2, "V1_LEADS")
        person = agent.evaluate(report(), 100.1)
        agent.evaluate(report("b", "vehicle", evidence="RAPID", echo=100.2,
                              bbox_px=[450, 90, 550, 200]), 100.3)
        agent.evaluate(report("c", "pothole", echo=100.4), 100.5)
        self.assertEqual(agent.evaluate(report("d", "pothole", echo=100.5), 100.6).code, "ROAD_CLUSTER")
        self.assertIs(agent.evaluate(report(echo=101.5), 101.6), person)
        for now, mid, advisory in (
            (101.9, "a", "Watch for the pedestrian. Be ready to stop."),
            (102.1, "b", "Check traffic ahead. Leave room to slow down."),
            (102.3, "c", "Check the road surface. Slow down if safe."),
        ):
            self.assertEqual(agent.current_warning(now), mid)
            self.assertEqual(agent.decisions[mid].driver_advisory, advisory)
        self.assertIsNone(agent.current_warning(102.5))
        self.assertEqual(agent.evaluate(report("e", "pothole", echo=102.6), 102.7).action, "WARN")
        agent.reset()
        self.assertFalse(agent.decisions)
        self.assertIsNone(agent.current_warning(102.8))

    def test_malformed_ack_has_no_decision(self):
        fields = {"code": "PERSON", "context": "V1_LEADS", "age_ms": 25}
        for bad in (None, [], {}, dict(fields, code="WARN"), dict(fields, context=[]),
                    dict(fields, age_ms=True), dict(fields, age_ms=-1), dict(fields, age_ms=2001)):
            self.assertIsNone(RelevanceDecision.from_ack(bad))
