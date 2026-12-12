"""Exchange a real UDP datagram between two hosts replaying one road scene."""

from contextlib import ExitStack
from dataclasses import asdict
import json
import socket
from time import monotonic, sleep, time
from uuid import uuid4

from cooperative_fusion import EGO_VEHICLE
from decision_coordinator import assess_scene
from driver_notification import DriverNotifications, driver_text
from multi_vehicle_simulation import reachable_peers
from shared_road_env import END_TIME_S, SharedRoadEnvironment
from shared_road_v2v import RoadV2VBridge
from udp_vehicle_simulation import decode_report


def assess_at(ego, report, now, vehicle_id):
    return assess_scene({}, [report], x=ego.x, y=ego.y, heading=ego.heading, now=now, ego_vehicle=vehicle_id)


def select_replay_warning(scenario):
    """Select the first peer observation that supports a warning before local sight."""
    world = SharedRoadEnvironment(scenario)
    with ExitStack() as sockets:
        bridge = RoadV2VBridge(sockets, v2v=False)
        for tick in range(int(END_TIME_S) + 1):
            reports = bridge.local_reports(world, tick)
            if EGO_VEHICLE not in reports:
                for sender, report in reports.items():
                    reachable = reachable_peers(bridge.vehicles[sender], bridge.vehicles.values())
                    if not any(peer.vehicle_id == EGO_VEHICLE for peer in reachable):
                        continue
                    ego = world.entities[EGO_VEHICLE]
                    if assess_at(ego, report, tick, EGO_VEHICLE).decision.level == "WARNING":
                        return tick, ego, report
            world.step(1)
    raise SystemExit(f"Scenario {scenario} has no eligible peer warning before local sight")


def send_peer(connection, peer, args, tick, observation, record):
    report = {
        **observation, "sender": args.vehicle_id,
        "simulated_observer": observation["sender"], "scenario": args.scenario, "scenario_tick_s": tick,
        "message_id": f"{args.vehicle_id}-{uuid4().hex}", "sent_at_s": time(),
    }
    payload = json.dumps(report).encode("utf-8")
    for attempt in range(1, args.repeat + 1):
        connection.sendto(payload, peer)
        record("sent", message_id=report["message_id"], attempt=attempt, peer=peer, packet=report)
        if attempt < args.repeat:
            sleep(0.05)
    print(f"Sent {args.repeat} packets for {report['message_id']}", flush=True)


def receive_peer(connection, peer, args, tick, ego, record):
    deadline = monotonic() + args.timeout
    seen = set()
    notifier = DriverNotifications()
    while (remaining := deadline - monotonic()) > 0:
        connection.settimeout(remaining)
        try:
            payload, address = connection.recvfrom(65_535)
        except socket.timeout:
            break
        received_at = time()
        report = decode_report(payload, address, {peer: args.peer_id},
                               require_position=True, latest_timestamp=received_at)
        if report is None or report.get("scenario") != args.scenario or report.get("scenario_tick_s") != tick:
            record("rejected", source=address, reason="Unexpected sender, packet shape, time, or scenario")
            continue
        message_id = report["message_id"]
        if message_id in seen:
            record("duplicate", message_id=message_id, source=address)
            continue
        seen.add(message_id)
        assessment = assess_at(ego, report, received_at, args.vehicle_id)
        record("received", message_id=message_id, source=address, packet=report,
               received_at_s=received_at, decision=asdict(assessment.decision),
               **({"one_way_latency_ms": round((received_at - report["sent_at_s"]) * 1000, 3)}
                  if args.clocks_synced else {}))
        notification = notifier.issue(assessment.decision, tick)
        if notification is not None:
            record("approved_warning", **notification)
            print(f"{driver_text(assessment.decision)}  [{message_id}]", flush=True)
            deadline = min(deadline, monotonic() + 0.5)
    if not notifier.events:
        raise SystemExit("No warning approved. Check the receiver log for packet and freshness evidence.")


def run_lan(args):
    if args.vehicle_id == args.peer_id:
        raise SystemExit("Vehicle and peer IDs must be different")
    if not 1 <= args.port <= 65_535 or not 1 <= args.peer_port <= 65_535:
        raise SystemExit("Both UDP ports must be between 1 and 65535")
    if not 1 <= args.repeat <= 10 or not 0 < args.timeout <= 120:
        raise SystemExit("Use 1–10 repeats and a receiver timeout of at most 120 seconds")
    tick, ego, observation = select_replay_warning(args.scenario)
    peer = (socket.gethostbyname(args.peer_host), args.peer_port)
    log_path = args.log.resolve()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    run_id = uuid4().hex
    with log_path.open("a", encoding="utf-8") as log, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
        connection.bind((args.bind, args.port))

        def record(kind, **details):
            entry = {"run_id": run_id, "kind": kind, "role": args.role, "vehicle_id": args.vehicle_id, **details}
            log.write(json.dumps(entry) + "\n")
            log.flush()

        print(f"{args.vehicle_id} {args.role} UDP endpoint {args.bind}:{args.port}. Log {log_path}", flush=True)
        if args.role == "lead":
            send_peer(connection, peer, args, tick, observation, record)
        else:
            receive_peer(connection, peer, args, tick, ego, record)
