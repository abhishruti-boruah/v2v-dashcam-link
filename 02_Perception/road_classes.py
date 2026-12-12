"""Shared road categories for detection, tracking and motion history."""

ROAD_USERS = {0: "person", 1: "bicycle", 2: "car", 3: "motorcycle", 5: "bus", 7: "truck"}


def category(label):
    label = label.lower()
    if label in ("person", "pedestrian"):
        return "pedestrian"
    if label in ("pothole", "potholes", "d40"):
        return "pothole"
    if label in ROAD_USERS.values() or label == "vehicle":
        return "vehicle"
    return None
