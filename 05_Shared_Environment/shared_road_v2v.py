"""Send reports from the shared road simulation over the localhost UDP transport."""

from contextlib import ExitStack
import json
from math import hypot
from pathlib import Path
import socket
import sys

import pygame

from shared_road_env import MUTED, PANEL, SLOW_VEHICLE_COLOR, VEHICLE_IDS, VISIBLE, draw_text, run_viewer

# The numbered folders are entry-point directories, not Python packages.
project_dir = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(project_dir / folder) for folder in ("04_V2V_Communication", "05_Agentic_Reasoning")]

from cooperative_fusion import EGO_VEHICLE
from decision_coordinator import assess_scene
from driver_notification import DriverNotifications, driver_text
from llm_proposal import ollama_proposer
from multi_vehicle_simulation import ACTIVE_FUSION_STATUSES, REMOTE_EVIDENCE_STATUSES, VehicleAgent
from road_hazard_prediction import predict_hazard
from road_messages import PROTOCOL_VERSION, ROAD_FRAME
from safety_guardian import Decision, HAZARD_PRIORITIES
from udp_vehicle_simulation import LOOPBACK, RECEIVE_TIMEOUT_S, UdpTransport


STATUS_LABELS = {
    "NO_ACTIVE_HAZARD": "Watching the road",
    "REMOTE_REPORT_NOT_CORROBORATED_LOCALLY": "Peer reports a road hazard",
    "CORROBORATED_HAZARD": "Local view corroborates the peer report",
    "LOCAL_ONLY_HAZARD": "Hazard seen locally",
}


class RoadV2VBridge:
    def __init__(self, connections, *, v2v=True, drop_packet=None, proposer=None, log=print):
        self.connections = connections
        self.v2v = v2v
        self.drop_packet = drop_packet
        self.proposer = proposer
        self.log = log
        self.reset()

    def reset(self):
        self.connections.close()
        sockets = {}
        for vehicle_id in VEHICLE_IDS if self.v2v else ():
            connection = self.connections.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            connection.bind((LOOPBACK, 0))
            connection.settimeout(RECEIVE_TIMEOUT_S)
            sockets[vehicle_id] = connection

        self.transport = UdpTransport(sockets, require_position=True, drop_packet=self.drop_packet)
        self.vehicles = {vehicle_id: VehicleAgent(vehicle_id, position_m=0.0) for vehicle_id in VEHICLE_IDS}
        self.last_tick = -1
        self.status = "NO_ACTIVE_HAZARD"
        self.fresh_senders = []
        self.first_remote_at = None
        self.first_local_at = None
        self.decision = Decision("CLEAR", "No current hazard evidence")
        self.notifications = DriverNotifications()
        self.fusion_rows = []
        self.detected = {}
        self.proposal_source = "RULES"

    def local_reports(self, world, now):
        reports = {}
        for vehicle_id, vehicle in self.vehicles.items():
            entity = world.entities[vehicle_id]
            vehicle.position_m = entity.x
            vehicle.speed_mps = hypot(entity.vx, entity.vy)
            visible = world.get_local_observations(vehicle_id)
            candidate = min(
                ((item, hazard) for item in visible if (hazard := predict_hazard(item, vehicle.speed_mps))),
                key=lambda item: hypot(item[0]["x"] - entity.x, item[0]["y"] - entity.y),
                default=None,
            )
            if candidate is not None:
                target, hazard = candidate
                reports[vehicle_id] = {
                    "version": PROTOCOL_VERSION, "coordinate_frame": ROAD_FRAME, "position_unit": "m",
                    "event_scope": "shared", "heading": entity.heading,
                    "message_id": f"{vehicle_id}-{now}",
                    "sender": vehicle_id,
                    "event_id": target["entity_id"],
                    "hazard_type": hazard.hazard_type,
                    "severity": HAZARD_PRIORITIES[hazard.hazard_type], "confidence": 1.0,
                    "hazard_position_m": target["x"],
                    "hazard_lateral_m": hazard.lateral_m,
                    "sent_at_s": now,
                }
        return reports

    def update(self, world):
        now = int(world.time)
        if now == self.last_tick:
            return
        self.last_tick = now

        reports = self.local_reports(world, now)
        self.detected = reports
        if self.v2v:
            self.transport.exchange(self.vehicles.values(), reports)
        ego = self.vehicles[EGO_VEHICLE]
        ego_report = reports.get(EGO_VEHICLE)
        local_events = {}
        if ego_report is not None:
            local_events[ego_report["event_id"]] = {
                **ego_report, "track_id": 1, "trigger_frame": "",
            }
            if self.first_local_at is None:
                self.first_local_at = now
                self.log(f"t={now}s {EGO_VEHICLE} first detects {ego_report['hazard_type']}")

        ego_entity = world.entities[EGO_VEHICLE]
        assessment = assess_scene(local_events, ego.inbox.values(), x=ego_entity.x, y=ego_entity.y,
                                  heading=ego_entity.heading, now=now, proposer=self.proposer)
        fusion_rows = assessment.rows
        self.fusion_rows = fusion_rows
        self.proposal_source = assessment.proposal_source
        statuses = {row["fusion_status"] for row in fusion_rows}
        status = next((item for item in ACTIVE_FUSION_STATUSES if item in statuses), "NO_ACTIVE_HAZARD")
        self.fresh_senders = sorted({
            row["remote_vehicle_id"] for row in fusion_rows
            if row["fusion_status"] in REMOTE_EVIDENCE_STATUSES
        })
        if self.first_remote_at is None and self.fresh_senders:
            self.first_remote_at = now
        if status != self.status:
            self.log(f"t={now}s {EGO_VEHICLE} fusion status {status}")
            self.status = status

        self.decision = assessment.decision
        notification = self.notifications.issue(self.decision, now)
        if notification is not None:
            self.log(f"{EGO_VEHICLE} driver notification {json.dumps(notification)}")

    def draw(self, screen, fonts):
        _, body, small = fonts
        panel = pygame.Rect(36, 570, 968, 160)
        pygame.draw.rect(screen, PANEL, panel, border_radius=12)
        mode = "UDP FUSION" if self.v2v else "LOCAL SENSING"
        draw_text(screen, small, f"{EGO_VEHICLE} {mode}", (52, 582), MUTED)
        draw_text(screen, body, STATUS_LABELS[self.status], (52, 605), VISIBLE)
        peers = f"Fresh reports from {', '.join(self.fresh_senders)}" if self.fresh_senders else "Awaiting fresh peer evidence"
        if not self.v2v:
            peers = "Local visibility only"
        draw_text(screen, small, peers, (52, 636), MUTED)

        counts = f"UDP  {self.transport.accepted}/{self.transport.sent} accepted" if self.v2v else "UDP disabled"
        draw_text(screen, body, counts, (panel.right - 16 - body.size(counts)[0], 594))
        if self.first_remote_at is not None and self.first_local_at is not None:
            lead = f"{self.first_local_at - self.first_remote_at} s report lead"
            draw_text(screen, small, lead, (panel.right - 16 - small.size(lead)[0], 630), VISIBLE)
        pygame.draw.line(screen, MUTED, (52, 659), (panel.right - 16, 659))
        color = SLOW_VEHICLE_COLOR if self.decision.level == "WARNING" else VISIBLE
        draw_text(screen, body, driver_text(self.decision), (52, 669), color)
        draw_text(screen, small, self.decision.reason, (52, 700), MUTED)
        evidence = self.decision.evidence
        detail = f"{self.decision.priority.title()} priority" if self.decision.priority else ""
        if self.decision.age_s is not None and evidence != "LOCAL_ONLY_HAZARD":
            detail += f"  /  peer evidence {self.decision.age_s:g} s old"
        if detail:
            draw_text(screen, small, detail, (panel.right - 16 - small.size(detail)[0], 700), MUTED)


def main(scenario="slow", *, v2v=True, llm_model=None):
    with ExitStack() as connections:
        proposer = ollama_proposer(llm_model) if llm_model else None
        run_viewer(RoadV2VBridge(connections, v2v=v2v, proposer=proposer), scenario)


if __name__ == "__main__":
    main()
