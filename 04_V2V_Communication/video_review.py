"""Read-only review of one camera session. Never seek or advance a live camera."""

import csv
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2

from road_classes import category
from semantic_hazard_detection import FORWARD_LEFT, FORWARD_RIGHT, FORWARD_TOP, forward_limits
from video_clips import bounds
from video_hazards import ALERT_REASONS, DESCRIPTIONS, HAZARDS
from video_relevance import pair_sender_direction


FIELDS = ("round", "sender", "receiver", "clip", "frame", "video_time_s", "object_type",
          "track_id", "confidence", "status", "reason", "attempts", "ack_ms", "hazard_type", "message_id",
          "x_min", "y_min", "x_max", "y_max", "receiver_action", "receiver_reason",
          "road_context", "age_bound_ms", "driver_advisory", "event_id", "is_update",
          "road", "lane", "heading", "bearing_deg", "hazard_m", "distance_ahead_m", "sources", "sender_direction")


def alert_rows(links):
    """Use sender information when both sides are local. One entry per message ID."""
    result = {}
    local_decisions = {mid: decision for link in links for mid, decision in link.agent.decisions.items()}
    for link in links:
        for outgoing, packets in ((True, link.sent), (False, link.received)):
            for mid, packet in packets.items():
                if not outgoing and mid in result:
                    continue
                evidence = packet.get("evidence")
                reason = ALERT_REASONS.get((packet["hazard_type"], evidence)) if isinstance(evidence, str) else None
                row = dict(packet, status="Received", attempts="", ack_ms="",
                           reason=reason or DESCRIPTIONS[packet["hazard_type"]],
                           receiver_action="", receiver_reason="", road_context="", age_bound_ms="", driver_advisory="")
                decision = local_decisions.get(mid) or link.peer_decisions.get(mid)
                if decision:
                    row.update(decision.fields())
                    if row["road_context"] == "SIMULATED":
                        row["sender_direction"] = link.plan.sender_direction(packet["sender"], packet["receiver"],
                                                                            packet["video_time_s"])
                    else:
                        row["sender_direction"] = pair_sender_direction(row["road_context"], packet["sender"])
                if outgoing:
                    delivery = link.delivery[mid]
                    row["attempts"] = delivery.attempts
                    if mid in link.delivered:
                        row.update(status="Delivered", ack_ms=delivery.ack_ms)
                    elif mid in link.pending:
                        row["status"] = "Pending"
                    else:
                        row["status"] = "Unconfirmed"
                result[mid] = row
    return sorted(result.values(), key=lambda row: (row["video_time_s"], row["sender"]), reverse=True)


def observation_rows(links):
    """Explain the decisions already made by the player without changing evidence."""
    rows = []
    for link in links:
        camera = link.camera
        for track in camera.tracks.get(camera.frame, ()):
            warned = camera.evidence.warned(track)
            rows.append({
                "round": link.round, "sender": link.vehicle, "receiver": "", "clip": camera.kind,
                "frame": camera.frame, "video_time_s": round((camera.frame - 1) / camera.fps, 3),
                "object_type": track["vehicle_type"], "track_id": int(track["track_id"]),
                "confidence": float(track["confidence"]), "bbox_px": bounds(track),
                "status": "Alerted" if warned else "Monitoring", "reason": camera.evidence.explain(track),
            })
    return sorted(rows, key=lambda r: (r["sender"], r["status"], -r["confidence"]))


def export_rows(destination, rows):
    """Write exactly the selected view, including local acknowledgment times in ms."""
    path = Path(destination)
    with TemporaryDirectory(dir=path.parent) as folder:
        temp = Path(folder) / path.name
        with temp.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, FIELDS, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                x1, y1, x2, y2 = row["bbox_px"]
                data = dict(row, x_min=x1, y_min=y1, x_max=x2, y_max=y2)
                # Keep peer-supplied identifiers as literal text in spreadsheet readers.
                for field in ("object_type", "message_id", "event_id"):
                    value = data.get(field, "")
                    if value.lstrip().startswith(("=", "+", "-", "@")):
                        data[field] = "'" + value
                writer.writerow(data)
        temp.replace(path)


def preview_frame(clip, row, max_width, max_height):
    """Use a separate decoder to highlight the selected object at the recorded time."""
    capture = cv2.VideoCapture(str(clip.path))
    try:
        capture.set(cv2.CAP_PROP_POS_FRAMES, row["frame"] - 1)
        ok, frame = capture.read()
        if not ok:
            raise ValueError("This frame could not be loaded.")
    finally:
        capture.release()
    h, w = frame.shape[:2]
    scale = min(max_width / w, max_height / h)
    image = cv2.resize(frame, (max(1, round(w * scale)), max(1, round(h * scale))),
                       interpolation=cv2.INTER_AREA)
    # Mark the selected object's forward region only on the still preview.
    height, width = image.shape[:2]
    left, right = round(width * FORWARD_LEFT), round(width * FORWARD_RIGHT)
    top = round(height * FORWARD_TOP)
    kind = HAZARDS.get(category(row["object_type"]))
    for color, thickness in (((40, 36, 28), 2), ((255, 248, 236), 1)):
        for x in range(left, right, 9):
            cv2.line(image, (x, top), (min(x + 4, right), top), color, thickness)
        for y in range(top, height, 9):
            y2 = min(height - 1, y + 4)
            for x, x2 in zip(forward_limits(y / height, kind), forward_limits(y2 / height, kind)):
                cv2.line(image, (round(x * width), y), (round(x2 * width), y2), color, thickness)
    x1, y1, x2, y2 = [round(x * scale) for x in row["bbox_px"]]
    color = (178, 234, 61) if row["status"] == "Monitoring" else (39, 179, 255)
    cv2.rectangle(image, (x1, y1), (x2, y2), color, 2)
    return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
