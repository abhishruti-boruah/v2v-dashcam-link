"""Shared road categories for detection, tracking and motion history."""

ROAD_USERS = {0: "person", 1: "bicycle", 2: "car", 3: "motorcycle", 5: "bus", 7: "truck"}
INDIAN_VEHICLES = {
    0: "car", 1: "car", 2: "SUV", 3: "car", 4: "bus", 5: "truck",
    6: "auto-rickshaw", 7: "motorcycle", 8: "light commercial vehicle",
    9: "bus", 10: "van", 11: "bicycle", 12: "van", 13: "vehicle",
}
VEHICLE_LABELS = {s.lower() for s in INDIAN_VEHICLES.values()}


def category(label):
    label = label.lower()
    if label in ("person", "pedestrian"):
        return "pedestrian"
    if label in ("pothole", "potholes", "d40"):
        return "pothole"
    if label in VEHICLE_LABELS:
        return "vehicle"
    return None
