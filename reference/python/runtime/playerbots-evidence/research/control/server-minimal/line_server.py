"""A minimal 3100 line server: DH handshake, proof/ACK, probe, ticket.

Scope: enough of the line entry for a real client to be told which CLS to
connect to. It does not implement the CLS, accounts, characters or the world.
Every emitted byte layout is pinned by captures/line-*.log.

Usage (loopback only for now):
    python line_server.py --port 3100 --cls 127.0.0.1:15001
"""
import argparse
import os
import secrets
import socket
import struct
import time

import line_protocol as proto

STAGE_NEW = "NEW"
STAGE_CHALLENGED = "CHALLENGED"
STAGE_ACKED = "ACKED"
STAGE_TICKETED = "TICKETED"


class Peer:
    def __init__(self):
        self.stage = STAGE_NEW
        self.private = None
        self.public = None
        self.key = None
        self.slot = b"\0\0"
        self.ticket_due = None
        self.rebind_sent = False
        self.rebind_due = None
        self.probe_replies = 0
        self.sends = 0


class LineServer:
    """Headless 3100 line entry; feed() is pure I/O (bytes in, bytes out)."""

    def __init__(self, cls_endpoint, client_id=0x10000, *, clock=time.monotonic,
                 ack_payload=lambda: os.urandom(16), ticket_delay=1.0,
                 private=None, key=None, public=None, ack_counter=None, verbose=False):
        host, port = cls_endpoint.rsplit(":", 1)
        if not 0 < int(port) < 65536:
            raise ValueError("invalid CLS port")
        self.cls_host, self.cls_port = host, int(port)
        if not 0 < client_id < 1 << 32:
            raise ValueError("invalid client id")
        self.client_id = client_id
        self.clock = clock
        self.ack_payload = ack_payload
        self.ticket_delay = ticket_delay
        self.ack_counter = ack_counter
        self.verbose = verbose
        # Test-only overrides used by the captured-transcript replay.
        self._private = private
        self._key = key
        self._public = public
        self.peers = {}
        self.log = []
        # Downlink frames address the client's slot 0 on channel 0 -> 00 00.
        # (04 00 would decode as channel 4, which the Safe receiver rejects.)
        self._frame_slot = bytes(2)

    # -- internals ---------------------------------------------------------
    def _peer(self, address):
        if address not in self.peers:
            self.peers[address] = Peer()
        return self.peers[address]

    def _note(self, address, event):
        self.log.append({"t": self.clock(), "peer": address, "event": event})
        if self.verbose:
            print(f"[line] {address} {event}", flush=True)

    def _ticket(self, peer):
        plain = proto.ticket_plain(self.client_id, self.cls_host, self.cls_port)
        cipher = peer.tx.transform(plain)
        peer.stage = STAGE_TICKETED
        peer.ticket_due = None
        return proto.data_frame(cipher, self._frame_slot, 1)

    # -- protocol ----------------------------------------------------------
    def feed(self, raw, address):
        """Consume one datagram and return the frames to send back, in order."""
        if len(raw) < 2 or raw[0] != proto.checksum(raw[1:]):
            self._note(address, "DROP_BAD_CHECKSUM")
            return []
        kind = raw[1] & 0x0F
        if self.verbose:
            print(f"[line] {address} RECV {len(raw)}B {raw[:16].hex()}", flush=True)
        # After REBIND the client proves from a NEW UDP source port; the DH key
        # lives in the hello, not the socket, so adopt the waiting challenge.
        if kind == 8 and address not in self.peers:
            waiting = [key for key, peer in self.peers.items()
                       if peer.stage == STAGE_CHALLENGED and peer.rebind_sent]
            if len(waiting) == 1:
                self.peers[address] = self.peers.pop(waiting[0])
                self._note(address, f"REBIND_ADOPT from {waiting[0]}")
        peer = self._peer(address)
        out = []

        if kind == 1:                                   # DH hello, 168 bytes
            if peer.stage != STAGE_NEW and peer.stage != STAGE_CHALLENGED:
                # The client restarts the line handshake on the same socket when
                # the CLS step fails; treat it as a fresh session, not a duplicate.
                self._note(address, f"HELLO_RESTART from {peer.stage}")
                peer.__init__()
            length = struct.unpack_from("<H", raw, 5)[0]
            if length != 128 or len(raw) < 135:
                self._note(address, "DROP_HELLO_LENGTH")
                return []
            client_public = int.from_bytes(raw[7:135], "big")
            if not 1 < client_public < proto.P - 1:
                self._note(address, "DROP_HELLO_PUBLIC")
                return []
            private = self._private or (secrets.randbits(256) | (1 << 255))
            public = self._public or proto.pad128(pow(proto.G, private, proto.P))
            key = self._key or proto.pad128(pow(client_public, private, proto.P))
            if len(key) != 128:
                raise ValueError("128-byte key required")
            peer.private, peer.public, peer.key = private, public, key
            peer.tx = WhStream(key)
            peer.stage = STAGE_CHALLENGED
            peer.rebind_due = self.clock() + 2.0
            self._note(address, f"HELLO ext={len(raw) - 135}B")
            out.append(proto.reply(public))

        elif kind == 8 and len(raw) == 23 and raw[4] == 1:   # proof
            if peer.stage != STAGE_CHALLENGED:
                self._note(address, "DROP_PROOF_WITHOUT_CHALLENGE")
                return []
            counter = struct.unpack_from("<H", raw, 5)[0]
            if raw[7:] != proto.proof_digest(peer.key, counter):
                self._note(address, "DROP_PROOF_DIGEST")
                return []
            peer.slot = raw[2:4]
            clock_ms = self.ack_counter if self.ack_counter is not None else int(time.time() * 1000) & 0xFFFF
            out.append(proto.proof_ack(peer.slot, clock_ms, self.ack_payload()))
            cipher = peer.tx.transform(proto.V30_PROBE)
            out.append(proto.data_frame(cipher, self._frame_slot, 0))
            peer.stage = STAGE_ACKED
            peer.ticket_due = self.clock() + self.ticket_delay
            self._note(address, f"PROOF counter={counter}")

        elif kind == 7:                                 # heartbeat
            out.append(proto.heartbeat_echo(raw))
            out.append(proto.heartbeat_probe(raw))

        elif kind == 6:                                 # uplink data
            out.append(proto.data_ack(raw))
            if peer.stage == STAGE_ACKED:
                out.append(self._ticket(peer))
                self._note(address, "TICKET_ON_FIRST_DATA")

        elif kind == 4:                                 # type-4 exchange
            out.append(proto.type4_reply())

        elif kind == 0:                                 # probe reply
            peer.probe_replies += 1
            self._note(address, f"PROBE_REPLY {peer.probe_replies}")
            if peer.probe_replies >= 3 and not peer.rebind_sent:
                peer.rebind_sent = True
                out.append(proto.rebind_frame())
                self._note(address, "REBIND_SENT")

        else:
            self._note(address, f"IGNORE_TYPE_{kind}")

        peer.sends += len(out)
        if self.verbose:
            for frame in out:
                print(f"[line] {address} SEND {len(frame)}B {frame[:16].hex()}", flush=True)
        return out

    def tick(self):
        """Send a ticket to peers that never sent an uplink frame."""
        now = self.clock()
        out = []
        for address, peer in self.peers.items():
            if (peer.stage == STAGE_CHALLENGED and not peer.rebind_sent
                    and peer.rebind_due is not None and now >= peer.rebind_due):
                peer.rebind_sent = True
                out.append((address, proto.rebind_frame()))
                peer.sends += 1
                self._note(address, "REBIND_ON_TIMEOUT")
            if peer.stage == STAGE_ACKED and peer.ticket_due is not None and now >= peer.ticket_due:
                out.append((address, self._ticket(peer)))
                peer.sends += 1
                self._note(address, "TICKET_ON_TIMEOUT")
        return out


class WhStream:
    """XOR feedback stream, 0x6ac480/0x6ac660; same state machine as the client."""

    def __init__(self, key, feedback=None, offset=0, packets=0):
        if not key or len(key) % 8:
            raise ValueError("key must contain whole 8-byte blocks")
        self.key = bytes(key)
        self.feedback = bytearray(feedback or bytes(8))
        self.offset = offset
        self.packets = packets

    def transform(self, data, decrypt=False):
        if len(data) % 8:
            raise ValueError("packet length must be a multiple of eight")
        out = bytearray(len(data))
        for start in range(0, len(data), 8):
            running = 0
            for i in range(8):
                current = data[start + i]
                out[start + i] = (current ^ self.feedback[i] ^ self.key[self.offset + i] ^ running)
                running = current if decrypt else out[start + i]
            self.feedback[:] = data[start:start + 8] if decrypt else out[start:start + 8]
            self.offset = (self.offset + 8) % len(self.key)
        self.packets += 1
        for i in range(8):
            self.feedback[i] ^= (self.packets >> (8 if i & 1 else 0)) & 255
        return bytes(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3100)
    parser.add_argument("--cls", default="127.0.0.1:15001")
    parser.add_argument("--client-id", type=lambda text: int(text, 0), default=0x10000)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    server = LineServer(args.cls, args.client_id, verbose=args.verbose)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.bind((args.host, args.port))
        udp.settimeout(0.25)
        print(f"line server on {args.host}:{args.port} -> CLS {args.cls}", flush=True)
        while True:
            try:
                raw, address = udp.recvfrom(4096)
            except socket.timeout:
                for address, frame in server.tick():
                    udp.sendto(frame, address)
                continue
            for frame in server.feed(raw, address):
                udp.sendto(frame, address)


if __name__ == "__main__":
    main()
