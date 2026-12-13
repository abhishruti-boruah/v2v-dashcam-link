"""Three independent UDP video clients sharing V1's playback clock and relay."""

from dataclasses import dataclass
import json
import re
import socket
from time import monotonic, time
from uuid import uuid4

from cooperative_fusion import MAX_REPORT_AGE_S
from fleet_road import FleetAgent, FleetDecision, RoadPlan, VEHICLES
from video_clips import valid_clip_id
from video_hazards import needs_stronger_evidence
from video_peer import DatagramReceiver, ReportEndpoint, UPDATE_SUFFIX, number_in, valid_event
from video_relevance import consistent_evidence

PROTOCOL = "v2v-fleet/1"
HEARTBEAT = 0.12
STATE_INTERVAL = 0.08
ERRORS = {"busy": "Vehicle ID already in use. Choose another role.",
          "clip": "Another vehicle is using this video. Choose a different recording."}


def valid_id(value):
    return type(value) is int and value in VEHICLES


def token(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value) is not None


def valid_member(vehicle, session, clip, duration, clock):
    return (valid_id(vehicle) and token(session) and valid_clip_id(clip)
            and number_in(duration, 0.001, 3600) and number_in(clock, 0, 1e12))


def transmit(connection, address, /, **fields):
    connection.sendto(json.dumps(dict(fields, protocol=PROTOCOL), separators=(",", ":")).encode(), address)


@dataclass
class Member:
    session: str
    clip: str
    duration: float
    clock: float


class VideoRoom(DatagramReceiver):
    """Only the host can change playback. The relay makes no driver decisions."""

    def __init__(self, plan, bind="127.0.0.1", port=0):
        self.plan = plan
        self.room_id = uuid4().hex
        self.members = {}
        self.addresses = {}
        self.last_seen = {}
        self.round = 1
        self.sequence = 0
        self.playing = False
        self.position = 0.0
        self.duration = 0.0
        self.last_tick = monotonic()
        self.next_state = 0
        self.connection = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.connection.bind((bind, port))
            self.connection.setblocking(False)
        except OSError:
            self.connection.close()
            raise

    @property
    def connected(self):
        return 1 in self.members and len(self.members) >= 2

    def close(self):
        self.connection.close()

    def control(self, playing, *, replay=False):
        if replay:
            self.round += 1
            self.position = 0
            self.duration = max((m.duration for m in self.members.values()), default=0)
        self.playing = self.connected and playing and self.position < self.duration
        self.last_tick = monotonic()
        self.next_state = 0

    def drop(self, vehicle):
        del self.members[vehicle], self.addresses[vehicle], self.last_seen[vehicle]
        if not self.connected:
            self.playing = False
        self.next_state = 0

    def heartbeat(self, packet, address, now):
        v, session, clip = packet["sender"], packet.get("session"), packet.get("clip")
        duration, clock = packet.get("duration"), packet.get("clock")
        if not valid_member(v, session, clip, duration, clock) or (v == 1 and address[0] != "127.0.0.1"):
            return
        current = self.members.get(v)
        if current and (self.addresses[v] != address or current.session != session):
            transmit(self.connection, address, kind="busy", session=session)
            return
        if current and (current.clip != clip or current.duration != duration or clock <= current.clock):
            return
        if not current:
            if any(m.clip == clip for m in self.members.values()):
                transmit(self.connection, address, kind="clip", session=session)
                return
            if address in self.addresses.values() or any(m.session == session for m in self.members.values()):
                return
            self.next_state = 0
        self.members[v] = Member(session, clip, duration, clock)
        self.duration = max(self.duration, duration)
        self.addresses[v], self.last_seen[v] = address, now

    def process(self, packet, address, now):
        if not isinstance(packet, dict) or packet.get("protocol") != PROTOCOL:
            return
        sender, kind = packet.get("sender"), packet.get("kind")
        if not valid_id(sender):
            return
        if kind == "heartbeat":
            self.heartbeat(packet, address, now)
            return
        if (self.addresses.get(sender) != address or self.members[sender].session != packet.get("session")
                or packet.get("room_id") != self.room_id):
            return
        if kind == "leave":
            self.drop(sender)
            return
        target = packet.get("receiver")
        if (kind not in ("alert", "ack") or not self.connected or not valid_id(target)
                or target == sender or target not in self.members or packet.get("round") != self.round
                or packet.get("peer_session") != self.members[target].session):
            return
        if kind == "alert":
            at = packet.get("video_time_s")
            if (not number_in(at, 0, self.members[sender].duration)
                    or abs(self.position - at) > MAX_REPORT_AGE_S or not self.plan.nearby(sender, target, at)):
                return
        transmit(self.connection, self.addresses[target], **packet)

    def update(self):
        now = monotonic()
        for v, seen in list(self.last_seen.items()):
            if now - seen > MAX_REPORT_AGE_S:
                self.drop(v)
        if self.playing:
            self.position = min(self.duration, self.position + now - self.last_tick)
            self.playing = self.position < self.duration
        self.last_tick = now
        self.receive(now)
        if now < self.next_state:
            return
        self.next_state = now + STATE_INTERVAL
        self.sequence += 1
        roster = [[v, m.session, m.clip, m.duration, m.clock] for v, m in self.members.items()]
        for address in self.addresses.values():
            transmit(self.connection, address, kind="state", sequence=self.sequence, room_id=self.room_id,
                     round=self.round, playing=self.playing, position=self.position, duration=self.duration,
                     members=roster, plan=self.plan.wire())


def identifiers(session, round_number, event, target):
    event_id = f"{session}-{round_number}-{event['hazard_type']}-{event['track_id']}"
    mid = f"{event_id}-to-{target}"
    return event_id, mid + UPDATE_SUFFIX if event.get("is_update") else mid


class FleetPeer(ReportEndpoint):
    def __init__(self, vehicle, camera, log_path, host):
        if not valid_id(vehicle):
            raise ValueError("Unknown vehicle")
        self.vehicle, self.camera, self.peer = vehicle, camera, host
        self.session = uuid4().hex
        self.agent = FleetAgent(vehicle)
        self.peer_decisions = {}
        self.out_of_range = {}
        self.members = {}
        self.plan = self.room_id = None
        self.sequence = self.round = self.next_sync = 0
        self.last_tick = monotonic()
        self.last_seen = self.last_echo = -float("inf")
        self.playing = False
        self.position = 0
        self.duration = camera.duration
        self.open_endpoint("127.0.0.1" if host[0] == "127.0.0.1" else "0.0.0.0", 0, log_path)

    @property
    def connected(self):
        return (1 in self.members and len(self.members) >= 2
                and monotonic() - self.last_echo <= MAX_REPORT_AGE_S)

    @property
    def driver_warning(self):
        if not self.connected:
            return None
        mid = self.agent.current_warning(monotonic(), self.plan.route(self.vehicle), self.position)
        return self.received.get(mid)

    @property
    def driver_monitor(self):
        if self.connected and self.received:
            mid = next(reversed(self.received))
            packet = self.received[mid]
            if (self.agent.decisions[mid].action == "MONITOR"
                    and monotonic() < packet["echo"] + MAX_REPORT_AGE_S):
                return packet
        return None

    def close(self):
        try:
            if self.room_id:
                transmit(self.connection, self.peer, kind="leave", sender=self.vehicle,
                         session=self.session, room_id=self.room_id)
            self.finish_pending("session closed")
        finally:
            self.connection.close()
            self.log.close()

    def state(self, data, now):
        rid, seq, rnd = data.get("room_id"), data.get("sequence"), data.get("round")
        position, duration, roster = data.get("position"), data.get("duration"), data.get("members")
        if (not token(rid) or type(seq) is not int or seq < 1 or type(rnd) is not int or rnd < 1
                or type(data.get("playing")) is not bool or not number_in(duration, self.camera.duration, 3600)
                or not number_in(position, 0, duration) or not isinstance(roster, list) or not 1 <= len(roster) <= 3
                or (rid == self.room_id and (seq <= self.sequence or rnd < self.round))
                or (self.room_id and rid != self.room_id and now - self.last_seen <= MAX_REPORT_AGE_S)):
            return
        members = {}
        for row in roster:
            if not isinstance(row, list) or len(row) != 5 or not valid_member(*row) or row[0] in members:
                return
            members[row[0]] = Member(*row[1:])
        own = members.get(self.vehicle)
        if (not own or own.session != self.session or own.clip != self.camera.kind
                or not number_in(own.clock, now - MAX_REPORT_AGE_S, now)):
            return
        try:
            plan = RoadPlan.parse(data.get("plan"))
        except ValueError:
            return
        if self.room_id == rid and self.plan != plan:
            return
        fresh = self.room_id != rid or self.round != rnd
        if fresh:
            self.restart(rnd)
            if position > 0:
                self.camera.join_at(position)
        elif not self.members and position > self.position:
            # The host kept playing during a heartbeat outage.
            self.camera.reset()
            self.camera.join_at(position)
        self.members, self.plan, self.room_id, self.sequence = members, plan, rid, seq
        self.last_seen, self.last_echo, self.problem = now, own.clock, ""
        self.position, self.duration, self.last_tick = position, duration, now
        self.playing = data["playing"] and self.connected

    def restart(self, round_number):
        super().restart(round_number)
        self.out_of_range.clear()

    def send(self, target, kind, **fields):
        packet = dict(protocol=PROTOCOL, room_id=self.room_id, round=self.round, kind=kind,
                      sender=self.vehicle, receiver=target, session=self.session,
                      peer_session=self.members[target].session, **fields)
        transmit(self.connection, self.peer, **packet)
        return packet

    def publish(self, event):
        at = event["video_time_s"]
        if not self.connected or abs(self.position - at) > MAX_REPORT_AGE_S:
            return
        location = self.plan.location(self.vehicle, at, event["hazard_type"])
        for target, member in self.members.items():
            if target == self.vehicle:
                continue
            if not self.plan.nearby(self.vehicle, target, at):
                self.out_of_range[target] = event
                continue
            eid, mid = identifiers(self.session, self.round, event, target)
            if mid in self.sent:
                continue
            started = monotonic()
            packet = self.send(target, "alert", message_id=mid, event_id=eid, sent_at_s=time(),
                               clip=self.camera.kind, echo=member.clock, **event, **location)
            self.track_delivery(packet, started)

    def process(self, packet, address, now):
        if address != self.peer or not isinstance(packet, dict) or packet.get("protocol") != PROTOCOL:
            return
        kind = packet.get("kind")
        if kind == "state":
            self.state(packet, now)
            return
        if kind in ("busy", "clip") and packet.get("session") == self.session:
            self.problem = ERRORS[kind]
            return
        sender, mid = packet.get("sender"), packet.get("message_id")
        if (not self.connected or not valid_id(sender) or sender == self.vehicle or sender not in self.members
                or packet.get("room_id") != self.room_id or type(packet.get("round")) is not int
                or packet["round"] != self.round or not valid_id(packet.get("receiver"))
                or packet["receiver"] != self.vehicle or packet.get("peer_session") != self.session
                or self.members[sender].session != packet.get("session") or not isinstance(mid, str)):
            return
        if kind == "ack" and mid in self.pending:
            original = self.sent[mid]
            if original["receiver"] != sender or original["peer_session"] != packet["session"]:
                return
            decision = FleetDecision.from_ack(packet.get("decision"), self.vehicle, sender)
            if decision:
                self.accept_receipt(mid, now, decision)
        elif kind == "alert" and valid_event(packet):
            self.accept_alert(packet, now)

    def accept_alert(self, packet, now):
        sender, mid, at = packet["sender"], packet["message_id"], packet["video_time_s"]
        location = self.plan.location(sender, at, packet["hazard_type"])
        if (packet.get("clip") != self.members[sender].clip or at > self.members[sender].duration
                or not number_in(packet.get("echo"), now - MAX_REPORT_AGE_S, now)
                or abs(self.position - at) > MAX_REPORT_AGE_S or not self.plan.nearby(sender, self.vehicle, at)
                or any(packet.get(k) != value for k, value in location.items())
                or type(packet.get("is_update", False)) is not bool
                or identifiers(packet["session"], self.round, packet, self.vehicle) != (packet.get("event_id"), mid)):
            return
        if mid not in self.received:
            if packet.get("is_update"):
                first = self.received.get(mid.removesuffix(UPDATE_SUFFIX))
                if (needs_stronger_evidence(packet) or not consistent_evidence(packet)
                        or (first and (first["frame"] >= packet["frame"] or not needs_stronger_evidence(first)))):
                    return
            else:
                newer = self.received.get(mid + UPDATE_SUFFIX)
                if newer and (newer["frame"] <= packet["frame"] or not needs_stronger_evidence(packet)):
                    return
            decision = self.agent.evaluate(packet, now, self.plan, self.position)
            self.received[mid] = packet
            self.record("received", packet, **decision.fields())
        self.send(sender, "ack", message_id=mid, decision=self.agent.decisions[mid].acknowledgment())

    def update(self):
        now = monotonic()
        self.receive(now)
        if self.members and now - self.last_echo > MAX_REPORT_AGE_S:
            self.members = {}
            self.playing = False
            self.finish_pending("host timeout")
            self.agent.active.clear()
            self.agent.recent.clear()
        if now >= self.next_sync:
            transmit(self.connection, self.peer, kind="heartbeat", sender=self.vehicle, session=self.session,
                     clip=self.camera.kind, duration=self.camera.duration, clock=now)
            self.next_sync = now + HEARTBEAT
        self.retry_pending(now)
        if self.playing:
            self.position = min(self.duration, self.position + now - self.last_tick)
        self.last_tick = now
        for event in self.camera.advance(self.position):
            self.publish(event)
