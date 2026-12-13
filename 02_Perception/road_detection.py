"""Detect road users and potholes on decoded frames, independent of the recording name."""

import csv
from dataclasses import dataclass
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from motion_analysis import TRACK_COLUMNS
from road_classes import INDIAN_VEHICLES, ROAD_USERS, category

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
MODELS = ROOT / "Models"
ROAD_DAMAGE = {0: "pothole"}  # Other outputs are cracks and manholes.
INPUT_SIZE = 640
DETECTION_THRESHOLD = 0.25
MODEL_SPECS = {
    "road_users.onnx": (ROAD_USERS, DETECTION_THRESHOLD),
    "pothole_demo.onnx": (ROAD_DAMAGE, DETECTION_THRESHOLD),
    "pothole_roads.onnx": ({0: "pothole"}, 0.60),
    "indian_vehicles.onnx": (INDIAN_VEHICLES, DETECTION_THRESHOLD),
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
    def __init__(self, excluded_labels=()):
        # Limit CPU contention with the Tk window during first-time indexing.
        cv2.setNumThreads(4)
        self.excluded_labels = {s.lower() for s in excluded_labels}
        self.networks = {}
        for filename, (names, threshold) in MODEL_SPECS.items():
            included = {i: label for i, label in names.items() if label.lower() not in self.excluded_labels}
            if included:
                self.networks[filename] = cv2.dnn.readNetFromONNX(str(MODELS / filename)), included, threshold

    def detect(self, filename, inputs, width, height):
        if filename not in self.networks:
            return []
        blob, *transform = inputs
        net, names, threshold = self.networks[filename]
        net.setInput(blob)
        return list(decode(net.forward()[0].T, names, transform, width, height, threshold))

    def __call__(self, frame):
        height, width = frame.shape[:2]
        inputs = prepare_image(frame)
        users = self.detect("road_users.onnx", inputs, width, height)
        traffic = self.detect("indian_vehicles.onnx", inputs, width, height)
        for item in refine_vehicles(users, traffic):
            if item[0].lower() not in self.excluded_labels:
                yield item
        if "pothole" in self.excluded_labels:
            return
        potholes = self.detect("pothole_demo.onnx", inputs, width, height)
        potholes.extend(self.detect("pothole_roads.onnx", inputs, width, height))
        # A second view removes the sky and bonnet, retaining detail along both road edges.
        top = int(0.46 * height)
        bottom = max(top + 1, int(0.95 * height))
        road = prepare_image(frame[top:bottom])
        for label, score, (l, u, r, b) in self.detect("pothole_demo.onnx", road, width, bottom - top):
            if score >= 0.40:
                potholes.append((label, score, (l, u + top, r, b + top)))
        if not potholes:
            return
        surface = pavement_mask(frame)
        kept = []
        for detection in sorted(potholes, key=lambda item: item[1], reverse=True):
            box = detection[2]
            l, u, r, b = box
            # Check a small neighbourhood, allowing for gravel inside the hole itself.
            patch = surface[max(0, u * 180 // height - 2):min(180, b * 180 // height + 3),
                            max(0, l * 320 // width - 2):min(320, r * 320 // width + 3)]
            if patch.mean() >= 0.40 and all(overlap(box, other) <= 0.45 for other in kept):
                kept.append(box)
                yield detection


def pavement_mask(frame):
    # Compare chroma rather than brightness so shadows and dark pits can match
    # the pavement. Sample the central approach above the typical bonnet.
    small = cv2.resize(frame, (320, 180), interpolation=cv2.INTER_AREA)
    chroma = cv2.cvtColor(small, cv2.COLOR_BGR2LAB)[:, :, 1:].astype(np.float32)
    reference = np.median(chroma[116:148, 130:185], axis=(0, 1))
    return np.sum((chroma - reference) ** 2, axis=2) < 11 ** 2


def refine_vehicles(users, traffic):
    # Match the two networks one-to-one before tracking. People retain their COCO boxes.
    matches = sorted(((overlap(a[2], b[2]), b[1], i, j)
                      for i, a in enumerate(users) if category(a[0]) == "vehicle"
                      for j, b in enumerate(traffic)), reverse=True)
    assigned, used = {}, set()
    for iou, _, i, j in matches:
        if iou < 0.45:
            break
        if i not in assigned and j not in used:
            assigned[i] = traffic[j]
            used.add(j)
    for i, (label, score, box) in enumerate(users):
        match = assigned.get(i)
        if match and match[0] != label:
            if match[1] >= 0.55 and (match[0] == "auto-rickshaw" or label in ("car", "truck")):
                label, score = match[:2]
            elif label == "truck":
                label = "vehicle"
        yield label, score, box
    for j, item in enumerate(traffic):
        if (j not in used and item[0] == "auto-rickshaw" and item[1] >= 0.55
                and all(overlap(item[2], a[2]) < 0.45 for a in users if category(a[0]) == "vehicle")):
            yield item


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
