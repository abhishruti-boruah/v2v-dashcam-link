"""Shared-road packet metadata and association for localized observations."""

from math import hypot, isfinite


PROTOCOL_VERSION = 1
ROAD_FRAME = "shared_road_xy"
ASSOCIATION_TIME_S = 2.0
ASSOCIATION_DISTANCE_M = 8.0


def finite_number(value):
    # Bounded comparison also handles arbitrarily large JSON integers.
    return type(value) in (int, float) and -1_000_000 <= value <= 1_000_000 and isfinite(value)


def valid_road_report(report):
    confidence = report.get("confidence")
    return (
        type(report.get("version")) is int and report["version"] == PROTOCOL_VERSION
        and report.get("coordinate_frame") == ROAD_FRAME and report.get("position_unit") == "m"
        and report.get("event_scope") in ("shared", "observation")
        and report.get("severity") in ("MEDIUM", "HIGH")
        and finite_number(confidence) and 0 <= confidence <= 1
        and finite_number(report.get("hazard_position_m")) and finite_number(report.get("hazard_lateral_m"))
        and type(report.get("heading")) is int and report["heading"] in (-1, 1)
    )


def associate_road_report(remote, local_events):
    """Match separately identified observations once localized to the same road frame."""
    if remote.get("event_scope") != "observation" or not valid_road_report(remote):
        return remote

    candidates = []
    for event_id, local in local_events.items():
        if not valid_road_report(local) or local.get("event_scope") != "observation":
            continue
        if remote["hazard_type"] != local["hazard_type"] or remote["heading"] != local["heading"]:
            continue
        if not finite_number(remote.get("sent_at_s")) or not finite_number(local.get("sent_at_s")):
            continue
        time_gap = abs(remote["sent_at_s"] - local["sent_at_s"])
        distance = hypot(remote["hazard_position_m"] - local["hazard_position_m"],
                         remote["hazard_lateral_m"] - local["hazard_lateral_m"])
        if time_gap <= ASSOCIATION_TIME_S and distance <= ASSOCIATION_DISTANCE_M:
            candidates.append(event_id)

    if len(candidates) == 1:
        return {**remote, "observed_event_id": remote["event_id"], "event_id": candidates[0]}
    return {**remote, "observed_event_id": remote["event_id"], "event_id": f"{remote['sender']}/{remote['event_id']}"}
