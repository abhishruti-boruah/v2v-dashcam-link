"""Assess potential vehicle hazards from the Class 1 motion report."""

import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory


MIN_OBSERVATIONS = 3
RAPID_GROWTH_PERCENT = 40.0
MIN_CLOSING_OBSERVATIONS = 2
INPUT_COLUMNS = ("track_id", "vehicle_type", "frame_number", "movement", "area_growth_percent")
REPORT_COLUMNS = (
    "track_id", "vehicle_type", "first_frame", "last_frame", "observation_count",
    "closing_observations", "peak_area_growth_percent", "peak_growth_frame",
    "assessment", "reason",
)


def assess_track(track_id, observations):
    frames = [int(row["frame_number"]) for row in observations]
    vehicle_types = Counter(row["vehicle_type"] for row in observations)
    closing_count = sum(row["movement"] == "APPARENTLY_CLOSING" for row in observations)
    growth_samples = [
        (float(row["area_growth_percent"]), frame)
        for row, frame in zip(observations, frames)
        if row["area_growth_percent"]
    ]
    peak_growth, peak_frame = max(growth_samples, key=lambda sample: sample[0], default=(None, None))

    assessment = "MONITOR"
    if len(frames) < MIN_OBSERVATIONS:
        reason = f"Fewer than {MIN_OBSERVATIONS} observations"
    elif peak_growth is None:
        reason = "No motion estimates for this track yet"
    elif peak_growth >= RAPID_GROWTH_PERCENT:
        assessment = "POTENTIAL_HAZARD"
        reason = f"Bounding-box area grew by at least {RAPID_GROWTH_PERCENT:g}%"
    elif closing_count >= MIN_CLOSING_OBSERVATIONS:
        assessment = "POTENTIAL_HAZARD"
        reason = f"Apparent closing in at least {MIN_CLOSING_OBSERVATIONS} observations"
    else:
        reason = "Apparent closing evidence below the hazard thresholds"

    return {
        "track_id": track_id,
        "vehicle_type": vehicle_types.most_common(1)[0][0],
        "first_frame": min(frames),
        "last_frame": max(frames),
        "observation_count": len(frames),
        "closing_observations": closing_count,
        "peak_area_growth_percent": peak_growth,
        "peak_growth_frame": peak_frame,
        "assessment": assessment,
        "reason": reason,
    }


def write_hazard_report(motion_path, *, event_path=None):
    if not motion_path.is_file():
        raise SystemExit(f"Motion report not found at {motion_path}")

    observations_by_track = defaultdict(list)
    with motion_path.open(encoding="utf-8-sig", newline="") as source:
        motion = csv.DictReader(source)
        missing = set(INPUT_COLUMNS).difference(motion.fieldnames or ())
        if missing:
            raise SystemExit(f"Motion report is missing columns {', '.join(sorted(missing))}")

        for row in motion:
            observations_by_track[int(row["track_id"])].append(row)

    assessments = [
        assess_track(track_id, observations)
        for track_id, observations in sorted(observations_by_track.items())
    ]
    if event_path is not None:
        # Mixed camera runs use the same forward evidence as the UDP sender.
        with event_path.open(encoding="utf-8-sig", newline="") as source:
            warnings = {int(row["track_id"]): row for row in csv.DictReader(source)}
        for row in assessments:
            event = warnings.get(row["track_id"])
            row["assessment"] = "POTENTIAL_HAZARD" if event else "MONITOR"
            row["reason"] = (f"{event['hazard_type']} at frame {event['trigger_frame']}" if event
                             else "Forward warning conditions not met")
    clip_name = motion_path.stem.removesuffix("_motion_report")
    report_path = motion_path.with_name(f"{clip_name}_hazard_report.csv")
    with TemporaryDirectory(dir=report_path.parent) as temporary_dir:
        temporary_report = Path(temporary_dir) / report_path.name
        with temporary_report.open("w", encoding="utf-8", newline="") as destination:
            writer = csv.DictWriter(destination, REPORT_COLUMNS)
            writer.writeheader()
            writer.writerows(assessments)

        temporary_report.replace(report_path)

    counts = Counter(row["assessment"] for row in assessments)
    print(f"Tracks assessed: {len(assessments)}")
    print(f"POTENTIAL_HAZARD: {counts['POTENTIAL_HAZARD']}")
    print(f"MONITOR: {counts['MONITOR']}")
    print(f"Hazard report saved to {report_path}")
    return report_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("motion_csv", type=Path, help="Path to the motion report CSV")
    write_hazard_report(parser.parse_args().motion_csv.resolve())


if __name__ == "__main__":
    main()
