"""Initial conditions and ground-truth hazards for the shared road."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Scenario:
    label: str
    entity_type: str
    target_id: str
    x: float
    y: float
    vx: float = 0.0
    vy: float = 0.0
    brake_at_s: float | None = None
    deceleration_mps2: float = 0.0
    expected_hazard: str | None = None
    event_time_s: float | None = 0.0


SCENARIOS = {
    "slow": Scenario("Slow lead vehicle", "moving_vehicle", "SLOW_VEHICLE_01", 70, 6, vx=2,
                     expected_hazard="SLOW_VEHICLE_AHEAD"),
    "braking": Scenario("Sudden braking", "moving_vehicle", "BRAKING_VEHICLE_01", 42, 6, vx=7,
                        brake_at_s=2, deceleration_mps2=3, expected_hazard="SUDDEN_BRAKING_AHEAD", event_time_s=2),
    "stopped": Scenario("Stopped vehicle", "moving_vehicle", "STOPPED_VEHICLE_01", 70, 6,
                        expected_hazard="STOPPED_VEHICLE_AHEAD"),
    "crossing": Scenario("Pedestrian crossing", "pedestrian", "PEDESTRIAN_01", 63, 0.8, vy=1.1,
                         expected_hazard="PEDESTRIAN_PATH_CONFLICT"),
    "roadside": Scenario("Roadside pedestrian", "pedestrian", "PEDESTRIAN_01", 63, -1,
                         event_time_s=None),
    "pothole": Scenario("Pothole in lane", "pothole", "POTHOLE_01", 70, 6,
                        expected_hazard="POTHOLE_AHEAD"),
}
