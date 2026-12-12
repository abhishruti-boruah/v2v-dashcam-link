"""Exchange JSON V2V reports over UDP between three localhost endpoints."""

from collections import Counter
from contextlib import ExitStack
import json
import socket
from time import monotonic

from multi_vehicle_simulation import LAST_TICK_S, START_POSITIONS_M, reachable_peers, run_simulation
from road_messages import valid_road_report


LOOPBACK = "127.0.0.1"
RECEIVE_TIMEOUT_S = 0.2


def decode_report(payload, address, senders_by_address, *, require_position=False, latest_timestamp=LAST_TICK_S):
    expected_sender = senders_by_address.get(address)
    if expected_sender is None:
        return None

    try:
        report = json.loads(payload)
    except (ValueError, RecursionError):
        return None

    if not isinstance(report, dict) or report.get("sender") != expected_sender:
        return None
    for key in ("message_id", "event_id", "hazard_type"):
        value = report.get(key)
        if not isinstance(value, str) or not value:
            return None
    sent_at = report.get("sent_at_s")
    if type(sent_at) not in (int, float) or not 0 <= sent_at <= latest_timestamp:
        return None
    if (require_position or "version" in report) and not valid_road_report(report):
        return None

    return report


class UdpTransport:
    def __init__(self, sockets, *, require_position=False, drop_packet=None):
        self.sockets = sockets
        self.addresses = {vehicle_id: connection.getsockname() for vehicle_id, connection in sockets.items()}
        self.senders_by_address = {address: vehicle_id for vehicle_id, address in self.addresses.items()}
        self.sent = 0
        self.accepted = 0
        self.require_position = require_position
        self.drop_packet = drop_packet
        self.attempted_by_receiver = Counter()
        self.sent_by_receiver = Counter()
        self.received_by_receiver = Counter()
        self.accepted_by_receiver = Counter()
        self.latencies_s = []
        self.seen_messages = set()

    def exchange(self, vehicles, observations):
        expected = Counter()
        sent_times = {}
        for sender in vehicles:
            report = observations.get(sender.vehicle_id)
            if report is None:
                continue

            payload = json.dumps(report).encode("utf-8")
            source = self.sockets[sender.vehicle_id]
            for receiver in reachable_peers(sender, vehicles):
                self.attempted_by_receiver[receiver.vehicle_id] += 1
                if self.drop_packet is not None and self.drop_packet(sender, receiver, report):
                    continue
                sent_times[receiver.vehicle_id, sender.vehicle_id, report["message_id"]] = monotonic()
                source.sendto(payload, self.addresses[receiver.vehicle_id])
                self.sent += 1
                expected[receiver.vehicle_id] += 1
                self.sent_by_receiver[receiver.vehicle_id] += 1

        for receiver in vehicles:
            connection = self.sockets[receiver.vehicle_id]
            for _ in range(expected[receiver.vehicle_id]):
                try:
                    payload, address = connection.recvfrom(65535)
                except socket.timeout:
                    break

                received_at = monotonic()
                self.received_by_receiver[receiver.vehicle_id] += 1
                report = decode_report(payload, address, self.senders_by_address, require_position=self.require_position)
                if report is None or report["sender"] == receiver.vehicle_id:
                    continue
                sent_at = sent_times.get((receiver.vehicle_id, report["sender"], report["message_id"]))
                if sent_at is not None:
                    self.latencies_s.append(received_at - sent_at)
                key = (report["sender"], report["event_id"])
                previous = receiver.inbox.get(key)
                identity = (receiver.vehicle_id, report["sender"], report["message_id"])
                if identity not in self.seen_messages and (previous is None or report["sent_at_s"] > previous["sent_at_s"]):
                    receiver.inbox[key] = report
                    self.seen_messages.add(identity)
                    self.accepted += 1
                    self.accepted_by_receiver[receiver.vehicle_id] += 1


def run_udp_simulation(report_name="udp_vehicle_simulation_report.csv", real_time=True):
    with ExitStack() as stack:
        sockets = {}
        for vehicle_id in START_POSITIONS_M:
            connection = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            connection.bind((LOOPBACK, 0))
            connection.settimeout(RECEIVE_TIMEOUT_S)
            sockets[vehicle_id] = connection
            address, port = connection.getsockname()
            print(f"{vehicle_id} UDP endpoint {address}:{port}")

        transport = UdpTransport(sockets)
        run_simulation(
            exchange=transport.exchange,
            report_name=report_name,
            real_time=real_time,
        )
        print(f"UDP datagrams sent: {transport.sent}")
        print(f"UDP datagrams accepted: {transport.accepted}")


def main():
    run_udp_simulation()


if __name__ == "__main__":
    main()
