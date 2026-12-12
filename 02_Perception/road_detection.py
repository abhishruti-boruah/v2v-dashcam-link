"""Detect road users and potholes on decoded frames, independent of the recording name."""

import csv
from dataclasses import dataclass
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from motion_analysis import TRACK_COLUMNS
from road_classes import ROAD_USERS, category

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
MODELS = ROOT / "Models"
ROAD_DAMAGE = {0: "pothole"}  # Other outputs are cracks and manholes.
INPUT_SIZE = 640
DETECTION_THRESHOLD = 0.25
MODEL_SPECS = {
    "road_users.onnx": (ROAD_USERS, DETECTION_THRESHOLD),
    "pothole_demo.onnx": (ROAD_DAMAGE, DETECTION_THRESHOLD),
    "pothole_roads.onnx": ({0: "pothole"}, 0.60),
}


def prepare_image(frame):
    height, width = frame.shape[:2]
    scale = INPUT_SIZE / max(height, width)
    w, h = max(1, round(width * scale)), max(1, round(height * scale))
    left, top = (INPUT_SIZE - w) // 2, (INPUT_SIZE - h) // 2
    padded = np.full((INPUT_SIZE, INPUT_SIZE, 3), 114, dtype=np.uint8)
    padded[top:top+h, left:left+w] = cv2.resize(frame, (w, h))
    return cv2.dnn.blobFromImage(padded, 1 / 255, swapRB=True), scale, left, top


def decode(predictions, names, transform, width, height, threshold=DETECTION_THRESHOLD):
    scale, left, top = transform
    scores = predictions[:, 4:]
    # Keep the best class across the whole network before selecting target labels.
    classes = scores.argmax(axis=1)
    confidences = scores[np.arange(len(scores)), classes]
    for class_id, label in names.items():
        selected = (classes == class_id) & (confidences >= threshold)
        if not selected.any():
            continue
        boxes = predictions[selected, :4].copy()
        boxes[:, :2] -= boxes[:, 2:] / 2
        probs = confidences[selected].tolist()
        for i in cv2.dnn.NMSBoxes(boxes.tolist(), probs, threshold, 0.5):
            x, y, w, h = boxes[i]
            x1 = max(0, round((float(x) - left) / scale))
            y1 = max(0, round((float(y) - top) / scale))
            x2 = min(width, round((float(x + w) - left) / scale))
            y2 = min(height, round((float(y + h) - top) / scale))
            if x1 < x2 and y1 < y2:
                yield label, round(probs[i], 4), (x1, y1, x2, y2)


class Detector:
    def __init__(self):
        # Limit CPU contention with the Tk window during first-time indexing.
        cv2.setNumThreads(4)
        self.networks = [
            (cv2.dnn.readNetFromONNX(str(MODELS / filename)), names, threshold)
            for filename, (names, threshold) in MODEL_SPECS.items()
        ]

    def __call__(self, frame):
        height, width = frame.shape[:2]
        blob, *transform = prepare_image(frame)
        potholes = []
        for net, names, threshold in self.networks:
            net.setInput(blob)
            for detection in decode(net.forward()[0].T, names, transform, width, height, threshold):
                if detection[0] == "pothole":
                    potholes.append(detection)
                else:
                    yield detection
        # Two networks can locate the same hole. Track the strongest box once.
        kept = []
        for detection in sorted(potholes, key=lambda item: item[1], reverse=True):
            if all(overlap(detection[2], box) <= 0.5 for box in kept):
                kept.append(detection[2])
                yield detection


def overlap(a, b):
    x1, y1, x2, y2 = a
    u1, v1, u2, v2 = b
    common = max(0, min(x2, u2) - max(x1, u1)) * max(0, min(y2, v2) - max(y1, v1))
    return common / ((x2 - x1) * (y2 - y1) + (u2 - u1) * (v2 - v1) - common)


class Tracker:
    """Match overlapping boxes one-to-one within a category. IDs are unique across models."""

    def __init__(self):
        self.active = {}
        self.next_id = 1

    def update(self, frame, detections):
        self.active = {i: item for i, item in self.active.items() if frame - item[0] <= 4}
        detections = list(detections)
        matches = []
        for index, (label, _, box) in enumerate(detections):
            group = category(label)
            for track_id, (last, previous_group, previous_box) in self.active.items():
                if previous_group == group and (score := overlap(box, previous_box)) >= 0.25:
                    matches.append((score / (frame - last), index, track_id))
        used = set()
        assigned = {}
        for _, index, track_id in sorted(matches, reverse=True):
            if index not in assigned and track_id not in used:
                assigned[index] = track_id
                used.add(track_id)
        for index, (label, confidence, box) in enumerate(detections):
            if index in assigned:
                track_id = assigned[index]
            else:
                track_id = self.next_id
                self.next_id += 1
            self.active[track_id] = (frame, category(label), box)
            yield (frame, track_id, label, confidence, *box)


@dataclass(frozen=True)
class VideoInfo:
    width: int
    height: int
    fps: float
    frames: int


def video_info(capture, path):
    if not capture.isOpened():
        raise ValueError(f"Cannot open {path.name}. Choose a readable video file.")
    info = VideoInfo(int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)), int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)),
                     capture.get(cv2.CAP_PROP_FPS), int(capture.get(cv2.CAP_PROP_FRAME_COUNT)))
    if min(info.width, info.height, info.frames) <= 0 or info.fps <= 0:
        raise ValueError(f"Invalid video dimensions, duration or frame rate in {path.name}")
    return info


def scan_video(path, destination, *, progress=None, annotated=None, detector=None):
    """Publish the CSV only after a full scan. The progress callback can cancel by raising."""
    capture = cv2.VideoCapture(str(path))
    video = None
    try:
        info = video_info(capture, path)
        if progress:
            progress(0, info.frames)
        detector = detector or Detector()
        tracker = Tracker()
        destination.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=destination.parent) as folder:
            temp = Path(folder) / destination.name
            if annotated:
                video = cv2.VideoWriter(str(Path(folder) / annotated.name), cv2.VideoWriter_fourcc(*"MJPG"),
                                        info.fps, (info.width, info.height))
                if not video.isOpened():
                    raise ValueError("Could not open the annotated video for writing.")
            with temp.open("w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                writer.writerow(TRACK_COLUMNS)
                for number in range(1, info.frames + 1):
                    ok, frame = capture.read()
                    if not ok:
                        raise ValueError(f"Could not read frame {number} of {path.name}")
                    for row in tracker.update(number, detector(frame)):
                        writer.writerow(row)
                        if video:
                            _, track_id, label, _, x1, y1, x2, y2 = row
                            cv2.rectangle(frame, (x1, y1), (x2, y2), (178, 234, 61), 2)
                            cv2.putText(frame, f"{label} #{track_id}", (x1, max(16, y1 - 3)),
                                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (178, 234, 61), 2)
                    if video:
                        video.write(frame)
                    if progress:
                        progress(number, info.frames)
            if video:
                video.release()
                (Path(folder) / annotated.name).replace(annotated)
            temp.replace(destination)
        return info
    finally:
        if video:
            video.release()
        capture.release()
