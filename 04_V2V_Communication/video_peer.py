"""Bidirectional UDP for two independently recorded camera views."""

from dataclasses import dataclass
import json
import math
import socket
from time import monotonic, time
from uuid import uuid4

from cooperative_fusion import MAX_REPORT_AGE_S, assess_remote_report
from video_clips import valid_clip_id
from video_hazards import HAZARDS, WARNING_CONFIDENCE, needs_stronger_evidence
from video_relevance import RelevanceAgent, RelevanceDecision, consistent_evidence
from road_classes import category


PORT = 50110
PROTOCOL = "v2v-camera/2"
SYNC_SECONDS = 0.2
RETRY_SECONDS = 0.25
UPDATE_SUFFIX = "-update"


@dataclass
class Delivery:
    """Local timing for one message, including any retransmissions."""

    started: float
    retry_at: float
    attempts: int = 1
    ack_ms: float | None = None

    def expired(self, now):
        return now - self.started >= MAX_REPORT_AGE_S


def number_in(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def valid_event(packet):
    label = packet.get("object_type")
    group = category(label) if isinstance(label, str) else None
    if group is None:
        return False
    size = packet.get("frame_size_px")
    box = packet.get("bbox_px")
    if not isinstance(size, list) or len(size) != 2 or not isinstance(box, list) or len(box) != 4:
        return False
    if any(type(value) is not int for value in size + box):
        return False
    width, height = size
    x1, y1, x2, y2 = box
    return (
        0 <= x1 < x2 <= width <= 16384 and 0 <= y1 < y2 <= height <= 16384
        and packet.get("hazard_type") == HAZARDS[group]
        and type(packet.get("track_id")) is int and packet["track_id"] > 0
        and type(packet.get("frame")) is int and packet["frame"] > 0
        and number_in(packet.get("confidence"), WARNING_CONFIDENCE[group], 1)
        and number_in(packet.get("video_time_s"), 0, 3600)
        and number_in(packet.get("sent_at_s"), 0, 1e11)
    )


class DatagramReceiver:
    def receive(self, now):
        for _ in range(64):
            try:
                payload, address = self.connection.recvfrom(65535)
            except BlockingIOError:
                break
            except ConnectionResetError:
                # Windows may report an unreachable peer before both programs start.
                continue
            if len(payload) > 2048:
                continue
            try:
                packet = json.loads(payload)
            except (ValueError, RecursionError):
                continue
            self.process(packet, address, now)


class ReportEndpoint(DatagramReceiver):
    """Shared UDP socket, per-message delivery timers, receipt logs and replay cleanup."""

    def open_endpoint(self, bind, port, log_path):
        self.delivery = {}
        self.pending = {}
        self.received = {}
        self.sent = {}
        self.delivered = set()
        self.problem = ""
        self.connection = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.connection.bind((bind, port if self.vehicle == 1 else 0))
            self.connection.setblocking(False)
            self.log = log_path.open("a", encoding="utf-8")
        except OSError:
            self.connection.close()
            raise

    def record(self, action, packet, **details):
        row = {**packet, "action": action, "logged_at_s": time(), "peer_address": self.peer, **details}
        self.log.write(json.dumps(row) + "\n")
        self.log.flush()

    def finish_pending(self, reason):
        for message_id, delivery in self.pending.items():
            self.record("unconfirmed", self.sent[message_id], attempts=delivery.attempts, reason=reason)
        self.pending.clear()

    def restart(self, round_number):
        self.finish_pending("session reset")
        self.camera.reset()
        self.position = 0
        self.round = round_number
        self.delivery.clear()
        self.agent.reset()
        self.peer_decisions.clear()
        self.received.clear()
        self.sent.clear()
        self.delivered.clear()
        self.next_sync = 0

    def accept_receipt(self, message_id, now, decision):
        delivery = self.pending[message_id]
        if delivery.expired(now):
            return
        self.pending.pop(message_id)
        delivery.ack_ms = round(1000 * (now - delivery.started), 1)
        self.delivered.add(message_id)
        # A peer's decision describes its driver only. It cannot command ours.
        if decision:
            self.peer_decisions[message_id] = decision
        self.record("delivered", self.sent[message_id], attempts=delivery.attempts,
                    ack_ms=delivery.ack_ms, **(decision.fields() if decision else {}))

    def track_delivery(self, packet, started):
        message_id = packet["message_id"]
        self.sent[message_id] = packet
        delivery = Delivery(started, started + RETRY_SECONDS)
        self.delivery[message_id] = self.pending[message_id] = delivery
        self.record("sent", packet)

    def retry_pending(self, now):
        # Only the receiver can compare packet["echo"] with its own clock.
        # Keep the original echo on retries so they cannot refresh an old alert.
        for message_id, delivery in list(self.pending.items()):
            packet = self.sent[message_id]
            if delivery.expired(now):
                self.pending.pop(message_id)
                self.record("unconfirmed", packet, attempts=delivery.attempts, reason="acknowledgment timeout")
            elif now >= delivery.retry_at and self.connected:
                self.connection.sendto(json.dumps(packet).encode(), self.peer)
                delivery.attempts += 1
                delivery.retry_at = now + RETRY_SECONDS


class VideoPeer(ReportEndpoint):
    """Vehicle 1 controls playback. Each vehicle detects and reports its own events."""

    def __init__(self, vehicle, camera, log_path, *, host=None, bind="0.0.0.0", port=PORT,
                 road_context="UNKNOWN"):
        self.vehicle = vehicle
        self.agent = RelevanceAgent(vehicle, road_context)
        self.peer_decisions = {}
        self.camera = camera
        self.host = host
        self.peer = host
        self.peer_id = 3 - vehicle
        self.session = uuid4().hex
        self.peer_session = None
        self.peer_wants_updates = False
        self.peer_clip = None
        self.peer_duration = 0.0
        self.peer_clock = 0.0
        self.last_seen = -math.inf
        self.last_echo = -math.inf
        self.next_sync = 0.0
        self.last_tick = monotonic()
        self.playing = False
        self.position = 0.0
        self.round = 1
        self.open_endpoint(bind, port, log_path)

    @property
    def connected(self):
        return monotonic() - self.last_echo <= MAX_REPORT_AGE_S

    @property
    def duration(self):
        return max(self.camera.duration, self.peer_duration)

    @property
    def driver_warning(self):
        """Only a current, locally approved peer report can activate the driver display."""
        if not self.connected:
            return None
        return self.received.get(self.agent.current_warning(monotonic()))

    def close(self):
        self.finish_pending("session closed")
        if self.peer_session:
            try:
                self.send("leave")
            except OSError:
                pass
        self.connection.close()
        self.log.close()

    def send(self, kind, **fields):
        packet = {
            "protocol": PROTOCOL, "kind": kind, "sender": self.vehicle, "receiver": self.peer_id,
            "session": self.session, "peer_session": self.peer_session, "clip": self.camera.kind,
            "round": self.round, **fields,
        }
        self.connection.sendto(json.dumps(packet, allow_nan=False).encode(), self.peer)
        return packet

    def sync(self, now):
        self.send("sync", clock=now, echo=self.peer_clock, duration=self.camera.duration,
                  playing=self.playing, position=self.position, wants_updates=self.agent.wants_updates)
        self.next_sync = now + SYNC_SECONDS

    def disconnect(self):
        self.playing = False
        self.peer = self.host
        self.peer_session = None
        self.peer_wants_updates = False
        self.peer_clip = None
        self.peer_clock = 0.0
        self.peer_duration = 0.0
        self.last_echo = -math.inf
        self.session = uuid4().hex
        self.problem = ""
        self.restart(1)

    def control(self, playing, *, replay=False):
        if self.vehicle != 1 or not self.connected:
            return
        if replay:
            self.restart(self.round + 1)
        self.playing = playing
        self.last_tick = monotonic()
        self.next_sync = 0

    def accept_sync(self, packet, address, now):
        if packet.get("peer_session") not in (None, self.session):
            return
        clock = packet.get("clock")
        if not number_in(clock, 0, 1e12) or not number_in(packet.get("duration"), 0.1, 3600):
            return
        if not number_in(packet.get("position"), 0, 3600) or type(packet.get("playing")) is not bool:
            return
        if self.peer_session is not None and packet["session"] != self.peer_session:
            return
        if self.peer_clip and packet["clip"] != self.peer_clip:
            return
        if clock <= self.peer_clock:
            return
        if self.peer is None:
            self.peer = address
        if self.peer_session is None:
            self.next_sync = 0
        self.peer_session = packet["session"]
        self.last_seen = now
        self.peer_clock = clock
        self.peer_duration = packet["duration"]
        self.peer_clip = packet["clip"]
        if self.peer_clip == self.camera.kind:
            self.problem = "Both vehicles chose the same clip. Go back and pick different clips."
            return
        echo = packet.get("echo")
        if packet.get("peer_session") != self.session or not number_in(echo, now - MAX_REPORT_AGE_S, now):
            return
        self.last_echo = echo
        # Opt in independently on each laptop. Older players only understand
        # the original report, and cannot acknowledge a follow-up.
        self.peer_wants_updates = packet.get("wants_updates") is True
        if self.vehicle == 2:
            if packet["round"] > self.round:
                self.restart(packet["round"])
            self.position = max(self.position, packet["position"])
            self.playing = packet["playing"]
            self.last_tick = now

    def process(self, packet, address, now):
        if not isinstance(packet, dict) or packet.get("protocol") != PROTOCOL:
            return
        if self.peer is not None and address != self.peer:
            return
        if type(packet.get("sender")) is not int or type(packet.get("receiver")) is not int:
            return
        if packet["sender"] != self.peer_id or packet["receiver"] != self.vehicle:
            return
        if not isinstance(packet.get("session"), str) or len(packet["session"]) != 32:
            return
        if not valid_clip_id(packet.get("clip")):
            return
        if type(packet.get("round")) is not int or packet["round"] < 1:
            return
        if packet.get("kind") == "sync":
            self.accept_sync(packet, address, now)
            return
        if packet["session"] != self.peer_session or packet.get("peer_session") != self.session:
            return
        if packet.get("kind") == "leave":
            self.disconnect()
            return
        if not self.connected or packet["clip"] != self.peer_clip or packet["round"] != self.round:
            return
        message_id = packet.get("message_id")
        if not isinstance(message_id, str) or not message_id:
            return
        if packet.get("kind") == "ack" and message_id in self.pending:
            self.accept_receipt(message_id, now, RelevanceDecision.from_ack(packet.get("decision")))
        elif packet.get("kind") == "alert" and valid_event(packet):
            self.accept_alert(packet, now)

    def accept_alert(self, packet, now):
        message_id = packet["message_id"]
        expected = f"{self.peer_session}-{self.round}-{packet['hazard_type']}-{packet['track_id']}"
        update = packet.get("is_update", False)
        if type(update) is not bool or packet.get("event_id") != expected:
            return
        if message_id != (expected + UPDATE_SUFFIX if update else expected):
            return
        # The sender echoed our recent heartbeat. This bounds age without
        # comparing unsynchronized laptop clocks or independent clip times.
        if not number_in(packet.get("echo"), now - MAX_REPORT_AGE_S, now):
            return
        if message_id not in self.received:
            # UDP can deliver the update first or lose the initial message.
            # Accept a self-contained update, but never let both packets warn.
            if update:
                if (not self.agent.wants_updates or needs_stronger_evidence(packet)
                        or not consistent_evidence(packet)):
                    return
                first = self.received.get(expected)
                if first and (first["frame"] >= packet["frame"] or not needs_stronger_evidence(first)):
                    return
            else:
                newer = self.received.get(expected + UPDATE_SUFFIX)
                if newer and (packet["frame"] >= newer["frame"] or not needs_stronger_evidence(packet)):
                    return
            status, reason = assess_remote_report(packet, None, now - packet["echo"], ego_vehicle=self.vehicle)
            if status != "REMOTE_REPORT_NOT_CORROBORATED_LOCALLY":
                return
            decision = self.agent.evaluate(packet, now)
            self.received[message_id] = packet
            self.record("received", packet, fusion_status=status, reason=reason, **decision.fields())
        # Acknowledge receipt even when the receiver chose to ignore the hazard.
        self.send("ack", message_id=message_id,
                  decision=self.agent.decisions[message_id].acknowledgment())

    def update(self):
        now = monotonic()
        self.receive(now)
        if self.peer_session is not None and now - self.last_seen > MAX_REPORT_AGE_S:
            self.disconnect()
        if not self.connected:
            self.playing = False
        if self.playing:
            self.position = min(self.duration, self.position + now - self.last_tick)
            if self.position >= self.duration:
                self.playing = False
        self.last_tick = now
        if self.peer is not None and now >= self.next_sync:
            self.sync(now)
        self.retry_pending(now)
        for event in self.camera.advance(self.position):
            if not self.connected:
                continue
            event_id = f"{self.session}-{self.round}-{event['hazard_type']}-{event['track_id']}"
            # Stable event identity, independent acknowledgments and retry clocks.
            message_id = event_id
            if event.get("is_update"):
                if not self.peer_wants_updates:
                    continue
                message_id += UPDATE_SUFFIX
            started = monotonic()
            packet = self.send("alert", message_id=message_id, event_id=event_id, sent_at_s=time(),
                               echo=self.peer_clock, **event)
            self.track_delivery(packet, started)
