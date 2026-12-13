"""Test cooperative hazard fusion with simulated incoming V2V reports."""

import argparse
import csv
from collections import Counter
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory


EGO_VEHICLE = "VEHICLE_01"
SIMULATION_TIME_S = 10.0
MAX_REPORT_AGE_S = 2.0
DEFAULT_DEMO_HAZARD = "POSSIBLE_CLOSING_VEHICLE_AHEAD"
INPUT_COLUMNS = ("track_id", "hazard_type", "trigger_frame")
REPORT_COLUMNS = (
    "run_mode", "event_id", "fusion_status", "local_track_id", "local_frame",
    "local_hazard_type", "remote_message_id", "remote_vehicle_id", "remote_hazard_type",
    "remote_sent_at_s", "remote_age_s", "reason",
)


def demo_reports(local_events, now, hazard_type=DEFAULT_DEMO_HAZARD):
    reports = []
    if local_events:
        first_event = next(iter(local_events))
        reports.append({
            "message_id": "DEMO_MSG_01", "event_id": first_event, "sender": "VEHICLE_02",
            "hazard_type": local_events[first_event]["hazard_type"], "sent_at_s": now - 0.5,
        })

    reports.extend([
        {
            "message_id": "DEMO_MSG_02", "event_id": "DEMO_REMOTE_ONLY", "sender": "VEHICLE_03",
            "hazard_type": hazard_type, "sent_at_s": now - 0.8,
        },
        {
            "message_id": "DEMO_MSG_03", "event_id": "DEMO_STALE", "sender": "VEHICLE_02",
            "hazard_type": hazard_type, "sent_at_s": now - 3.0,
        },
        {
            "message_id": "DEMO_MSG_04", "sender": "VEHICLE_03",
            "hazard_type": hazard_type, "sent_at_s": now - 0.2,
        },
    ])
    return reports


def assess_remote_report(report, local, age, *, ego_vehicle=EGO_VEHICLE):
    required = ("message_id", "event_id", "sender", "hazard_type")
    if any(not report.get(field) for field in required) or age is None or not isfinite(age):
        return "INSUFFICIENT_EVIDENCE", "Missing event, sender, hazard type, message ID, or timestamp"
    if report["sender"] == ego_vehicle or age < 0:
        return "INSUFFICIENT_EVIDENCE", "Self report or future timestamp"
    if age > MAX_REPORT_AGE_S:
        return "STALE_REMOTE_REPORT", f"Report exceeds the {MAX_REPORT_AGE_S:g}-second freshness limit"
    if local is None:
        return "REMOTE_REPORT_NOT_CORROBORATED_LOCALLY", "Fresh remote report with no local event match"
    if report["hazard_type"] != local["hazard_type"]:
        return "INSUFFICIENT_EVIDENCE", "Event IDs match but the hazard types differ"
    return "CORROBORATED_HAZARD", "Fresh report matches the local event ID and hazard type"


def report_age(now, sent_at):
    """Return a finite numeric age, or None for invalid timestamps."""
    if type(now) not in (int, float) or type(sent_at) not in (int, float):
        return None
    try:
        age = now - sent_at
        return age if isfinite(age) else None
    except OverflowError:
        return None


def fuse_reports(local_events, remote_reports, now, *, ego_vehicle=EGO_VEHICLE):
    corroborated = set()
    for report in remote_reports:
        event_id = report.get("event_id", "")
        local = local_events.get(event_id)
        sent_at = report.get("sent_at_s")
        age = report_age(now, sent_at)
        status, reason = assess_remote_report(report, local, age, ego_vehicle=ego_vehicle)
        if status == "CORROBORATED_HAZARD":
            corroborated.add(event_id)

        yield {
            "run_mode": "OFFLINE_SIMULATION",
            "event_id": event_id,
            "fusion_status": status,
            "local_track_id": local["track_id"] if local else "",
            "local_frame": local["trigger_frame"] if local else "",
            "local_hazard_type": local["hazard_type"] if local else "",
            "remote_message_id": report.get("message_id", ""),
            "remote_vehicle_id": report.get("sender", ""),
            "remote_hazard_type": report.get("hazard_type", ""),
            "remote_sent_at_s": sent_at,
            "remote_age_s": round(age, 3) if age is not None else "",
            "reason": reason,
        }

    for event_id, local in local_events.items():
        if event_id in corroborated:
            continue
        yield {
            "run_mode": "OFFLINE_SIMULATION",
            "event_id": event_id,
            "fusion_status": "LOCAL_ONLY_HAZARD",
            "local_track_id": local["track_id"],
            "local_frame": local["trigger_frame"],
            "local_hazard_type": local["hazard_type"],
            "reason": "Local event without a matching fresh remote report",
        }


def write_cooperative_report(semantic_path, hazard_type=DEFAULT_DEMO_HAZARD, *, simulate=True):
    if not semantic_path.is_file():
        raise SystemExit(f"Semantic hazard report not found at {semantic_path}")

    with semantic_path.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.DictReader(source)
        missing = set(INPUT_COLUMNS).difference(rows.fieldnames or ())
        if missing:
            raise SystemExit(f"Semantic hazard report is missing columns {', '.join(sorted(missing))}")
        prefix = "DEMO_EVENT" if simulate else "LOCAL_EVENT"
        local_events = {f"{prefix}_{index:03d}": row for index, row in enumerate(rows, start=1)}

    remote_reports = demo_reports(local_events, SIMULATION_TIME_S, hazard_type) if simulate else []
    results = list(fuse_reports(local_events, remote_reports, SIMULATION_TIME_S))
    if not simulate:
        for row in results:
            row["run_mode"] = "OFFLINE_VIDEO"
    clip_name = semantic_path.stem.removesuffix("_semantic_hazard_report")
    report_path = semantic_path.with_name(f"{clip_name}_cooperative_hazard_report.csv")
    with TemporaryDirectory(dir=report_path.parent) as temporary_dir:
        temporary_report = Path(temporary_dir) / report_path.name
        with temporary_report.open("w", encoding="utf-8", newline="") as destination:
            writer = csv.DictWriter(destination, REPORT_COLUMNS)
            writer.writeheader()
            writer.writerows(results)

        temporary_report.replace(report_path)

    print(f"Local hazards loaded: {len(local_events)}")
    if simulate:
        print(f"Simulated incoming reports: {len(remote_reports)}")
    for status, count in Counter(row["fusion_status"] for row in results).items():
        print(f"{status}: {count}")
    print(f"Cooperative hazard report saved to {report_path}")
    return report_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("semantic_csv", type=Path, help="Path to the semantic hazard report CSV")
    write_cooperative_report(parser.parse_args().semantic_csv.resolve())


if __name__ == "__main__":
    main()
