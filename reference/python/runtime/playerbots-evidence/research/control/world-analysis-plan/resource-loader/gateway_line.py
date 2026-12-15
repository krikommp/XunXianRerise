"""Wire the existing local line-entry protocol to a provisioned CLS route."""

from collections import Counter, deque
from contextlib import contextmanager
from pathlib import Path
import secrets
import socket
import struct
import sys
from threading import Event, Lock, Thread

if Path(__file__).is_file():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server-minimal"))
import line_protocol as wire
from line_server import LineServer, WhStream


class GatewayLineServer(LineServer):
    def __init__(self, gateway_address, allocate_route, observations=None):
        super().__init__(f"{gateway_address[0]}:{gateway_address[1]}")
        self.allocate_route = allocate_route
        self.observations = observations

    def _note(self, address, event):
        if self.observations is None:
            super()._note(address, event)
        else:
            self.observations.event(event.split(" ", 1)[0])

    def _ticket(self, peer):
        self.client_id = self.allocate_route()["client_id"]
        return super()._ticket(peer)


class LineObservations:
    """Bounded diagnostics for the actual loopback line listener."""

    def __init__(self):
        self._lock = Lock()
        self._received = 0
        self._sent = 0
        self._events = Counter()
        self._shapes = deque(maxlen=32)

    def received(self, data):
        with self._lock:
            self._received += 1
            kind = data[1] & 0x0F if len(data) >= 2 else None
            self._shapes.append((self._received, kind, len(data)))

    def sent(self):
        with self._lock:
            self._sent += 1

    def event(self, name):
        with self._lock:
            self._events[name] += 1

    def snapshot(self):
        with self._lock:
            return {
                "datagrams_in": self._received,
                "datagrams_out": self._sent,
                "events": dict(self._events),
                "recent_datagrams": [
                    {"sequence": sequence, "kind": kind, "length": length}
                    for sequence, kind, length in self._shapes
                ],
            }


def _line_socket(port):
    # The original client picks its handshake format from the destination port
    # for the line request too. read_test_ticket always uses the 168-byte form.
    if not 0 <= port <= 65535 or port % 4:
        raise ValueError("line port must be divisible by four")
    for _ in range(64):
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            udp.bind(("127.0.0.1", port))
            if udp.getsockname()[1] % 4 == 0:
                return udp
        except OSError:
            udp.close()
            raise
        udp.close()
    raise OSError("no compatible loopback line port was assigned")


@contextmanager
def listen_for_line(gateway_address, allocate_route, port, *, observations=None):
    server = GatewayLineServer(gateway_address, allocate_route, observations)
    with _line_socket(port) as udp:
        udp.settimeout(0.05)
        stop = Event()

        def send(frame, peer):
            udp.sendto(frame, peer)
            if observations is not None:
                observations.sent()

        def serve():
            while not stop.is_set():
                try:
                    data, peer = udp.recvfrom(4096)
                except TimeoutError:
                    pass
                else:
                    if observations is not None:
                        observations.received(data)
                    try:
                        frames = server.feed(data, peer)
                    except (ValueError, struct.error):
                        if observations is not None:
                            observations.event("MALFORMED_FRAME")
                        continue
                    for frame in frames:
                        send(frame, peer)
                for peer, frame in server.tick():
                    send(frame, peer)

        thread = Thread(target=serve, name="gateway-line-entry", daemon=True)
        thread.start()
        try:
            yield udp.getsockname()
        finally:
            stop.set()
            thread.join()


def read_test_ticket(address):
    """Acquire and decode a fresh line ticket over UDP for the packaged self-test."""
    private = secrets.randbits(256) | (1 << 255)
    public = wire.pad128(pow(wire.G, private, wire.P))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.settimeout(5)
        udp.connect(address)
        udp.send(wire.frame(b"\x01\x04" + struct.pack("<HH", 0, 128) + public + b"\x20" + secrets.token_bytes(32)))
        reply = udp.recv(4096)
        if len(reply) != 149 or reply[1] != 2 or reply[0] != wire.checksum(reply[1:]):
            raise ValueError("line challenge was not received")
        key = wire.pad128(pow(int.from_bytes(reply[21:], "big"), private, wire.P))
        udp.send(wire.proof_frame(key, 1))
        ack, probe = udp.recv(4096), udp.recv(4096)
        stream = WhStream(key)
        if len(ack) != 23 or ack[1] != 8 or ack[4] != 2 or stream.transform(probe[7:], decrypt=True) != wire.V30_PROBE:
            raise ValueError("line proof or version probe failed")
        udp.send(wire.data_frame(bytes(56), bytes(2), 0))
        udp.recv(4096)
        ticket = stream.transform(udp.recv(4096)[7:], decrypt=True)
    if len(ticket) != 16 or ticket[0] != 0x5D or ticket[15] != 0:
        raise ValueError("line ticket did not decode")
    port = struct.unpack_from("<H", ticket, 1)[0]
    token, client_id = struct.unpack_from("<II", ticket, 7)
    return {"address": (socket.inet_ntoa(ticket[3:7]), port), "token": token, "client_id": client_id}
