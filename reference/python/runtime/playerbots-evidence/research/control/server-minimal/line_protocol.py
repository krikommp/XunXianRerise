"""Frame codec for a minimal 3100 line server.

Every byte layout here comes from a captured real-client session
(captures/line-*.log, verified by verify_line_session.py) or from the pinned
client-side encoders in phase2/combat. Nothing is guessed silently: the tests
in test_line_server.py replay the capture byte for byte.

Pure functions only; no sockets and no session state.
"""
import hashlib
import struct

# main.builtinGroup 0x69f700, constant at VA 0x738132 (same group the client uses).
P = int(
    "da9a18547ff03b385cc16508c173a7ef4eb61cb40ef8fef3b31f145051676166b"
    "cdc3fe6b799fc394d08c26385f9413f896e09117e46209d6923602683cea1009"
    "24a6ee695281775c619daa94ea8cb3691b4275b0183f1d39639ebc92995fe645"
    "d6c1bc28d409e585549bbd2c5dcdd6c208b04eadd8b7a6d997f72cbad88390f", 16)
G = 2

EXCHANGE_MAX_CLIENTS = 0x7FFFFFFF
EXCHANGE_TIMER_MS = 100000
EXCHANGE_TIMER_MS2 = 100000
PUBLIC_BYTES = 128

# The 72-byte probe the line sends right after the proof ACK. Captured twice,
# byte-identical: opcode 0x5b, "3.5.20", a build tag, then zero padding.
V30_PROBE = (b"\x5b\x06" + b"3.5.20" + bytes(26) + b"\x42" + bytes(5)
             + b"BO2 CAAFS2" + bytes(22))
assert len(V30_PROBE) == 72


def checksum(data):
    """main.init.0 0x684120 / frameChecksum 0x684160 (pinned ELF64)."""
    value = 0
    for offset in range(0, len(data), 4):
        value ^= int.from_bytes(data[offset:offset + 4].ljust(4, b"\0"), "little")
    table = value & 255
    for _ in range(8):
        table = (table >> 1) ^ (0xEDB88320 if table & 1 else 0)
    value ^= table
    return (value ^ (value >> 8) ^ (value >> 16) ^ (value >> 24)) & 255


def frame(body):
    return bytes([checksum(body)]) + body


def _slot(value):
    if isinstance(value, int):
        value = bytes([((value & 31) << 3) | 4, value >> 5])
    if len(value) != 2:
        raise ValueError("slot must be two bytes")
    return value


def pad128(value):
    if not 0 <= value < (1 << 1024):
        raise ValueError("value does not fit the pinned group width")
    return value.to_bytes(128, "big")


def reply(server_public):
    """149-byte exchange answer: checksum|02|4x00|02|max|timer|timer|len|public."""
    if len(server_public) != PUBLIC_BYTES:
        raise ValueError("128-byte server public required")
    body = (b"\x02" + bytes(4) + b"\x02"
            + struct.pack("<IIIH", EXCHANGE_MAX_CLIENTS, EXCHANGE_TIMER_MS,
                          EXCHANGE_TIMER_MS2, PUBLIC_BYTES)
            + server_public)
    out = frame(body)
    assert len(out) == 149
    return out


def proof_digest(key, counter):
    """Client proof: md5(LE32(counter) + md5(K)), native verifier 0x805fb40."""
    if len(key) != 128 or not 0 <= counter <= 0xFFFF:
        raise ValueError("invalid proof input")
    return hashlib.md5(struct.pack("<I", counter) + hashlib.md5(key).digest()).digest()


def proof_frame(key, counter, slot=b"\0\0"):
    return frame(b"\x08" + _slot(slot) + b"\x01" + struct.pack("<H", counter)
                 + proof_digest(key, counter))


def proof_ack(slot, counter, payload):
    """23-byte ACK: the request's slot bytes, exchange tag 2, clock, 16 opaque bytes."""
    if len(payload) != 16:
        raise ValueError("16-byte ACK payload required")
    out = frame(b"\x08" + _slot(slot) + b"\x02" + struct.pack("<H", counter & 0xFFFF) + payload)
    assert len(out) == 23
    return out


def packed_slot(slot, flags=4):
    if not 0 <= slot <= 8191:
        raise ValueError("slot range")
    return bytes([((slot & 31) << 3) | flags, slot >> 5])


def data_frame(ciphertext, slot_bytes, sequence):
    """type-6 envelope: type|slot(2)|sequence(2)|flag(1)|data.

    Slot bytes are echoed from the peer's own frame: both captured sessions use
    00 00, while the bot encoder writes 04 00 for "slot 0, flags 4". Until the
    CLS stage shows which one the client accepts, the server mirrors what the
    real client actually sent.
    """
    if len(ciphertext) % 8:
        raise ValueError("ciphertext must be block aligned")
    return frame(b"\x86" + _slot(slot_bytes) + struct.pack("<H", sequence)
                 + b"\x00" + ciphertext)


def ticket_plain(client_id, ip, port):
    """0x5d ticket: tag|port LE16|ipv4|token|client id|zero (16 bytes)."""
    if not 0 < client_id < 1 << 32 or not 0 < port < 1 << 16:
        raise ValueError("invalid ticket fields")
    raw = ip.encode("ascii").split(b".")
    if len(raw) != 4:
        raise ValueError("dotted quad required")
    out = bytes([0x5D]) + struct.pack("<H", port) + bytes(int(x) for x in raw)
    out += struct.pack("<II", 0, client_id) + b"\x00"
    assert len(out) == 16
    return out


def heartbeat_echo(raw):
    """13-byte type-0xe7 heartbeat: echo verbatim."""
    if len(raw) != 13 or raw[1] & 0x0F != 7:
        raise ValueError("not a 13-byte heartbeat")
    return raw


def heartbeat_probe(raw):
    """13-byte type-0 probe: the heartbeat body with the reply tag set to 1."""
    if len(raw) != 13:
        raise ValueError("not a 13-byte heartbeat")
    body = bytearray(raw[1:])
    body[0] = 0x00
    body[1] = 0x01
    return frame(bytes(body))


# The line sends this 13-byte type-8 control after the probe round; the client
# answers with its proof only after seeing it (captured at 11:59:13, 2s after hello).
REBIND = None


def rebind_frame():
    return frame(b"\x08" + bytes(11))


def data_ack(raw):
    """10-byte type-5 ACK for an uplink type-6 frame."""
    if len(raw) < 4 or raw[1] & 0x0F != 6:
        raise ValueError("not an uplink data frame")
    return frame(b"\x85" + raw[2:4] + b"\x01\x01\x00\x01\x00\x00")


def type4_reply():
    return frame(b"\x84" + bytes(6))
