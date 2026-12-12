"""Estimate apparent vehicle motion from the tracking CSV."""

import argparse
from collections import Counter, defaultdict, deque
import csv
from pathlib import Path
from tempfile import TemporaryDirectory

from road_classes import category

LOOKBACK_FRAMES = 5
AREA_CHANGE_THRESHOLD = 10.0  # Percent change needed to label closing or receding.
MIN_EDGE_GROWTH = 1.03  # A newly uncovered side of a car can inflate area alone.
BOX_COLUMNS = ("x_min", "y_min", "x_max", "y_max")
TRACK_COLUMNS = ("frame_number", "track_id", "vehicle_type", "confidence", *BOX_COLUMNS)
MOTION_COLUMNS = (
    *TRACK_COLUMNS, "center_x", "center_y", "box_width", "box_height", "box_area",
    "area_growth_percent", "min_edge_growth_percent", "bottom_shift_px", "movement",
)


def motion_rows(tracks):
    history_by_track = defaultdict(lambda: deque(maxlen=LOOKBACK_FRAMES + 1))
    for row in tracks:
        frame_number = int(row["frame_number"])
        track_id = int(row["track_id"])
        x_min, y_min, x_max, y_max = (float(row[column]) for column in BOX_COLUMNS)
        width = max(0.0, x_max - x_min)
        height = max(0.0, y_max - y_min)
        area = width * height

        # The same van can alternate between car and truck while keeping its track.
        group = category(row["vehicle_type"]) or row["vehicle_type"]
        history = history_by_track[(track_id, group)]
        if history and (frame_number != history[-1][0] + 1 or area == 0):
            history.clear()
        if area > 0:
            history.append((frame_number, area, width, height, y_max))

        growth_percent = ""
        edge_growth = bottom_shift = ""
        movement = "INSUFFICIENT_HISTORY"
        if len(history) == LOOKBACK_FRAMES + 1:
            _, previous_area, previous_width, previous_height, previous_bottom = history[0]
            change = 100 * (area - previous_area) / previous_area
            growth_percent = round(change, 2)
            edge_growth = round(100 * (min(width / previous_width, height / previous_height) - 1), 2)
            bottom_shift = round(y_max - previous_bottom, 2)
            if (change >= AREA_CHANGE_THRESHOLD and width >= previous_width * MIN_EDGE_GROWTH
                    and height >= previous_height * MIN_EDGE_GROWTH):
                movement = "APPARENTLY_CLOSING"
            elif change >= AREA_CHANGE_THRESHOLD:
                movement = "INCONSISTENT_GROWTH"
            elif change <= -AREA_CHANGE_THRESHOLD:
                movement = "APPARENTLY_RECEDING"
            else:
                movement = "SIZE_STABLE"

        yield {
            **row,
            "center_x": round((x_min + x_max) / 2, 2),
            "center_y": round((y_min + y_max) / 2, 2),
            "box_width": round(width, 2),
            "box_height": round(height, 2),
            "box_area": round(area, 2),
            "area_growth_percent": growth_percent,
            "min_edge_growth_percent": edge_growth,
            "bottom_shift_px": bottom_shift,
            "movement": movement,
        }


def write_motion_report(tracks_path):
    if not tracks_path.is_file():
        raise SystemExit(f"Tracking CSV not found at {tracks_path}")

    clip_name = tracks_path.stem.removesuffix("_tracks")
    report_path = tracks_path.with_name(f"{clip_name}_motion_report.csv")
    counts = Counter()
    with TemporaryDirectory(dir=report_path.parent) as temporary_dir:
        temporary_report = Path(temporary_dir) / report_path.name
        with tracks_path.open(encoding="utf-8-sig", newline="") as source:
            tracks = csv.DictReader(source)
            missing = set(TRACK_COLUMNS).difference(tracks.fieldnames or ())
            if missing:
                raise SystemExit(f"Tracking CSV is missing columns {', '.join(sorted(missing))}")

            with temporary_report.open("w", encoding="utf-8", newline="") as destination:
                writer = csv.DictWriter(destination, MOTION_COLUMNS, extrasaction="ignore")
                writer.writeheader()
                for observation in motion_rows(tracks):
                    writer.writerow(observation)
                    counts[observation["movement"]] += 1

        temporary_report.replace(report_path)

    print(f"Object observations analyzed: {sum(counts.values())}")
    for movement, count in counts.items():
        print(f"{movement}: {count}")
    print(f"Motion report saved to {report_path}")
    return report_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tracks_csv", type=Path, help="Path to the tracking CSV")
    write_motion_report(parser.parse_args().tracks_csv.resolve())


if __name__ == "__main__":
    main()
