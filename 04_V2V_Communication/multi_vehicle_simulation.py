"""Run three independent vehicle agents on one simulated road."""

import csv
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from cooperative_fusion import EGO_VEHICLE, MAX_REPORT_AGE_S, fuse_reports


EVENT_ID = "SLOW_VEHICLE_01"
HAZARD_TYPE = "SLOW_VEHICLE_AHEAD"
SIGHT_RANGE_M = 30.0
COMMUNICATION_RANGE_M = 80.0
SLOW_VEHICLE_START_M = 70.0
SLOW_VEHICLE_SPEED_MPS = 2.0
LAST_TICK_S = 6
START_POSITIONS_M = {EGO_VEHICLE: 0.0, "VEHICLE_02": 45.0, "VEHICLE_03": 20.0}
REMOTE_EVIDENCE_STATUSES = ("CORROBORATED_HAZARD", "REMOTE_REPORT_NOT_CORROBORATED_LOCALLY")
ACTIVE_FUSION_STATUSES = (*REMOTE_EVIDENCE_STATUSES, "LOCAL_ONLY_HAZARD")
REPORT_COLUMNS = (
    "simulation_time_s", "vehicle_id", "position_m", "speed_mps", "direction",
    "slow_vehicle_position_m", "local_hazard", "fresh_report_senders", "ego_fusion_status",
)


@dataclass
class VehicleAgent:
    vehicle_id: str
    position_m: float
    speed_mps: float = 10.0
    direction: int = 1
    inbox: dict = field(default_factory=dict)

    def observe(self, now, slow_vehicle_position):
        distance_ahead = (slow_vehicle_position - self.position_m) * self.direction
        if 0 < distance_ahead <= SIGHT_RANGE_M and self.speed_mps > SLOW_VEHICLE_SPEED_MPS:
            return {
                "message_id": f"{self.vehicle_id}-{now}",
                "sender": self.vehicle_id,
                "event_id": EVENT_ID,
                "hazard_type": HAZARD_TYPE,
                "hazard_position_m": slow_vehicle_position,
                "sent_at_s": now,
            }
        return None

    def advance(self, seconds):
        self.position_m += self.direction * self.speed_mps * seconds


def reachable_peers(sender, vehicles):
    for receiver in vehicles:
        if receiver is not sender and abs(sender.position_m - receiver.position_m) <= COMMUNICATION_RANGE_M:
            yield receiver


def exchange_reports(vehicles, observations):
    for sender in vehicles:
        report = observations.get(sender.vehicle_id)
        if report is None:
            continue

        for receiver in reachable_peers(sender, vehicles):
            receiver.inbox[sender.vehicle_id, report["event_id"]] = report


def run_simulation(exchange=exchange_reports, report_name="multi_vehicle_simulation_report.csv", real_time=False):
    fleet = {vehicle_id: VehicleAgent(vehicle_id, position) for vehicle_id, position in START_POSITIONS_M.items()}
    ego = fleet[EGO_VEHICLE]
    vehicles = list(fleet.values())
    first_sight_times = {}
    first_remote_time = None
    previous_status = None
    timeline = []

    started_at = monotonic()
    for now in range(LAST_TICK_S + 1):
        if real_time:
            sleep(max(0.0, started_at + now - monotonic()))

        slow_vehicle_position = SLOW_VEHICLE_START_M + SLOW_VEHICLE_SPEED_MPS * now
        observations = {}
        for vehicle in vehicles:
            report = vehicle.observe(now, slow_vehicle_position)
            if report is None:
                continue
            observations[vehicle.vehicle_id] = report
            if vehicle.vehicle_id not in first_sight_times:
                first_sight_times[vehicle.vehicle_id] = now
                print(f"t={now}s {vehicle.vehicle_id} first observes the slow vehicle")

        exchange(vehicles, observations)

        local_events = {}
        if EGO_VEHICLE in observations:
            local_events[EVENT_ID] = {"hazard_type": HAZARD_TYPE, "track_id": 1, "trigger_frame": ""}

        fusion_rows = list(fuse_reports(local_events, ego.inbox.values(), now))
        statuses = {row["fusion_status"] for row in fusion_rows}
        status = next((item for item in ACTIVE_FUSION_STATUSES if item in statuses), "NO_ACTIVE_HAZARD")
        if status != previous_status:
            print(f"t={now}s {EGO_VEHICLE} fusion status {status}")
            previous_status = status
        if first_remote_time is None and status in REMOTE_EVIDENCE_STATUSES:
            first_remote_time = now

        for vehicle in vehicles:
            fresh_senders = sorted({
                report["sender"] for report in vehicle.inbox.values()
                if 0 <= now - report["sent_at_s"] <= MAX_REPORT_AGE_S
            })
            timeline.append({
                "simulation_time_s": now,
                "vehicle_id": vehicle.vehicle_id,
                "position_m": vehicle.position_m,
                "speed_mps": vehicle.speed_mps,
                "direction": vehicle.direction,
                "slow_vehicle_position_m": slow_vehicle_position,
                "local_hazard": HAZARD_TYPE if vehicle.vehicle_id in observations else "",
                "fresh_report_senders": ",".join(fresh_senders),
                "ego_fusion_status": status if vehicle is ego else "",
            })
            vehicle.advance(seconds=1)

    first_ego_sight = first_sight_times.get(EGO_VEHICLE)
    if first_remote_time is not None and first_ego_sight is not None:
        print(f"Remote report lead time: {first_ego_sight - first_remote_time} simulated seconds")

    project_dir = Path(__file__).resolve().parents[1]
    report_path = project_dir / "03_Detection_Reports" / report_name
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=report_path.parent) as temporary_dir:
        temporary_report = Path(temporary_dir) / report_path.name
        with temporary_report.open("w", encoding="utf-8", newline="") as destination:
            writer = csv.DictWriter(destination, REPORT_COLUMNS)
            writer.writeheader()
            writer.writerows(timeline)
        temporary_report.replace(report_path)

    print(f"Simulation report saved to {report_path}")


def main():
    run_simulation()


if __name__ == "__main__":
    main()
