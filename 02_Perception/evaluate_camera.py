"""Measure tracking-box matches on the manually labeled clip sample."""

from collections import defaultdict
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from semantic_hazard_detection import in_forward_region
from road_classes import category


def box_area(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def iou(box, other):
    overlap = box_area((max(box[0], other[0]), max(box[1], other[1]), min(box[2], other[2]), min(box[3], other[3])))
    return overlap / (box_area(box) + box_area(other) - overlap) if overlap else 0


def latest_tracks(runs_root, clip):
    prefix = f"{clip}_tracking"
    candidates = []
    index = runs_root / "VideoIndex" / f"{clip}.csv"
    if index.is_file():
        candidates.append((index.stat().st_mtime_ns, 0, index))
    for directory in runs_root.glob(f"{prefix}*"):
        suffix = directory.name.removeprefix(prefix).removeprefix("-")
        track_file = directory / f"{clip}_tracks.csv"
        if (not suffix or suffix.isdecimal()) and track_file.is_file():
            candidates.append((track_file.stat().st_mtime_ns, int(suffix or 1), track_file))
    if not candidates:
        raise SystemExit(f"Run video processing for {clip} before camera evaluation")
    return max(candidates)[2]


def collect_boxes(path, frames, labels, labeled_category):
    width, height = labels["annotation_size"]
    source_width, source_height = labels["tracking_frame_size"]
    scales = (width / source_width, height / source_height) * 2
    predictions = defaultdict(list)
    with path.open(newline="", encoding="utf-8-sig") as source:
        for row in csv.DictReader(source):
            frame = int(row["frame_number"])
            if frame not in frames or category(row["vehicle_type"]) != labeled_category:
                continue
            names = ("x_min", "y_min", "x_max", "y_max")
            x1, y1, x2, y2 = box = tuple(float(row[name]) * scale for name, scale in zip(names, scales))
            if min(x2 - x1, y2 - y1) < labels["min_box_edge"]:
                continue
            if in_forward_region((x1 + x2) / 2, y2, width, height):
                predictions[frame].append((row["track_id"], box))
    return predictions


def score_clip(clip, fixture, predictions, split):
    frames = fixture[f"{split}_frames"]
    matches, errors = 0, []
    observed_ids = defaultdict(list)
    for frame in sorted(frames):
        truth = fixture["labels"][str(frame)]
        found = predictions[frame]
        scores = sorted(((iou(label[1:], box), i, j) for i, label in enumerate(truth)
                         for j, (_, box) in enumerate(found)), reverse=True)
        used_truth, used_found = set(), set()
        for score, i, j in scores:
            if score < 0.5:
                break
            if i in used_truth or j in used_found:
                continue
            used_truth.add(i)
            used_found.add(j)
            observed_ids[truth[i][0]].append(found[j][0])
            matches += 1
        for i, (label, *box) in enumerate(truth):
            if i not in used_truth:
                errors.append((clip, split, frame, "missed_box", label, *box))
        for j, (track, box) in enumerate(found):
            if j not in used_found:
                errors.append((clip, split, frame, "unmatched_track_box", track, *(round(coord, 1) for coord in box)))
    total_truth = sum(len(fixture["labels"][str(frame)]) for frame in frames)
    total_predictions = sum(len(predictions[frame]) for frame in frames)
    id_pairs = [(first, second) for ids in observed_ids.values() for first, second in zip(ids, ids[1:])]
    return {
        "category": fixture["category"], "clip": clip, "split": split, "frames": len(frames),
        "true_positive": matches, "false_positive": total_predictions - matches, "false_negative": total_truth - matches,
        "precision": round(matches / total_predictions, 3) if total_predictions else None,
        "recall": round(matches / total_truth, 3) if total_truth else None,
        "matched_id_pairs": len(id_pairs), "sampled_id_changes": sum(first != second for first, second in id_pairs),
    }, errors


def evaluate_camera(label_path, runs_root, output_dir):
    labels = json.loads(label_path.read_text(encoding="utf-8"))
    summary, errors = [], []
    for clip, fixture in labels["clips"].items():
        frames = set(fixture["calibration_frames"] + fixture["held_out_frames"])
        predictions = collect_boxes(latest_tracks(runs_root, clip), frames, labels, fixture["category"])
        for split in ("calibration", "held_out"):
            metrics, unmatched = score_clip(clip, fixture, predictions, split)
            summary.append(metrics)
            errors.extend(unmatched)

    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output_dir) as directory:
        summary_file = Path(directory) / "camera_evaluation_summary.csv"
        error_file = Path(directory) / "camera_evaluation_errors.csv"
        with summary_file.open("w", newline="", encoding="utf-8") as destination:
            writer = csv.DictWriter(destination, summary[0].keys())
            writer.writeheader()
            writer.writerows(summary)
        with error_file.open("w", newline="", encoding="utf-8") as destination:
            writer = csv.writer(destination)
            writer.writerow(("clip", "split", "frame", "error", "label_or_track", "x1", "y1", "x2", "y2"))
            writer.writerows(errors)
        summary_file.replace(output_dir / summary_file.name)
        error_file.replace(output_dir / error_file.name)
    print(f"Camera evaluation reports saved to {output_dir}")
