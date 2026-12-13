"""Find possible hazards using the position of tracked objects in a video."""

import argparse
from collections import defaultdict, deque
import csv
from pathlib import Path
from tempfile import TemporaryDirectory


FORWARD_LEFT = 0.35
FORWARD_RIGHT = 0.65
FORWARD_TOP = 0.50
HAZARD_TYPE = "POSSIBLE_CLOSING_VEHICLE_AHEAD"
PEDESTRIAN_HAZARD = "POSSIBLE_PEDESTRIAN_AHEAD"
POTHOLE_HAZARD = "POSSIBLE_POTHOLE_AHEAD"
PEDESTRIAN_LOOKBACK = 5
HAZARD_COLUMNS = ("track_id", "assessment")
MOTION_COLUMNS = (
    "track_id", "vehicle_type", "frame_number", "movement",
    "center_x", "y_max", "area_growth_percent",
)
TRACK_COLUMNS = ("track_id", "vehicle_type", "frame_number", "x_min", "x_max", "y_max")
EVENT_COLUMNS = (
    "track_id", "vehicle_type", "hazard_type", "first_evidence_frame",
    "trigger_frame", "center_x", "bottom_y", "area_growth_percent",
)


def read_report(path, required_columns):
    if not path.is_file():
        raise SystemExit(f"Report not found at {path}")

    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.DictReader(source)
        missing = set(required_columns).difference(rows.fieldnames or ())
        if missing:
            raise SystemExit(f"{path.name} is missing columns {', '.join(sorted(missing))}")
        yield from rows


def forward_limits(bottom_fraction, hazard_type=None):
    # The near road occupies more of the image as pavement approaches the camera.
    # Keep pedestrians and vehicles on their existing motion/forward checks.
    margin = 0.40 * max(0, bottom_fraction - FORWARD_TOP) if hazard_type == POTHOLE_HAZARD else 0
    return FORWARD_LEFT - margin, FORWARD_RIGHT + margin


def in_forward_region(center_x, bottom_y, width, height, hazard_type=None):
    left, right = forward_limits(bottom_y / height, hazard_type)
    return width * left <= center_x <= width * right and height * FORWARD_TOP <= bottom_y <= height


def in_rapid_approach_region(center_x, bottom_y, box_width, box_height, width, height):
    """Position and size checks shared by the sender and receiver."""
    return (
        0.40 * width <= center_x <= 0.60 * width
        and 0.25 * height <= bottom_y < FORWARD_TOP * height
        and box_height >= 0.10 * height and box_width >= 0.04 * width
    )


def overlaps_crossing_region(left, top, right, bottom, width, height):
    overlap = min(right, width * FORWARD_RIGHT) - max(left, width * FORWARD_LEFT)
    return (
        height * FORWARD_TOP <= bottom <= height and bottom - top >= 0.25 * height
        and right > left and overlap >= 0.10 * (right - left)
    )


def rapid_central_approach(row, width, height):
    """Allow earlier vehicle evidence above the usual lower-half boundary.

    Expansion in both axes and a descending bottom edge are image cues only.
    They cannot establish the vehicle's heading or which lane it occupies.
    """
    box_height = float(row.get("box_height") or 0)
    return (
        in_rapid_approach_region(float(row["center_x"]), float(row["y_max"]),
                                 float(row.get("box_width") or 0), box_height, width, height)
        and float(row.get("area_growth_percent") or 0) >= 20
        and float(row.get("min_edge_growth_percent") or 0) >= 7
        and float(row.get("bottom_shift_px") or 0) >= 0.10 * box_height
    )


def spans_lower_frame(row, width, height, bottom_y):
    """Recognize full-width detections of the camera vehicle's hood."""
    x_min, x_max = row.get("x_min"), row.get("x_max")
    if bottom_y < 0.90 * height or x_min in (None, "") or x_max in (None, ""):
        return False
    # Low, shallow boxes on the hood sometimes leave a small margin on each side.
    low_strip = float(row.get("y_min") or 0) >= 0.65 * height
    margin = 0.06 if low_strip else 0.01
    return float(x_min) <= margin * width and float(x_max) >= (1 - margin) * width


class ForwardEvidence:
    """Apply the same consecutive-frame rule to CSV analysis and playing video."""

    def __init__(self, width, height, hazard_type):
        self.width = width
        self.height = height
        self.hazard_type = hazard_type
        self.last_frame = {}
        self.triggered = set()
        self.reasons = {}
        self.pedestrian_positions = defaultdict(lambda: deque(maxlen=PEDESTRIAN_LOOKBACK + 1))

    def pedestrian_entering_region(self, row, track_id, frame, center_x, bottom_y):
        """A crossing person's near side can enter the forward region before their center."""
        history = self.pedestrian_positions[track_id]
        if history and frame != history[-1][0] + 1:
            history.clear()
        distance = abs(center_x - self.width / 2)
        history.append((frame, distance))
        if len(history) <= PEDESTRIAN_LOOKBACK or history[0][1] - distance < 0.01 * self.width:
            return False
        if row.get("y_min") in (None, ""):
            return False
        return overlaps_crossing_region(float(row["x_min"]), float(row["y_min"]), float(row["x_max"]),
                                        bottom_y, self.width, self.height)

    def observe(self, row):
        track_id = int(row["track_id"])
        if track_id in self.triggered:
            return None
        frame = int(row["frame_number"])
        bottom_y = float(row["y_max"])
        vehicle = self.hazard_type == HAZARD_TYPE
        if vehicle:
            if row["movement"] != "APPARENTLY_CLOSING" or spans_lower_frame(row, self.width, self.height, bottom_y):
                self.reasons[track_id] = row["movement"]
                return None
            center_x = float(row["center_x"])
        else:
            center_x = (float(row["x_min"]) + float(row["x_max"])) / 2
        entering = self.hazard_type == PEDESTRIAN_HAZARD and self.pedestrian_entering_region(
            row, track_id, frame, center_x, bottom_y,
        )
        if in_forward_region(center_x, bottom_y, self.width, self.height, self.hazard_type):
            reason = "FORWARD"
        elif entering:
            reason = "CROSSING"
        elif vehicle and rapid_central_approach(row, self.width, self.height):
            reason = "RAPID"
        else:
            self.reasons[track_id] = "OUTSIDE"
            return None

        previous = self.last_frame.get(track_id)
        self.last_frame[track_id] = frame
        if previous != frame - 1:
            self.reasons[track_id] = "FIRST_FRAME"
            return None

        self.triggered.add(track_id)
        self.reasons[track_id] = reason
        return {
            "track_id": track_id,
            "vehicle_type": row["vehicle_type"],
            "hazard_type": self.hazard_type,
            "first_evidence_frame": previous,
            "trigger_frame": frame,
            "center_x": round(center_x, 2),
            "bottom_y": bottom_y if vehicle else round(bottom_y, 2),
            "area_growth_percent": row.get("area_growth_percent", ""),
        }


def find_forward_closing_events(motion, candidate_ids, width, height):
    evidence = ForwardEvidence(width, height, HAZARD_TYPE)
    candidates = (row for row in motion if int(row["track_id"]) in candidate_ids)
    return [event for row in candidates if (event := evidence.observe(row))]


def write_vehicle_events(hazard_path, width, height):
    clip_name = hazard_path.stem.removesuffix("_hazard_report")
    motion_path = hazard_path.with_name(f"{clip_name}_motion_report.csv")
    output_path = hazard_path.with_name(f"{clip_name}_semantic_hazard_report.csv")

    candidate_ids = {
        int(row["track_id"])
        for row in read_report(hazard_path, HAZARD_COLUMNS)
        if row["assessment"] == "POTENTIAL_HAZARD"
    }
    events = find_forward_closing_events(
        read_report(motion_path, MOTION_COLUMNS), candidate_ids, width, height,
    )

    write_events(output_path, events)

    print(f"Potential hazards reviewed: {len(candidate_ids)}")
    print(f"{HAZARD_TYPE}: {len(events)}")
    print(f"Semantic hazard report saved to {output_path}")
    return output_path


def write_presence_events(tracks_path, width, height, hazard_type):
    """Flag a pedestrian or pothole after two consecutive forward observations."""
    evidence = ForwardEvidence(width, height, hazard_type)
    tracks = read_report(tracks_path, TRACK_COLUMNS)
    events = [event for row in tracks if (event := evidence.observe(row))]

    clip_name = tracks_path.stem.removesuffix("_tracks")
    output_path = tracks_path.with_name(f"{clip_name}_semantic_hazard_report.csv")
    write_events(output_path, events)
    print(f"{hazard_type}: {len(events)}")
    print(f"Semantic hazard report saved to {output_path}")
    return output_path


def write_events(output_path, events):
    with TemporaryDirectory(dir=output_path.parent) as temporary_dir:
        temporary_report = Path(temporary_dir) / output_path.name
        with temporary_report.open("w", encoding="utf-8", newline="") as destination:
            writer = csv.DictWriter(destination, EVENT_COLUMNS)
            writer.writeheader()
            writer.writerows(events)

        temporary_report.replace(output_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hazard_csv", type=Path, help="Path to the hazard assessment CSV")
    parser.add_argument("--frame-width", type=int, required=True)
    parser.add_argument("--frame-height", type=int, required=True)
    args = parser.parse_args()
    if args.frame_width <= 0 or args.frame_height <= 0:
        parser.error("Frame width and height must be positive")

    write_vehicle_events(args.hazard_csv.resolve(), args.frame_width, args.frame_height)


if __name__ == "__main__":
    main()
