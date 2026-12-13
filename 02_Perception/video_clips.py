"""Prepare local camera recordings and replay all recognized classes in frame order."""

from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re

import cv2

from motion_analysis import BOX_COLUMNS, motion_rows
from road_classes import category
from road_detection import MODELS, MODEL_SPECS, ROOT, scan_video, video_info
from semantic_hazard_detection import rapid_central_approach
from video_hazards import CameraEvidence, MIN_WARN_SCORE, needs_stronger_evidence, visible


@dataclass(frozen=True)
class Clip:
    key: str
    title: str
    path: Path
    tracks: Path
    video_hash: str
    track_hash: str


def sample(key, title, stem, video_hash, track_hash):
    return Clip(key, title, ROOT / "Videos" / f"{stem}.mp4",
                ROOT / "03_Detection_Reports" / "VideoIndex" / f"{stem}.csv", video_hash, track_hash)


# These keys select recordings only. Both networks were run on every frame.
CLIPS = {
    "vehicle": sample(
        "vehicle", "Highway", "Class1_Vehicles",
        "80fc014dbf83dd4dfb826a95c197c8bbb6038087626466c4d04652aaa1954e75",
        "a36cba0051d23b8c96d5b059d1f307fe035668a48073bb2096ae75747b43a655",
    ),
    "pedestrian": sample(
        "pedestrian", "Crossing", "Class2_Pedestrians",
        "12780cf933df7c628b564e70e332c95df1bd5383a18bc5a3cb0e71ecbc5138e5",
        "4be5279fdbed7d50fdb3d154c44f6c2620d599d8cda8a1984e5a0b871f5eb11b",
    ),
    "pothole": sample(
        "pothole", "Damaged road", "Class3_Potholes",
        "48c657fb1e1b65b46f7d5401129f7909d6f767da7da77badaa45bfdc53702ff8",
        "f3dce57fc539757feb965c880fae9d7142396d1e9ab548ed1caa478c09eca95f",
    ),
}


VIDEO_TYPES = {".mp4", ".avi", ".mkv", ".mov", ".m4v", ".webm"}


def project_videos(folder):
    """Discover recordings without decoding them, including sets beside a packaged app."""
    bundled = {clip.path.name.casefold() for clip in CLIPS.values()}
    return sorted((p for p in folder.rglob("*")
                   if p.suffix.lower() in VIDEO_TYPES and p.is_file()
                   and not (p.parent == folder and p.name.casefold() in bundled)),
                  key=lambda p: p.relative_to(folder).as_posix().casefold())


def recording_sets(folder, paths, count):
    """A subfolder must contain exactly one Vn file for each camera in the mode."""
    groups = defaultdict(lambda: defaultdict(list))
    for path in paths:
        match = re.match(r"V([1-9][0-9]*)(?:[ _.-]|$)", path.stem, re.IGNORECASE)
        if path.parent != folder and match:
            groups[path.parent][int(match[1])].append(path)
    required = set(range(1, count + 1))
    return {
        parent.relative_to(folder).as_posix(): {v: files[0] for v, files in cameras.items()}
        for parent, cameras in groups.items()
        if set(cameras) == required and all(len(files) == 1 for files in cameras.values())
    }


def valid_clip_id(key):
    return isinstance(key, str) and (key in CLIPS or re.fullmatch(r"user-[a-f0-9]{64}", key) is not None)


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def check_file(path, expected):
    if digest(path) != expected:
        raise ValueError(f"{path.name} has changed. Choose the recording again to analyze it.")


def check_duration(info):
    if not 0.1 <= info.frames / info.fps <= 3600:
        raise ValueError("Choose a recording between 0.1 seconds and one hour for synchronized playback.")


def prepare_clip(path, cache, progress=None):
    """Index a new video locally. A renamed copy shares its identity and detections."""
    path = Path(path).resolve()
    if path.stat().st_size < 1024 and path.read_bytes().startswith(b"version https://git-lfs.github.com/spec/"):
        raise ValueError(f"{path.name} is a Git LFS pointer. Run git lfs pull in the project folder.")
    video_hash = digest(path)
    for sample_clip in CLIPS.values():
        if sample_clip.video_hash == video_hash:
            return sample_clip
    model_key = "".join(digest(MODELS / name) for name in MODEL_SPECS)
    version = hashlib.sha256(("road-surface-traffic-v2:" + model_key).encode()).hexdigest()[:16]
    tracks = cache / f"{version}-{video_hash}.csv"
    checksum = tracks.with_suffix(".sha256")
    if not (tracks.is_file() and checksum.is_file() and digest(tracks) == checksum.read_text().strip()):
        capture = cv2.VideoCapture(str(path))
        try:
            check_duration(video_info(capture, path))
        finally:
            capture.release()
        scan_video(path, tracks, progress=progress)
        check_file(path, video_hash)
        checksum.write_text(digest(tracks), encoding="ascii")
    return Clip("user-" + video_hash, path.name, path, tracks, video_hash, checksum.read_text().strip())


def bounds(row):
    return [round(float(row[key])) for key in BOX_COLUMNS]


class CameraPlayback:
    """Advance to the playback clock, checking every intervening frame for new events."""

    def __init__(self, kind):
        self.clip = kind if isinstance(kind, Clip) else CLIPS[kind]
        self.kind = self.clip.key
        check_file(self.clip.path, self.clip.video_hash)
        check_file(self.clip.tracks, self.clip.track_hash)
        self.capture = cv2.VideoCapture(str(self.clip.path))
        try:
            info = video_info(self.capture, self.clip.path)
            check_duration(info)
            self.width, self.height = info.width, info.height
            self.fps, self.count = info.fps, info.frames
            self.duration = self.count / self.fps
            self.tracks = defaultdict(list)
            with self.clip.tracks.open(encoding="utf-8-sig", newline="") as source:
                for row in motion_rows(csv.DictReader(source)):
                    if visible(row, self.width, self.height):
                        self.tracks[int(row["frame_number"])].append(row)
            self.reset()
        except Exception:
            self.close()
            raise

    def reset(self):
        self.capture.set(cv2.CAP_PROP_POS_FRAMES, 0)
        self.frame = 0
        self.image = None
        self.evidence = CameraEvidence(self.width, self.height)
        # Reuse cached detections. A weak first report must not consume the
        # chance to confirm the same track with two stronger observations.
        self.awaiting_confirmation = set()
        self.confirmation = CameraEvidence(self.width, self.height)

    @property
    def counts(self):
        return Counter(category(row["vehicle_type"]) for row in self.tracks[self.frame])

    def report(self, row):
        group = category(row["vehicle_type"])
        key = group, int(row["track_id"])
        update = key in self.awaiting_confirmation
        evidence = self.evidence
        if update:
            if float(row["confidence"]) < MIN_WARN_SCORE:
                return None
            if group == "vehicle" and not rapid_central_approach(row, self.width, self.height):
                return None
            evidence = self.confirmation
        event = evidence.observe(row)
        if not event:
            return None
        report = {
            "frame": self.frame, "video_time_s": round((self.frame - 1) / self.fps, 3),
            "track_id": event["track_id"], "hazard_type": event["hazard_type"],
            "evidence": evidence.reason_code(row), "is_update": update,
            "object_type": row["vehicle_type"], "confidence": float(row["confidence"]),
            "bbox_px": bounds(row), "frame_size_px": [self.width, self.height],
        }
        if update:
            self.awaiting_confirmation.remove(key)
        elif needs_stronger_evidence(report):
            self.awaiting_confirmation.add(key)
        return report

    def join_at(self, seconds):
        """Start a newly joined camera here, without publishing past detections."""
        target = min(int(seconds * self.fps), self.count - 1)
        if not self.capture.set(cv2.CAP_PROP_POS_FRAMES, target):
            raise ValueError("Could not seek to the current session time.")
        self.frame = target
        self.image = None

    def advance(self, seconds):
        target = min(int(seconds * self.fps) + 1, self.count)
        events = []
        while self.frame < target:
            ok, self.image = self.capture.read()
            if not ok:
                raise ValueError(f"Could not decode frame {self.frame + 1} of {self.clip.path.name}")
            self.frame += 1
            for row in self.tracks[self.frame]:
                report = self.report(row)
                if report:
                    events.append(report)
        return events

    def annotated_image(self, width):
        # Fit portrait and wide recordings into the same panel without stretching.
        height = width * 9 // 16
        scale = min(width / self.width, height / self.height)
        w, h = max(1, round(self.width * scale)), max(1, round(self.height * scale))
        image = cv2.resize(self.image, (w, h), interpolation=cv2.INTER_AREA)
        # Keep warning labels visible when two detector boxes overlap.
        for row in sorted(self.tracks[self.frame], key=self.evidence.warned):
            x1, y1, x2, y2 = (round(value * scale) for value in bounds(row))
            active = self.evidence.warned(row)
            color = (39, 179, 255) if active else (178, 234, 61)
            cv2.rectangle(image, (x1, y1), (x2, y2), color, 2 if active else 1)
            if active or x2 - x1 > 45:
                text = f"{row['vehicle_type']} #{row['track_id']}"
                y = max(15, y1)
                length = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.4, 1)[0][0] + 8
                x = max(0, min(x1, w - length))
                cv2.rectangle(image, (x, y - 15), (x + length, y), color, -1)
                cv2.putText(image, text, (x + 4, y - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (30, 24, 18), 1, cv2.LINE_AA)
        left, top = (width - w) // 2, (height - h) // 2
        image = cv2.copyMakeBorder(image, top, height - h - top, left, width - w - left, cv2.BORDER_CONSTANT)
        return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)

    def close(self):
        self.capture.release()
