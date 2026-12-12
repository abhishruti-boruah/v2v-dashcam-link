"""Record one approved driver warning per event in a scenario run."""

from dataclasses import asdict


HAZARD_LABELS = {
    "SLOW_VEHICLE_AHEAD": "Slow vehicle ahead", "SUDDEN_BRAKING_AHEAD": "Sudden braking ahead",
    "STOPPED_VEHICLE_AHEAD": "Stopped vehicle ahead", "PEDESTRIAN_PATH_CONFLICT": "Pedestrian crossing ahead",
    "POTHOLE_AHEAD": "Pothole ahead",
}


class DriverNotifications:
    def __init__(self):
        self.events = {}
        self.suppressed = 0

    def issue(self, decision, now):
        if decision.level != "WARNING":
            return None
        if decision.event_id in self.events:
            self.suppressed += 1
            return None
        notification = {"time_s": now, "action": "WARN_DRIVER", **asdict(decision)}
        self.events[decision.event_id] = notification
        return notification


def driver_text(decision):
    if decision.level == "CLEAR":
        return "Clear"
    label = HAZARD_LABELS.get(decision.hazard_type, "Road hazard ahead")
    return f"{decision.level.title()}  /  {label} ({decision.distance_m:g} m)"
