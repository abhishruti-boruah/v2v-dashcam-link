"""One set of warning rules for live playback and offline camera reports."""

from collections import Counter
import csv

from road_classes import category
from semantic_hazard_detection import (ForwardEvidence, HAZARD_TYPE, PEDESTRIAN_HAZARD, POTHOLE_HAZARD,
                                       spans_lower_frame, write_events)

HAZARDS = {
    "vehicle": HAZARD_TYPE,
    "pedestrian": PEDESTRIAN_HAZARD,
    "pothole": POTHOLE_HAZARD,
}
DESCRIPTIONS = {
    HAZARD_TYPE: "Approaching vehicle",
    HAZARDS["pedestrian"]: "Pedestrian ahead",
    HAZARDS["pothole"]: "Possible pothole",
}
WARNING_CONFIDENCE = {"vehicle": 0.5, "pedestrian": 0.5, "pothole": 0.4}
# Shared by the camera's follow-up check and the receiving agent.
MIN_WARN_SCORE = 0.60
ALERT_REASONS = {
    (HAZARDS["vehicle"], "FORWARD"): "Vehicle growing larger in the forward area",
    (HAZARDS["vehicle"], "RAPID"): "Rapid growth and downward motion near the center",
    (HAZARDS["pedestrian"], "CROSSING"): "Person moving into the forward area",
    (HAZARDS["pedestrian"], "FORWARD"): "Person in the forward area for two frames",
    (HAZARDS["pothole"], "FORWARD"): "Road damage in the forward area for two frames",
}
WATCH_REASONS = {
    "INSUFFICIENT_HISTORY": "Waiting for enough frames to estimate motion",
    "SIZE_STABLE": "Too little growth to indicate approach",
    "APPARENTLY_RECEDING": "Vehicle getting smaller in the image",
    "INCONSISTENT_GROWTH": "Width and height did not grow together",
    "OUTSIDE": "Outside the forward warning area",
    "FIRST_FRAME": "Waiting for a second qualifying frame",
}


def needs_stronger_evidence(report):
    return (report["confidence"] < MIN_WARN_SCORE
            or (report["hazard_type"] == HAZARDS["vehicle"] and report.get("evidence") != "RAPID"))


def visible(row, width, height):
    group = category(row["vehicle_type"])
    if group != "vehicle":
        return group is not None
    bottom = float(row["y_max"])
    if spans_lower_frame(row, width, height, bottom):
        return False
    # Some dashboard boxes stretch up the windscreen. Hide only low-score,
    # bottom-anchored boxes so this extra display filter cannot suppress an alert.
    return not (
        float(row.get("confidence", 1)) < WARNING_CONFIDENCE["vehicle"]
        and bottom >= 0.98 * height and float(row["y_min"]) >= 0.40 * height
        and float(row["x_max"]) - float(row["x_min"]) >= 0.95 * width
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

    def reason_code(self, row):
        group = category(row["vehicle_type"])
        if not self.warned(row) and float(row["confidence"]) < WARNING_CONFIDENCE[group]:
            return "LOW_SCORE"
        return self.rules[group].reasons.get(int(row["track_id"]))

    def explain(self, row):
        group = category(row["vehicle_type"])
        code = self.reason_code(row)
        if code == "LOW_SCORE":
            return f"Detection score below {WARNING_CONFIDENCE[group]:.0%} warning threshold"
        if self.warned(row):
            return ALERT_REASONS[HAZARDS[group], code]
        return WATCH_REASONS.get(code, "Monitoring this track")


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
