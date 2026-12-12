"""One set of warning rules for live playback and offline camera reports."""

from collections import Counter
import csv

from road_classes import category
from semantic_hazard_detection import ForwardEvidence, HAZARD_TYPE, PEDESTRIAN_HAZARD, spans_lower_frame, write_events

HAZARDS = {
    "vehicle": HAZARD_TYPE,
    "pedestrian": PEDESTRIAN_HAZARD,
    "pothole": "POSSIBLE_POTHOLE_AHEAD",
}
DESCRIPTIONS = {
    HAZARD_TYPE: "Approaching vehicle",
    HAZARDS["pedestrian"]: "Pedestrian ahead",
    HAZARDS["pothole"]: "Possible pothole",
}
WARNING_CONFIDENCE = {"vehicle": 0.5, "pedestrian": 0.5, "pothole": 0.4}


def visible(row, width, height):
    group = category(row["vehicle_type"])
    return group is not None and not (
        group == "vehicle" and spans_lower_frame(row, width, height, float(row["y_max"]))
    )


class CameraEvidence:
    def __init__(self, width, height):
        self.rules = {group: ForwardEvidence(width, height, hazard) for group, hazard in HAZARDS.items()}
        self.width = width
        self.height = height

    def observe(self, row):
        group = category(row["vehicle_type"])
        if not group or not WARNING_CONFIDENCE[group] <= float(row["confidence"]) <= 1:
            return None
        if not visible(row, self.width, self.height):
            return None
        return self.rules[group].observe(row)

    def warned(self, row):
        rule = self.rules[category(row["vehicle_type"])]
        return int(row["track_id"]) in rule.triggered


def write_camera_events(motion_path, width, height):
    evidence = CameraEvidence(width, height)
    with motion_path.open(encoding="utf-8-sig", newline="") as source:
        events = [event for row in csv.DictReader(source) if (event := evidence.observe(row))]
    stem = motion_path.stem.removesuffix("_motion_report")
    output = motion_path.with_name(f"{stem}_semantic_hazard_report.csv")
    write_events(output, events)
    counts = Counter(event["hazard_type"] for event in events)
    for hazard, description in DESCRIPTIONS.items():
        print(f"{description}: {counts[hazard]}")
    print(f"Semantic hazard report saved to {output}")
    return output
