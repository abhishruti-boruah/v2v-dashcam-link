"""Interpret motion and project pedestrian position in shared road coordinates."""

from dataclasses import dataclass


SLOW_SPEED_RATIO = 0.5
STOPPED_SPEED_MPS = 0.1
ABRUPT_DECELERATION_MPS2 = 2.5
PEDESTRIAN_LOOKAHEAD_S = 2.5


@dataclass(frozen=True)
class PredictedHazard:
    hazard_type: str
    lateral_m: float


def predict_hazard(observation, observer_speed_mps):
    kind = observation["entity_type"]
    y = observation["y"]
    if kind == "pothole":
        return PredictedHazard("POTHOLE_AHEAD", y)
    if kind == "pedestrian":
        velocity = observation["lateral_speed_mps"]
        predicted_y = y + velocity * PEDESTRIAN_LOOKAHEAD_S
        if abs(velocity) > 0.1 and min(y, predicted_y) <= 8 and max(y, predicted_y) >= 0:
            return PredictedHazard("PEDESTRIAN_PATH_CONFLICT", min(8, max(0, predicted_y)))
        return None
    if kind == "moving_vehicle":
        if observation["brake_active"] and observation["acceleration_mps2"] <= -ABRUPT_DECELERATION_MPS2:
            return PredictedHazard("SUDDEN_BRAKING_AHEAD", y)
        if observation["speed"] <= STOPPED_SPEED_MPS:
            return PredictedHazard("STOPPED_VEHICLE_AHEAD", y)
        if observation["speed"] < observer_speed_mps * SLOW_SPEED_RATIO:
            return PredictedHazard("SLOW_VEHICLE_AHEAD", y)
    return None
