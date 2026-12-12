"""Replay matched shared-road scenes and report warning and UDP timing."""

from contextlib import ExitStack
import csv
from dataclasses import asdict
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

from road_scenarios import SCENARIOS
from shared_road_env import END_TIME_S, SharedRoadEnvironment, VEHICLE_IDS
from shared_road_v2v import RoadV2VBridge


def replay(scenario, mode):
    world = SharedRoadEnvironment(scenario)
    with ExitStack() as connections:
        drop = (lambda *_: True) if mode == "packet-loss" else None
        bridge = RoadV2VBridge(connections, v2v=mode != "local", drop_packet=drop, log=lambda _: None)
        timeline = []
        for now in range(int(END_TIME_S) + 1):
            bridge.update(world)
            timeline.append({
                "scenario": scenario, "mode": mode, "tick_s": now,
                "ego_x_m": world.entities[VEHICLE_IDS[0]].x,
                "target_x_m": world.entities[world.scenario.target_id].x,
                "target_speed_mps": world.entities[world.scenario.target_id].vx,
                "target_braking": world.entities[world.scenario.target_id].brake_active,
                "local_hazard": bridge.detected.get(VEHICLE_IDS[0], {}).get("hazard_type", ""),
                "fusion_status": bridge.status, "peers": ",".join(bridge.fresh_senders),
                **asdict(bridge.decision),
            })
            world.step(1)

        notifications = list(bridge.notifications.events.values())
        truth = world.scenario.expected_hazard
        correct = [warning for warning in notifications if warning["hazard_type"] == truth]
        first_warning = correct[0]["time_s"] if correct else None
        summary = {
            "scenario": scenario, "mode": mode, "truth": truth,
            "ground_truth_time_s": world.scenario.event_time_s,
            "first_peer_s": bridge.first_remote_at, "first_local_s": bridge.first_local_at,
            "report_lead_s": (bridge.first_local_at - bridge.first_remote_at
                              if bridge.first_local_at is not None and bridge.first_remote_at is not None else None),
            "first_correct_warning_s": first_warning, "correct_warnings": len(correct),
            "false_warnings": len(notifications) - len(correct), "missed_hazards": int(truth is not None and not correct),
            "duplicate_warnings": len(notifications) - len({warning["event_id"] for warning in notifications}),
            "suppressed_warning_ticks": bridge.notifications.suppressed,
            "warning_ticks": sum(row["level"] == "WARNING" for row in timeline),
            "mean_loopback_latency_ms": (round(mean(bridge.transport.latencies_s) * 1000, 3)
                                         if bridge.transport.latencies_s else None),
        }
        network = []
        for recipient in VEHICLE_IDS:
            attempted = bridge.transport.attempted_by_receiver[recipient]
            received = bridge.transport.received_by_receiver[recipient]
            network.append({
                "scenario": scenario, "mode": mode, "recipient": recipient,
                "attempted": attempted, "sent": bridge.transport.sent_by_receiver[recipient],
                "received": received, "accepted": bridge.transport.accepted_by_receiver[recipient],
                "loss_fraction": round((attempted - received) / attempted, 4) if attempted else None,
            })
        return summary, timeline, network


def write_table(path, rows):
    with TemporaryDirectory(dir=path.parent) as temporary_dir:
        temporary = Path(temporary_dir) / path.name
        with temporary.open("w", newline="", encoding="utf-8") as output:
            writer = csv.DictWriter(output, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)
        temporary.replace(path)


def evaluate_all(output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    summaries, ticks, packets = [], [], []
    for scenario in SCENARIOS:
        baseline_at = None
        for mode in ("local", "v2v", "packet-loss"):
            metrics, timeline, network = replay(scenario, mode)
            warning_at = metrics["first_correct_warning_s"]
            if mode == "local":
                baseline_at = warning_at
            metrics["warning_lead_vs_local_s"] = baseline_at - warning_at if None not in (baseline_at, warning_at) else None
            summaries.append(metrics)
            ticks.extend(timeline)
            packets.extend(network)

    for suffix, rows in (("summary", summaries), ("ticks", ticks), ("udp", packets)):
        write_table(output_dir / f"road_evaluation_{suffix}.csv", rows)
    print(f"Matched road replay reports saved to {output_dir}")
