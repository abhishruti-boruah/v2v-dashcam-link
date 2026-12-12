"""Combine local and peer observations and route a proposal to the guardian."""

from dataclasses import dataclass

from cooperative_fusion import EGO_VEHICLE, fuse_reports
from road_messages import associate_road_report
from safety_guardian import Decision, evaluate_evidence, select_decision


REMOTE_ONLY = "REMOTE_REPORT_NOT_CORROBORATED_LOCALLY"
EVIDENCE_ORDER = {"CORROBORATED_HAZARD": 3, "LOCAL_ONLY_HAZARD": 2, REMOTE_ONLY: 1}


@dataclass(frozen=True)
class Assessment:
    rows: list
    decision: Decision
    proposal: str
    proposal_source: str


def assess_scene(local_events, remote_reports, *, x, y, heading, now, proposer=None, ego_vehicle=EGO_VEHICLE):
    remote_reports = [associate_road_report(report, local_events) for report in remote_reports]
    rows = list(fuse_reports(local_events, remote_reports, now, ego_vehicle=ego_vehicle))
    report_by_message = {(report.get("sender"), report.get("message_id")): report for report in remote_reports}

    remote_types_by_event = {}
    for row in rows:
        if row["fusion_status"] == REMOTE_ONLY:
            remote_types_by_event.setdefault(row["event_id"], set()).add(row["remote_hazard_type"])

    candidates = {}
    position = dict(ego_x=x, ego_y=y, heading=heading, now=now)
    for row in rows:
        status = row["fusion_status"]
        event_id = row["event_id"]
        observation = local_events.get(event_id)
        if status == REMOTE_ONLY:
            observation = report_by_message[row["remote_vehicle_id"], row["remote_message_id"]]
            if len(remote_types_by_event[event_id]) > 1:
                row.update(fusion_status="INSUFFICIENT_EVIDENCE", reason="Conflicting fresh peer hazard types")

        decision = evaluate_evidence(row, observation, **position)
        age = decision.age_s if decision.age_s is not None else float("inf")
        quality = EVIDENCE_ORDER.get(decision.evidence, 0) if decision.priority else 0
        previous = candidates.get(event_id)
        if previous is None or (quality, -age) > previous[0]:
            candidates[event_id] = ((quality, -age), decision, row, observation)

    baseline = select_decision(item[1] for item in candidates.values())
    proposal = "WARN" if baseline.level == "WARNING" else "MONITOR"
    source = "RULES"
    if proposer is not None and baseline.priority:
        proposed = proposer({
            "hazard_type": baseline.hazard_type, "priority": baseline.priority,
            "evidence": baseline.evidence, "distance_m": baseline.distance_m,
            "age_s": baseline.age_s, "simulation_time_s": now,
        })
        if proposed in ("MONITOR", "WARN"):
            proposal, source = proposed, "LLM"

    if baseline.event_id:
        _, _, row, observation = candidates[baseline.event_id]
        baseline = evaluate_evidence(row, observation, proposed_action=proposal, **position)
    return Assessment(rows, baseline, proposal, source)
