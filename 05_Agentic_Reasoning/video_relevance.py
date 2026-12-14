"""Receiver-side relevance policy for independent dashcam recordings.

Only the receiver sets its road relationship. A camera box describes the
sender's image and cannot locate an object on the receiver's road.
"""

from dataclasses import dataclass

from cooperative_fusion import MAX_REPORT_AGE_S
from semantic_hazard_detection import in_forward_region, in_rapid_approach_region, overlaps_crossing_region
from video_hazards import ALERT_REASONS, HAZARDS, MIN_WARN_SCORE


ROAD_CONTEXTS = {
    "UNKNOWN": "Unknown road relationship",
    "V1_LEADS": "V2 follows V1 in the same lane",
    "V2_LEADS": "V1 follows V2 in the same lane",
    "ADJACENT": "Different lanes on the same road",
    "V1_LEFT": "V1 in the lane left of V2 (same heading)",
    "V1_RIGHT": "V1 in the lane right of V2 (same heading)",
    "SEPARATE": "Separate roads",
}


def pair_sender_direction(context, sender):
    if context in ("V1_LEADS", "V2_LEADS"):
        position = "ahead" if context == f"V{sender}_LEADS" else "behind"
        return f"{position} · same lane"
    if context in ("V1_LEFT", "V1_RIGHT"):
        left = (context == "V1_LEFT") == (sender == 1)
        return f"{'left' if left else 'right'} · other lane"
    return {"ADJACENT": "other lane · side unknown", "SEPARATE": "different road"}.get(context, "direction unknown")

# Prototype settings, not calibrated estimates of collision risk.
MAX_WARN_AGE_S = 1.0
WARNING_DISPLAY_S = 5.0
POLICY = {
    "OTHER_ROAD": ("IGNORE", "The vehicles are on separate roads"),
    "OTHER_LANE": ("MONITOR", "Same road. The pothole is reported in another lane"),
    "UNKNOWN_ROUTE": ("MONITOR", "A shared route has not been established"),
    "BESIDE": ("MONITOR", "The report comes from another lane"),
    "BEHIND": ("MONITOR", "The sender is behind this vehicle"),
    "AGE": ("MONITOR", "Freshness within one second is uncertain"),
    "SCORE": ("MONITOR", f"Detection score below the {MIN_WARN_SCORE:.0%} receiver threshold"),
    "EVIDENCE": ("MONITOR", "Missing or inconsistent camera evidence"),
    "RELATIVE": ("MONITOR", "Closing motion may concern only the sender"),
    "ROAD_CLUSTER": ("MONITOR", "A pothole warning is already active"),
    "PERSON": ("WARN", "The vehicle ahead reports a pedestrian in its path"),
    "RAPID": ("WARN", "The vehicle ahead reports a rapid approach"),
    "POTHOLE": ("WARN", "The vehicle ahead reports a pothole in this lane"),
}
PRIORITY = {HAZARDS["pedestrian"]: 3, HAZARDS["vehicle"]: 2, HAZARDS["pothole"]: 1}
DRIVER_ADVISORIES = {
    "PERSON": "Watch for the pedestrian. Be ready to stop.",
    "RAPID": "Check traffic ahead. Leave room to slow down.",
    "POTHOLE": "Check the road surface. Slow down if safe.",
}


@dataclass(frozen=True)
class RelevanceDecision:
    code: str
    context: str
    age_bound_ms: int

    @property
    def action(self):
        return POLICY[self.code][0]

    @property
    def reason(self):
        return POLICY[self.code][1]

    @property
    def driver_advisory(self):
        return DRIVER_ADVISORIES[self.code] if self.action == "WARN" else ""

    def fields(self):
        return dict(receiver_action=self.action, receiver_reason=self.reason,
                    road_context=self.context, age_bound_ms=self.age_bound_ms,
                    driver_advisory=self.driver_advisory)

    def acknowledgment(self):
        # Transmit enumerated values only. The other end renders its own text.
        return {"code": self.code, "context": self.context, "age_ms": self.age_bound_ms}

    @classmethod
    def from_ack(cls, data):
        if not isinstance(data, dict):
            return None
        code, context, age = data.get("code"), data.get("context"), data.get("age_ms")
        if (not isinstance(code, str) or code not in POLICY
                or not isinstance(context, str) or context not in ROAD_CONTEXTS
                or type(age) is not int or not 0 <= age <= MAX_REPORT_AGE_S * 1000):
            return None
        return cls(code, context, age)


def consistent_evidence(packet):
    """Check the reported trigger against the sender's frame, never against another camera."""
    kind, code = packet["hazard_type"], packet.get("evidence")
    if not isinstance(code, str) or (kind, code) not in ALERT_REASONS:
        return False
    width, height = packet["frame_size_px"]
    left, top, right, bottom = packet["bbox_px"]
    center = (left + right) / 2
    if code == "FORWARD":
        return in_forward_region(center, bottom, width, height, kind)
    if code == "CROSSING":
        return overlaps_crossing_region(left, top, right, bottom, width, height)
    return code == "RAPID" and in_rapid_approach_region(
        center, bottom, right - left, bottom - top, width, height,
    )


class RelevanceAgent:
    """Decide once per accepted message, retaining a short-lived driver warning queue."""

    def __init__(self, receiver, context="UNKNOWN"):
        if receiver not in (1, 2) or context not in ROAD_CONTEXTS:
            raise ValueError("Invalid receiver or road relationship")
        self.receiver = receiver
        self.context = context
        self.decisions = {}
        self.active = {}

    def reset(self):
        self.decisions.clear()
        self.active.clear()

    @property
    def wants_updates(self):
        """Only a following receiver can promote stronger camera evidence to WARN."""
        return self.context == f"V{3 - self.receiver}_LEADS"

    def current_warning(self, now):
        for mid, (until, _) in list(self.active.items()):
            if until <= now:
                del self.active[mid]
        # Dictionary order keeps the first accepted warning for equal priorities.
        return max(self.active, key=lambda mid: self.active[mid][1], default=None)

    def evaluate(self, packet, now):
        """Called only after transport, session and evidence freshness validation."""
        mid = packet["message_id"]
        if mid in self.decisions:
            return self.decisions[mid]
        age = now - packet["echo"]
        if (packet["sender"] != 3 - self.receiver or packet["receiver"] != self.receiver
                or not 0 <= age <= MAX_REPORT_AGE_S):
            raise ValueError("Report is stale or addressed to another vehicle")
        self.current_warning(now)
        decision = RelevanceDecision(self._classify(packet, age), self.context, round(age * 1000))
        self.decisions[mid] = decision
        if decision.action == "WARN":
            # A retry or delayed packet must never extend the original expiry.
            self.active[mid] = (now + WARNING_DISPLAY_S, PRIORITY[packet["hazard_type"]])
        return decision

    def _classify(self, packet, age):
        hazard = packet["hazard_type"]
        if self.context == "SEPARATE":
            return "OTHER_ROAD"
        if self.context == "UNKNOWN":
            return "UNKNOWN_ROUTE"
        if self.context in ("ADJACENT", "V1_LEFT", "V1_RIGHT"):
            return "OTHER_LANE" if hazard == HAZARDS["pothole"] else "BESIDE"
        if not self.wants_updates:
            return "BEHIND"
        if age > MAX_WARN_AGE_S:
            return "AGE"
        if packet["confidence"] < MIN_WARN_SCORE:
            return "SCORE"
        if not consistent_evidence(packet):
            return "EVIDENCE"
        if hazard == HAZARDS["vehicle"]:
            return "RAPID" if packet["evidence"] == "RAPID" else "RELATIVE"
        if hazard == HAZARDS["pedestrian"]:
            return "PERSON"
        if any(priority == PRIORITY[HAZARDS["pothole"]] for _, priority in self.active.values()):
            return "ROAD_CLUSTER"
        return "POTHOLE"
