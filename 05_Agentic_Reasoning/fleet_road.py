"""Simulated straight-road locations and independent receiver decisions for dashcams.

The cameras supply detections only. Positions and sight distances are explicit
demo inputs, never inferred GPS measurements or labels for hazards.
"""

from dataclasses import dataclass, astuple
from math import atan2, cos, degrees, dist, isfinite, radians, sin

from cooperative_fusion import MAX_REPORT_AGE_S
from road_messages import ASSOCIATION_DISTANCE_M, ASSOCIATION_TIME_S
from video_hazards import HAZARDS, MIN_WARN_SCORE
from video_relevance import (DRIVER_ADVISORIES, MAX_WARN_AGE_S, PRIORITY, WARNING_DISPLAY_S,
                             consistent_evidence)

VEHICLES = (1, 2, 3)
PEDESTRIAN = HAZARDS["pedestrian"]
VEHICLE = HAZARDS["vehicle"]
POTHOLE = HAZARDS["pothole"]


def bounded(value, low, high):
    return type(value) in (int, float) and low <= value <= high and isfinite(value)


@dataclass(frozen=True)
class Route:
    start: float
    speed: float
    heading: int
    lane: str
    sight: float = 22
    road: str = "A"
    brake_at: float = -1
    axis: int = 0

    def __post_init__(self):
        if (not bounded(self.start, -100000, 100000) or not bounded(self.speed, 0, 60)
                or type(self.heading) is not int or self.heading not in (-1, 1)
                or not isinstance(self.lane, str) or len(self.lane) not in (1, 2)
                or not self.lane.isascii() or not self.lane.isdecimal() or self.lane.startswith("0")
                or type(self.axis) is not int or not 0 <= self.axis < 180
                or self.road not in ("A", "B")
                or not bounded(self.sight, 1, 150)
                or not (bounded(self.brake_at, 0, 3600) or self.brake_at == -1)):
            raise ValueError("Check the lane (1–99), position, speed (0–60 m/s), sight (1–150 m) and braking time.")

    @property
    def bearing(self):
        return self.axis if self.heading == 1 else self.axis + 180

    def point(self, seconds):
        # Each road is a straight line through the same map origin. Lane
        # numbers affect relevance, without assuming a physical lane width.
        position = self.position(seconds)
        return position * sin(radians(self.axis)), position * cos(radians(self.axis))

    def position(self, seconds):
        # Optional linear deceleration to rest over four seconds.
        if 0 <= self.brake_at < seconds:
            elapsed = min(seconds - self.brake_at, 4)
            seconds = self.brake_at + elapsed - elapsed**2 / 8
        return self.start + self.heading * self.speed * seconds


@dataclass(frozen=True)
class RoadPlan:
    routes: tuple
    radius: float = 150
    crossing: bool = True
    match: bool = True

    def __post_init__(self):
        if len(self.routes) != 3 or not all(isinstance(r, Route) for r in self.routes):
            raise ValueError("Set one route for each of the three vehicles.")
        if not bounded(self.radius, 1, 5000) or type(self.crossing) is not bool or type(self.match) is not bool:
            raise ValueError("Use a radio range from 1 to 5000 metres.")

    def route(self, vehicle):
        return self.routes[vehicle - 1]

    def nearby(self, a, b, seconds):
        return dist(self.route(a).point(seconds), self.route(b).point(seconds)) <= self.radius

    def sender_direction(self, sender, receiver, seconds):
        """Describe the sending camera in the receiver's frame at the report time."""
        source, ego = self.route(sender), self.route(receiver)
        if source.axis == ego.axis and source.road == ego.road:
            forward = ego.heading * (source.position(seconds) - ego.position(seconds))
            along = "ahead" if forward > 0.01 else "behind" if forward < -0.01 else ""
            if source.lane == ego.lane:
                return f"{along or 'level'} · same lane"
            # Lane numbers increase to the right looking along the positive road axis.
            lane_delta = ego.heading * (int(source.lane) - int(ego.lane))
            side = "right" if lane_delta > 0 else "left"
            return f"{along + '-' if along else ''}{side} · other lane"
        x, y = source.point(seconds)
        ex, ey = ego.point(seconds)
        road = "different road" if source.road != ego.road else "cross traffic"
        if dist((x, y), (ex, ey)) < 0.01:
            return f"level · {road}"
        angle = degrees(atan2(x - ex, y - ey)) - ego.bearing
        sectors = ("ahead", "ahead-right", "right", "behind-right", "behind", "behind-left", "left", "ahead-left")
        return f"{sectors[int((angle + 22.5) % 360 // 45)]} · {road}"

    def location(self, sender, seconds, hazard):
        route = self.route(sender)
        lane = "All" if hazard == PEDESTRIAN and self.crossing else route.lane
        return dict(road=route.road, lane=lane, heading=route.heading, bearing_deg=route.bearing,
                    hazard_m=round(route.position(seconds) + route.heading * route.sight, 2))

    def wire(self):
        return dict(routes=[list(astuple(r)) for r in self.routes], radius=self.radius,
                    crossing=self.crossing, match=self.match)

    @classmethod
    def parse(cls, data):
        if (not isinstance(data, dict) or not isinstance(data.get("routes"), list)
                or len(data["routes"]) != 3):
            raise ValueError("Missing road plan")
        routes = tuple(Route(*r) for r in data["routes"] if isinstance(r, list) and len(r) == 8)
        return cls(routes, data.get("radius"), data.get("crossing"), data.get("match"))


DEFAULT_PRESET = "40 s crossing · opposite directions"
PRESETS = {
    "V2 follows V1 · V3 oncoming": RoadPlan((
        Route(20, 6, 1, "1"), Route(2, 6, 1, "1"), Route(96, 6, -1, "2"))),
    "V3 follows V1 and V2": RoadPlan((
        Route(20, 6, 1, "1"), Route(14, 6, 1, "1"), Route(2, 6, 1, "1"))),
    "Convoy · V1, then V3, then V2": RoadPlan((
        Route(26, 6, 1, "1"), Route(2, 6, 1, "1"), Route(18, 6, 1, "1"))),
    DEFAULT_PRESET: RoadPlan((
        # The two oncoming cameras stop one sight distance either side of the crossing at 192 m.
        Route(20, 6, 1, "1", 22, "A", 23), Route(2, 6, 1, "1", 22, "A", 24),
        Route(364, 6, -1, "2", 22, "A", 23)), radius=300),
    "V2 ahead · V3 in the next lane": RoadPlan((
        Route(2, 6, 1, "1"), Route(20, 6, 1, "1"), Route(14, 6, 1, "2"))),
    "Cross traffic · V3 from the west": RoadPlan((
        Route(-36, 6, 1, "1"), Route(-54, 6, 1, "1"), Route(-42, 6, 1, "1", road="B", axis=90)), radius=35),
}

# Decisions on the wire are compact codes. Never display arbitrary peer text.
RULES = {
    "ROAD": ("IGNORE", "Different road"),
    "PAST": ("IGNORE", "The reported location is behind this vehicle"),
    "LANE": ("MONITOR", "Same road. The reported hazard is in another lane"),
    "NEAR_CROSSING": ("MONITOR", "Oncoming camera sees a pedestrian near this vehicle's estimated position"),
    "CROSS_TRAFFIC": ("MONITOR", "Different travel axis. A shared hazard is uncertain"),
    "HEADING": ("MONITOR", "Closing motion concerns the opposite direction"),
    "RELATIVE": ("MONITOR", "Closing motion may concern only the sender"),
    "UNSURE": ("MONITOR", "Camera evidence is inconsistent"),
    "OLD": ("MONITOR", "Evidence is over one second old"),
    "SUPERSEDED": ("MONITOR", "Stronger evidence for this track already arrived"),
    "WEAK": ("MONITOR", "Score below the receiver threshold"),
    "MERGED": ("MERGED", "Matches an existing warning. No second alert"),
    "AMBIGUOUS": ("MONITOR", "Multiple possible matches. Kept separate"),
    "PERSON": ("WARN", "Pedestrian in the path ahead"),
    "POTHOLE": ("WARN", "Road damage ahead in this lane"),
    "RAPID": ("WARN", "Rapid approach ahead in this lane"),
}
WARN_CODES = {PEDESTRIAN: "PERSON", POTHOLE: "POTHOLE", VEHICLE: "RAPID"}


@dataclass(frozen=True)
class FleetDecision:
    code: str
    age_bound_ms: int
    distance: float
    sources: tuple

    @property
    def action(self):
        return RULES[self.code][0]

    @property
    def reason(self):
        return RULES[self.code][1]

    @property
    def driver_advisory(self):
        return DRIVER_ADVISORIES.get(self.code, "")

    @property
    def source_text(self):
        return " + ".join(f"V{source}" for source in self.sources)

    def fields(self):
        return dict(receiver_action=self.action, receiver_reason=self.reason, road_context="SIMULATED",
                    age_bound_ms=self.age_bound_ms, driver_advisory=self.driver_advisory,
                    distance_ahead_m=self.distance, sources=self.source_text)

    def acknowledgment(self):
        return dict(code=self.code, age=self.age_bound_ms, distance=self.distance, sources=list(self.sources))

    @classmethod
    def from_ack(cls, data, sender, receiver):
        if not isinstance(data, dict):
            return None
        code, sources = data.get("code"), data.get("sources")
        age, distance = data.get("age"), data.get("distance")
        if (not isinstance(code, str) or code not in RULES or not isinstance(sources, list)
                or not 1 <= len(sources) <= 2 or sender not in sources or receiver in sources
                or any(type(n) is not int or n not in VEHICLES for n in sources)
                or len(set(sources)) != len(sources) or type(age) is not int
                or not 0 <= age <= 1000 * MAX_REPORT_AGE_S or not bounded(distance, -1e6, 1e6)):
            return None
        return cls(code, age, distance, tuple(sources))


@dataclass
class Observation:
    packet: dict
    expires: float
    warning: str | None = None
    partner: str | None = None


class FleetAgent:
    """Remember each decision, associating only fresh independent road observations."""

    def __init__(self, receiver):
        self.receiver = receiver
        self.reset()

    def reset(self):
        self.decisions = {}
        self.active = {}
        self.recent = {}
        self.support = {}

    def current_warning(self, now, route=None, playhead=0):
        for mid, (expires, _, location) in list(self.active.items()):
            passed = route and route.heading * (location - route.position(playhead)) <= 0
            if now >= expires or passed:
                del self.active[mid]
        for key, observation in list(self.recent.items()):
            if now >= observation.expires:
                del self.recent[key]
        return max(self.active, key=lambda mid: self.active[mid][1], default=None)

    def _match(self, packet, plan):
        # Numeric track IDs are camera-local. Never associate two independent
        # observations by ID, class or timestamp alone.
        if not plan.match:
            return []
        matches = []
        for record in self.recent.values():
            other = record.packet
            if (record.partner not in (None, packet["event_id"])
                    or other["sender"] == packet["sender"] or other["road"] != packet["road"]
                    or other["lane"] != packet["lane"] or other["hazard_type"] != packet["hazard_type"]
                    or (packet["hazard_type"] == VEHICLE and other["heading"] != packet["heading"])):
                continue
            if (abs(other["video_time_s"] - packet["video_time_s"]) <= ASSOCIATION_TIME_S
                    and abs(other["hazard_m"] - packet["hazard_m"]) <= ASSOCIATION_DISTANCE_M):
                matches.append(record)
        return matches

    def evaluate(self, packet, now, plan, playhead):
        mid = packet["message_id"]
        if mid in self.decisions:
            return self.decisions[mid]
        sender, kind = packet["sender"], packet["hazard_type"]
        age = now - packet["echo"]
        if (sender == self.receiver or packet["receiver"] != self.receiver or sender not in VEHICLES
                or not 0 <= age <= MAX_REPORT_AGE_S):
            raise ValueError("Invalid report destination or age")
        route = plan.route(self.receiver)
        self.current_warning(now, route, playhead)
        axis = packet["bearing_deg"] % 180
        projected = packet["hazard_m"] * cos(radians(axis - route.axis))
        distance = route.heading * (projected - route.position(playhead))
        sources = (sender,)
        key = packet["event_id"]
        previous = self.recent.get(key)
        if previous and packet["frame"] <= previous.packet["frame"]:
            code = "SUPERSEDED"
        elif packet["road"] != route.road:
            code = "ROAD"
        elif axis != route.axis:
            code = "CROSS_TRAFFIC"
        elif (kind == PEDESTRIAN and packet["lane"] == "All" and packet["heading"] != route.heading
              and -plan.route(sender).sight <= distance <= 0):
            code = "NEAR_CROSSING"
        elif distance <= 0:
            code = "PAST"
        elif packet["lane"] not in ("All", route.lane):
            code = "LANE"
        elif kind == VEHICLE and packet["heading"] != route.heading:
            code = "HEADING"
        elif age > MAX_WARN_AGE_S or abs(playhead - packet["video_time_s"]) > MAX_WARN_AGE_S:
            code = "OLD"
        elif not consistent_evidence(packet):
            code = "UNSURE"
        else:
            matches = self._match(packet, plan)
            record = Observation(packet, packet["echo"] + MAX_REPORT_AGE_S)
            if len(matches) == 1:
                record.partner = matches[0].packet["event_id"]
                matches[0].partner = key
                sources = tuple(sorted((sender, matches[0].packet["sender"])))
                record.warning = matches[0].warning
            if previous and previous.warning:
                record.warning = previous.warning
            if record.warning:
                code = "MERGED"
                if len(sources) > 1:
                    self.support[record.warning] = sources
            elif len(matches) > 1:
                code = "AMBIGUOUS"
            elif packet["confidence"] < MIN_WARN_SCORE:
                code = "WEAK"
            elif kind == VEHICLE and packet["evidence"] != "RAPID":
                code = "RELATIVE"
            else:
                code = WARN_CODES[kind]
                record.warning = mid
                if matches:
                    matches[0].warning = mid
                self.support[mid] = sources
                self.active[mid] = (now + WARNING_DISPLAY_S, PRIORITY[kind], packet["hazard_m"])
            self.recent[key] = record
        decision = FleetDecision(code, round(age * 1000), round(distance, 1), sources)
        self.decisions[mid] = decision
        return decision
