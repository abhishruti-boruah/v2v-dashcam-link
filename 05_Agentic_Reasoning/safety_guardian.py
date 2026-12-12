"""Approve driver alerts from simulated road evidence."""

from dataclasses import dataclass
from math import isfinite

from cooperative_fusion import MAX_REPORT_AGE_S


HAZARD_PRIORITIES = {
    "SLOW_VEHICLE_AHEAD": "MEDIUM", "SUDDEN_BRAKING_AHEAD": "HIGH", "STOPPED_VEHICLE_AHEAD": "HIGH",
    "PEDESTRIAN_PATH_CONFLICT": "HIGH", "POTHOLE_AHEAD": "MEDIUM",
}
WARNING_DISTANCES_M = {"MEDIUM": (30.0, 45.0), "HIGH": (30.0, 55.0)}
MAX_LATERAL_OFFSET_M = 2.0
ACTIVE_STATES = {"CORROBORATED_HAZARD", "LOCAL_ONLY_HAZARD", "REMOTE_REPORT_NOT_CORROBORATED_LOCALLY"}


@dataclass(frozen=True)
class Decision:
    level: str
    reason: str
    event_id: str = ""
    hazard_type: str = ""
    evidence: str = ""
    priority: str = ""
    distance_m: float | None = None
    age_s: float | None = None
    sender: str = ""
    message_id: str = ""


def finite_number(value):
    return type(value) is int or (type(value) is float and isfinite(value))


def evaluate_evidence(row, observation, *, ego_x, ego_y, heading, now, proposed_action="WARN"):
    evidence = row["fusion_status"]
    event_id = row["event_id"]
    if evidence not in ACTIVE_STATES or observation is None:
        return Decision("CLEAR", row["reason"], event_id, evidence=evidence)

    hazard_type = observation.get("hazard_type", "")
    priority = HAZARD_PRIORITIES.get(hazard_type)
    if not event_id or observation.get("event_id") != event_id or priority is None:
        return Decision("CLEAR", "Unsupported or mismatched hazard evidence", event_id, evidence=evidence)

    local = evidence != "REMOTE_REPORT_NOT_CORROBORATED_LOCALLY"
    sent_at = observation.get("sent_at_s")
    peer_at = row.get("remote_sent_at_s")
    if not finite_number(sent_at) or not 0 <= now - sent_at <= MAX_REPORT_AGE_S:
        return Decision("CLEAR", "Hazard evidence is expired or has an invalid time", event_id, evidence=evidence)
    if evidence == "CORROBORATED_HAZARD" and (
        not finite_number(peer_at) or not 0 <= now - peer_at <= MAX_REPORT_AGE_S
    ):
        return Decision("CLEAR", "Corroborating evidence is expired or has an invalid time", event_id, evidence=evidence)

    target_x = observation.get("hazard_position_m")
    target_y = observation.get("hazard_lateral_m")
    if not finite_number(target_x) or not finite_number(target_y):
        return Decision("CLEAR", "Hazard position is unavailable", event_id, evidence=evidence)

    distance = (target_x - ego_x) * heading
    age = now - (peer_at if evidence == "CORROBORATED_HAZARD" else sent_at)
    details = dict(
        event_id=event_id, hazard_type=hazard_type, evidence=evidence, priority=priority,
        distance_m=round(distance, 1), age_s=round(age, 3),
        sender=row.get("remote_vehicle_id") or observation.get("sender", ""),
        message_id=row.get("remote_message_id") or observation.get("message_id", ""),
    )
    if distance <= 0 or abs(target_y - ego_y) > MAX_LATERAL_OFFSET_M:
        return Decision("CLEAR", "Hazard is outside the forward path", **details)

    local_limit, peer_limit = WARNING_DISTANCES_M[priority]
    if distance > (local_limit if local else peer_limit):
        return Decision("MONITOR", "Hazard is beyond the warning distance", **details)
    if proposed_action != "WARN":
        return Decision("MONITOR", "Coordinator proposes monitoring", **details)
    return Decision("WARNING", "Fresh evidence of a hazard in the forward path", **details)


def select_decision(decisions):
    levels = {"CLEAR": 0, "MONITOR": 1, "WARNING": 2}
    priorities = {"": 0, "MEDIUM": 1, "HIGH": 2}
    return max(decisions, key=lambda decision: (
        levels[decision.level], priorities[decision.priority],
        -(decision.distance_m if decision.distance_m is not None else float("inf")),
    ), default=Decision("CLEAR", "No current hazard evidence"))
