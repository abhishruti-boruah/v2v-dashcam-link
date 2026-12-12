"""Detect vehicles, pedestrians and potholes in a recorded road video."""

import argparse
from dataclasses import dataclass
from itertools import count
from pathlib import Path

from road_classes import category
from road_detection import Detector, scan_video

PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_REPORTS = PROJECT_DIR / "03_Detection_Reports"


@dataclass(frozen=True)
class TrackingRun:
    csv_path: Path
    width: int
    height: int


def reserve_tracking_directory(reports_dir, clip_name):
    reports_dir.mkdir(parents=True, exist_ok=True)
    base_name = f"{clip_name}_tracking"
    output_dir = reports_dir / base_name
    for suffix in count(2):
        try:
            output_dir.mkdir()
        except FileExistsError:
            output_dir = reports_dir / f"{base_name}-{suffix}"
        else:
            return output_dir


def detector_with_weights(path):
    """Allow a local YOLO override while retaining coverage for the other categories."""
    from ultralytics import YOLO

    if not path.is_file():
        raise SystemExit(f"YOLO weights not found at {path}")
    model = YOLO(str(path), task="detect")
    labels = {i: name.lower() for i, name in model.names.items() if category(name)}
    if not labels:
        raise SystemExit(f"{path.name} has no matching road classes.")
    aliases = {"pedestrian": "person", "potholes": "pothole", "d40": "pothole"}
    labels = {i: aliases.get(name, name) for i, name in labels.items()}
    base = Detector()
    base.networks = [
        (net, {i: name for i, name in names.items() if name not in labels.values()}, threshold)
        for net, names, threshold in base.networks if set(names.values()).difference(labels.values())
    ]

    def detect(frame):
        yield from base(frame)
        result = model.predict(source=frame, classes=list(labels), conf=0.25, iou=0.5, device="cpu",
                               dnn=path.suffix.lower() == ".onnx", verbose=False)[0]
        for x1, y1, x2, y2, confidence, index in result.boxes.data.tolist():
            box = tuple(map(round, (x1, y1, x2, y2)))
            if box[2] > box[0] and box[3] > box[1]:
                yield labels[int(index)], round(confidence, 4), box
    return detect


def track_video(video_path, *, weights_path=None, reports_dir=DEFAULT_REPORTS):
    if not video_path.is_file():
        raise SystemExit(f"Road video not found at {video_path}")
    detector = detector_with_weights(weights_path) if weights_path else Detector()
    output = reserve_tracking_directory(reports_dir, video_path.stem)
    print(f"Checking {video_path.name} for vehicles, pedestrians and potholes", flush=True)
    csv_path = output / f"{video_path.stem}_tracks.csv"
    info = scan_video(video_path, csv_path, annotated=output / f"{video_path.stem}.avi", detector=detector)
    print(f"Frames processed: {info.frames}")
    print(f"Annotated video and tracking CSV saved in {output}")
    return TrackingRun(csv_path, info.width, info.height)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path, help="Path to the road video")
    track_video(parser.parse_args().video.resolve())


if __name__ == "__main__":
    main()
