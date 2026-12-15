"""Pure-stdlib Xunxian native UDP transport, DH/QuickCrypt cipher, Safe channels, NOOP, and GMS/World codecs."""

from dataclasses import dataclass
import hashlib
import math
import re
import secrets
import struct


# Native XCLS2 Diffie-Hellman modulus (1024-bit, g=2) from xxsrv/XCLS2 rodata.
DH_P_HEX = (
    "da9a18547ff03b385cc16508c173a7ef4eb61cb40ef8fef3b31f145051676166b"
    "cdc3fe6b799fc394d08c26385f9413f896e09117e46209d6923602683cea1009"
    "24a6ee695281775c619daa94ea8cb3691b4275b0183f1d39639ebc92995fe645"
    "d6c1bc28d409e585549bbd2c5dcdd6c208b04eadd8b7a6d997f72cbad88390f"
)
DH_P = int(DH_P_HEX, 16)
DH_G = 2
MAX_FRAGMENT_PAYLOAD = 1017
DEFAULT_MAX_MESSAGE = 1 << 20

FRAME_HELLO = 1
FRAME_CHALLENGE = 2
FRAME_REJECT = 3
FRAME_CLOSE = 4
FRAME_ACK5 = 5
FRAME_DATA = 6
FRAME_NOOP = 7
FRAME_PROOF = 8


class WireError(ValueError):
    """Raised when a native datagram, cipher state, or wire payload violates protocol bounds."""


def frame_checksum(data: bytes) -> int:
    """Compute native XCLS2 1-byte folded XOR + 8-bit 0xEDB88320 frame checksum."""
    value = 0
    for offset in range(0, len(data), 4):
        value ^= int.from_bytes(data[offset : offset + 4].ljust(4, b"\0"), "little")
    table_value = value & 0xFF
    for _ in range(8):
        table_value = (table_value >> 1) ^ (0xEDB88320 if table_value & 1 else 0)
    value ^= table_value
    return (value ^ (value >> 8) ^ (value >> 16) ^ (value >> 24)) & 0xFF


def pack_header(kind: int, peer_slot: int, channel: int = 0) -> bytes:
    """Pack the 3-byte native frame header (kind nibble, packed slot/channel)."""
    if not (0 <= kind <= 255 and 0 <= peer_slot < 8192 and 0 <= channel < 8):
        raise WireError("header kind/slot/channel out of range")
    return bytes([kind, ((peer_slot & 31) << 3) | channel, peer_slot >> 5])


def seal_frame(body: bytes) -> bytes:
    """Prepend the 1-byte native frame checksum to an encoded frame body."""
    if len(body) < 3:
        raise WireError("frame body shorter than native 3-byte header")
    return bytes([frame_checksum(body)]) + body


def open_frame(raw: bytes) -> tuple[int, int, int]:
    """Validate checksum and unpack (kind_low_nibble, slot, channel) from a frame."""
    if len(raw) < 4 or raw[0] != frame_checksum(raw[1:]):
        raise WireError("bad frame length or checksum")
    return raw[1] & 0x0F, (raw[2] >> 3) | (raw[3] << 5), raw[2] & 0x07


def _encode_reason_control(kind: int, peer_slot: int, reason: int) -> bytes:
    if type(reason) is not int or not 0 <= reason <= 0xFFFFFFFF:
        raise WireError("control reason must be uint32")
    return seal_frame(pack_header(kind, peer_slot) + struct.pack("<I", reason))


def _decode_reason_control(raw: bytes, expected_kind: int) -> tuple[int, int]:
    if len(raw) != 8:
        raise WireError(f"expected 8-byte control frame type {expected_kind}")
    kind, slot, channel = open_frame(raw)
    if kind != expected_kind or channel != 0:
        raise WireError(f"unexpected control frame type {kind}/channel {channel}")
    return slot, struct.unpack_from("<I", raw, 4)[0]


def encode_reject(peer_slot: int, reason: int) -> bytes:
    """Encode an 8-byte type-3 REJECT control frame."""
    return _encode_reason_control(FRAME_REJECT, peer_slot, reason)


def decode_reject(raw: bytes) -> tuple[int, int]:
    """Decode an 8-byte type-3 REJECT control frame into (slot, reason)."""
    return _decode_reason_control(raw, FRAME_REJECT)


def encode_close(peer_slot: int, reason: int) -> bytes:
    """Encode an 8-byte type-4 CLOSE control frame."""
    return _encode_reason_control(FRAME_CLOSE, peer_slot, reason)


def decode_close(raw: bytes) -> tuple[int, int]:
    """Decode an 8-byte type-4 CLOSE control frame into (slot, reason)."""
    return _decode_reason_control(raw, FRAME_CLOSE)


def encode_vn1(value: int) -> bytes:
    """Encode non-negative integer <= 32767 using 1-bit length-tag VN1."""
    if type(value) is not int or not 0 <= value <= 32767:
        raise WireError("VN1 value out of range [0, 32767]")
    return ((value << 1) | (1 if value > 127 else 0)).to_bytes(1 if value <= 127 else 2, "little")


def decode_vn1(raw: bytes, offset: int = 0) -> tuple[int, int]:
    """Decode VN1 value from raw[offset:], returning (value, next_offset)."""
    if offset < 0 or offset >= len(raw):
        raise WireError("truncated VN1")
    size = 1 + (raw[offset] & 1)
    if offset + size > len(raw):
        raise WireError("truncated VN1")
    value = int.from_bytes(raw[offset : offset + size], "little") >> 1
    return value, offset + size


def encode_vn2(value: int) -> bytes:
    """Encode non-negative integer < 2^30 using 2-bit length-tag VN2."""
    if type(value) is not int or not 0 <= value <= 0x3FFFFFFF:
        raise WireError("VN2 value out of range")
    size = next(n for n in range(1, 5) if value < (1 << (8 * n - 2)))
    return ((value << 2) | (size - 1)).to_bytes(size, "little")


def decode_vn2(raw: bytes, offset: int = 0) -> tuple[int, int]:
    """Decode canonical VN2 value from raw[offset:], returning (value, next_offset)."""
    if offset < 0 or offset >= len(raw):
        raise WireError("truncated VN2")
    size = (raw[offset] & 3) + 1
    if offset + size > len(raw):
        raise WireError("truncated VN2")
    value = int.from_bytes(raw[offset : offset + size], "little") >> 2
    if encode_vn2(value) != raw[offset : offset + size]:
        raise WireError("noncanonical VN2")
    return value, offset + size


def pack_messages(messages: list[bytes] | tuple[bytes, ...]) -> bytes:
    """Pack multiple non-empty payloads with VN2 length prefixes (DATA meta bit 2)."""
    if not messages:
        raise WireError("cannot pack empty message list")
    out = bytearray()
    for msg in messages:
        data = bytes(msg)
        if not data:
            raise WireError("packed sub-message must be non-empty")
        out += encode_vn2(len(data))
        out += data
    return bytes(out)


def unpack_messages(raw: bytes) -> list[bytes]:
    """Unpack a VN2-length-prefixed multi-message buffer."""
    result: list[bytes] = []
    pos = 0
    while pos < len(raw):
        length, pos = decode_vn2(raw, pos)
        if length == 0 or pos + length > len(raw):
            raise WireError("invalid or truncated packed message boundary")
        result.append(raw[pos : pos + length])
        pos += length
    return result


def pad128(value: int) -> bytes:
    """Encode an integer into 128-byte big-endian DH wire form."""
    if not 0 <= value < (1 << 1024):
        raise WireError("value does not fit 128-byte DH field")
    return value.to_bytes(128, "big")


def generate_dh_keypair() -> tuple[int, bytes]:
    """Generate a random 1024-bit DH private exponent and 128-byte big-endian public key."""
    priv = secrets.randbelow(DH_P - 3) + 2
    pub = pad128(pow(DH_G, priv, DH_P))
    return priv, pub


def derive_shared_key(priv: int, peer_pub: bytes) -> bytes:
    """Validate peer 128-byte public value and derive the 128-byte big-endian DH shared key."""
    if len(peer_pub) != 128:
        raise WireError("DH peer public key must be 128 bytes")
    pub_int = int.from_bytes(peer_pub, "big")
    if not (1 < pub_int < DH_P - 1):
        raise WireError("degenerate or out-of-range DH peer public key")
    return pad128(pow(pub_int, priv, DH_P))


def encode_hello(client_pub128: bytes, client_id: int, route_password: int) -> bytes:
    """Encode the 144-byte XCLS2 type-1 HELLO frame with 8-byte clientID + routePassword."""
    if len(client_pub128) != 128:
        raise WireError("HELLO requires 128-byte client DH public key")
    if not (0 <= client_id <= 0xFFFFFFFF and 0 <= route_password <= 0xFFFFFFFF):
        raise WireError("client_id/route_password must fit uint32")
    body = (
        b"\x01\x04\x00\x00\x80\x00"
        + bytes(client_pub128)
        + b"\x08"
        + struct.pack("<II", client_id, route_password)
    )
    return seal_frame(body)


def decode_hello(raw: bytes) -> dict:
    """Decode and validate a 144-byte XCLS2 type-1 HELLO frame."""
    if len(raw) != 144:
        raise WireError("HELLO must be exactly 144 bytes")
    kind, _slot, _ch = open_frame(raw)
    if kind != FRAME_HELLO:
        raise WireError("not a type-1 HELLO frame")
    if raw[1] not in (0x01, 0x81) or raw[2:7] != b"\x04\x00\x00\x80\x00" or raw[135] != 8:
        raise WireError("HELLO exchange metadata mismatch")
    client_pub128 = raw[7:135]
    if int.from_bytes(client_pub128, "big") <= 1:
        raise WireError("degenerate HELLO public key")
    client_id, route_password = struct.unpack_from("<II", raw, 136)
    return {
        "client_pub128": client_pub128,
        "client_id": client_id,
        "route_password": route_password,
    }


def encode_challenge(
    server_pub128: bytes,
    server_slot: int = 0,
    *,
    noop_interval_ms: int = 0x7FFFFFFF,
    drop_timeout_ms: int = 100000,
    address_window_ms: int = 100000,
) -> bytes:
    """Encode the 149-byte type-2 CHALLENGE frame matching native server timers and DH public key."""
    if len(server_pub128) != 128:
        raise WireError("CHALLENGE requires 128-byte server DH public key")
    if not 0 <= server_slot < 8192:
        raise WireError("CHALLENGE server slot out of range")
    for name, val in (
        ("noop_interval_ms", noop_interval_ms),
        ("drop_timeout_ms", drop_timeout_ms),
        ("address_window_ms", address_window_ms),
    ):
        if type(val) is not int or not 0 < val < 0x80000000:
            raise WireError(f"{name} must be positive signed-int32")
    body = (
        pack_header(FRAME_CHALLENGE, 0, 0)
        + struct.pack("<HB", server_slot, 2)
        + struct.pack("<IIIH", noop_interval_ms, drop_timeout_ms, address_window_ms, 128)
        + bytes(server_pub128)
    )
    return seal_frame(body)


def decode_challenge(raw: bytes) -> dict:
    """Decode and validate a 149-byte type-2 CHALLENGE frame."""
    if len(raw) != 149:
        raise WireError("CHALLENGE must be exactly 149 bytes")
    kind, peer_slot, channel = open_frame(raw)
    server_slot = struct.unpack_from("<H", raw, 4)[0]
    if kind != FRAME_CHALLENGE or peer_slot != 0 or channel != 0 or raw[6] != 2 or server_slot >= 8192:
        raise WireError("CHALLENGE header mismatch")
    noop_ms, drop_ms, addr_ms, pub_len = struct.unpack_from("<IIIH", raw, 7)
    if pub_len != 128 or not all(0 < t < 0x80000000 for t in (noop_ms, drop_ms, addr_ms)):
        raise WireError("CHALLENGE timers or key length mismatch")
    server_pub128 = raw[21:149]
    if int.from_bytes(server_pub128, "big") <= 1:
        raise WireError("degenerate CHALLENGE public key")
    return {
        "server_slot": server_slot,
        "noop_interval_ms": noop_ms,
        "drop_timeout_ms": drop_ms,
        "address_window_ms": addr_ms,
        "server_pub128": server_pub128,
    }


def compute_proof_digest(shared_key: bytes, counter: int) -> bytes:
    """Compute MD5(LE32(counter) + MD5(shared_key)) as required by native XCLS2 type-8 PROOF."""
    if len(shared_key) != 128 or not 0 <= counter <= 0xFFFF:
        raise WireError("invalid shared_key length or uint16 proof counter")
    inner = hashlib.md5(shared_key).digest()
    return hashlib.md5(struct.pack("<I", counter) + inner).digest()


def encode_proof(shared_key: bytes, counter: int, peer_slot: int = 0) -> bytes:
    """Encode the 23-byte client-to-server type-8 DH PROOF frame."""
    digest = compute_proof_digest(shared_key, counter)
    body = pack_header(FRAME_PROOF, peer_slot, 4) + b"\x01" + struct.pack("<H", counter) + digest
    return seal_frame(body)


def decode_proof(raw: bytes) -> dict:
    """Decode a 23-byte client type-8 PROOF frame without verifying the shared key."""
    if len(raw) != 23:
        raise WireError("PROOF must be exactly 23 bytes")
    kind, peer_slot, channel = open_frame(raw)
    if kind != FRAME_PROOF or channel != 4 or raw[4] != 1:
        raise WireError("not a client type-8 PROOF frame")
    counter = struct.unpack_from("<H", raw, 5)[0]
    return {"peer_slot": peer_slot, "counter": counter, "digest": raw[7:23]}


def verify_proof(raw: bytes, shared_key: bytes) -> dict:
    """Verify a client type-8 PROOF frame against the derived 128-byte DH shared key."""
    info = decode_proof(raw)
    expected = compute_proof_digest(shared_key, info["counter"])
    if not secrets.compare_digest(info["digest"], expected):
        raise WireError("DH PROOF digest mismatch")
    return info


def encode_proof_ack(counter: int, peer_slot: int = 0, nonce: bytes | None = None) -> bytes:
    """Encode the 23-byte server-to-client type-8 PROOF ACK frame (subtype 2)."""
    if not 0 <= counter <= 0xFFFF:
        raise WireError("PROOF ACK counter must fit uint16")
    payload = secrets.token_bytes(16) if nonce is None else bytes(nonce)
    if len(payload) != 16:
        raise WireError("PROOF ACK nonce must be 16 bytes")
    body = pack_header(FRAME_PROOF, peer_slot, 0) + b"\x02" + struct.pack("<H", counter) + payload
    return seal_frame(body)


def decode_proof_ack(raw: bytes) -> dict:
    """Decode a 23-byte server type-8 PROOF ACK frame (subtype 2)."""
    if len(raw) != 23:
        raise WireError("PROOF ACK must be exactly 23 bytes")
    kind, peer_slot, channel = open_frame(raw)
    if kind != FRAME_PROOF or channel != 0 or raw[4] != 2:
        raise WireError("not a server type-8 PROOF ACK frame")
    return {
        "peer_slot": peer_slot,
        "counter": struct.unpack_from("<H", raw, 5)[0],
        "nonce": raw[7:23],
    }


def _permute_quickcrypt_tail(tail: bytearray) -> None:
    parity = (tail[0] + tail[-1]) & 1
    for left in range(len(tail) // 2):
        right = len(tail) - 1 - left
        if (tail[left] + tail[right]) & 1 == parity:
            tail[left], tail[right] = tail[right], tail[left]


class NativeQuickCrypt:
    """Bit-exact XCLS2/GMS/World QuickCrypt stream cipher (encrypt_block 0x8098c20)."""

    def __init__(self, key: bytes, feedback: bytes = b"\0" * 8, offset: int = 0, packets: int = 0):
        if len(key) < 8 or len(key) % 8 or len(feedback) != 8:
            raise WireError("QuickCrypt key must be a non-empty multiple of 8 bytes")
        if offset < 0 or offset >= len(key) or offset % 8 or not 0 <= packets <= 0xFFFF:
            raise WireError("invalid QuickCrypt state")
        self.key = bytes(key)
        self.feedback = bytearray(feedback)
        self.offset = offset
        self.packets = packets

    def transform(self, data: bytes, decrypt: bool = False) -> bytes:
        """Encrypt or decrypt one datagram payload and advance the per-direction packet state."""
        src = bytes(data)
        output = bytearray(len(src))
        blocks = len(src) & ~7
        for start in range(0, blocks, 8):
            running = 0
            for i in range(8):
                current = src[start + i]
                out = current ^ self.feedback[i] ^ self.key[self.offset + i] ^ running
                output[start + i] = out
                running = current if decrypt else out
            self.feedback[:] = src[start : start + 8] if decrypt else output[start : start + 8]
            self.offset = (self.offset + 8) % len(self.key)
        tail = len(src) & 7
        if tail:
            tail_source = bytearray(src[blocks:])
            if decrypt:
                _permute_quickcrypt_tail(tail_source)
            tail_output = bytearray(tail)
            running = 0
            for index, value in enumerate(tail_source):
                tail_output[index] = value ^ self.feedback[index] ^ self.key[index] ^ running
                running = value if decrypt else tail_output[index]
            if not decrypt:
                _permute_quickcrypt_tail(tail_output)
            self.feedback[:tail] = src[blocks:] if decrypt else tail_output
            output[blocks:] = tail_output
        self.packets = (self.packets + 1) & 0xFFFF
        low, high = self.packets & 0xFF, self.packets >> 8
        for i in range(8):
            self.feedback[i] ^= high if (i & 1) else low
        return bytes(output)

    def snapshot(self) -> dict:
        return {
            "key_hex": self.key.hex(),
            "feedback_hex": self.feedback.hex(),
            "offset": self.offset,
            "packets": self.packets,
        }

    @classmethod
    def restore(cls, state: dict) -> "NativeQuickCrypt":
        return cls(
            bytes.fromhex(state["key_hex"]),
            bytes.fromhex(state["feedback_hex"]),
            state["offset"],
            state["packets"],
        )


def seq_distance(value: int, base: int) -> int:
    """Modulo-65536 forward sequence distance."""
    return (value - base) & 0xFFFF


@dataclass(frozen=True)
class SafeAck:
    decoded_next: int
    consumed_next: int
    runs: tuple[int, ...] = ()

    def validate(self) -> None:
        if not (0 <= self.decoded_next < 65536 and 0 <= self.consumed_next < 65536):
            raise WireError("ACK sequence out of uint16 range")
        if seq_distance(self.decoded_next, self.consumed_next) >= 32768:
            raise WireError("ACK decoded_next/consumed_next reversed or ambiguous")
        if len(self.runs) % 2 or any(type(n) is not int or not 1 <= n <= 32767 for n in self.runs):
            raise WireError("ACK runs must alternate missing/present and end with present run")
        if sum(self.runs) >= 32768:
            raise WireError("ACK run span exceeds half sequence window")


def encode_ack5(peer_slot: int, channels: dict[int, SafeAck]) -> bytes:
    """Encode a type-5 ACK5 frame covering one or both Safe channels (0/1)."""
    if not channels or any(ch not in (0, 1) for ch in channels):
        raise WireError("ACK5 only supports Safe channels 0/1")
    body = bytearray(pack_header(FRAME_ACK5, peer_slot))
    body.append(sum(1 << ch for ch in channels))
    for ch in sorted(channels):
        ack = channels[ch]
        ack.validate()
        body += struct.pack("<HH", ack.decoded_next, ack.consumed_next)
        for run in ack.runs:
            body += encode_vn1(run)
        body += b"\x00"
    return seal_frame(bytes(body))


def decode_ack5(raw: bytes) -> tuple[int, dict[int, SafeAck]]:
    """Decode a type-5 ACK5 frame into (slot, {channel: SafeAck})."""
    kind, slot, _ch = open_frame(raw)
    if kind != FRAME_ACK5 or len(raw) < 5 or not raw[4] or (raw[4] & ~3):
        raise WireError("not a supported Safe ACK5 frame")
    pos = 5
    records: dict[int, SafeAck] = {}
    for ch in range(2):
        if not (raw[4] & (1 << ch)):
            continue
        if pos + 4 > len(raw):
            raise WireError("truncated ACK5 channel boundaries")
        decoded, consumed = struct.unpack_from("<HH", raw, pos)
        pos += 4
        runs: list[int] = []
        while True:
            value, pos = decode_vn1(raw, pos)
            if not value:
                break
            runs.append(value)
            if len(runs) > 32766:
                raise WireError("too many ACK5 runs")
        ack = SafeAck(decoded, consumed, tuple(runs))
        ack.validate()
        records[ch] = ack
    if pos != len(raw):
        raise WireError("trailing bytes in ACK5 frame")
    return slot, records


class SafeReceiver:
    """Native Safe channel 0/1 receiver: buffers out-of-order frames without advancing cipher."""

    def __init__(self, channel: int, local_slot: int = 0, window: int = 1024, max_message: int = DEFAULT_MAX_MESSAGE):
        if channel not in (0, 1) or not 1 <= window < 32768 or max_message < 1:
            raise WireError("invalid SafeReceiver parameters")
        self.channel = channel
        self.local_slot = local_slot
        self.window = window
        self.max_message = max_message
        self.next_sequence = 0
        self.consumed_sequence = 0
        self.pending: dict[int, tuple[int, bytes]] = {}
        self.fragment: bytearray | None = None
        self.fragment_packed = False
        self.ack_needed = False

    def feed(self, raw: bytes, decrypt) -> list[bytes]:
        """Process one DATA datagram; only decrypts strictly in-order new sequences."""
        kind, slot, channel = open_frame(raw)
        if kind != FRAME_DATA or slot != self.local_slot or channel != self.channel or len(raw) <= 7:
            raise WireError("unexpected DATA direction/slot/channel")
        seq = struct.unpack_from("<H", raw, 4)[0]
        delta = seq_distance(seq, self.next_sequence)
        if delta >= 32768:
            self.ack_needed = True
            return []
        if delta >= self.window:
            raise WireError("DATA beyond receive window")
        item = (raw[6], bytes(raw[7:]))
        if seq in self.pending:
            if self.pending[seq] != item:
                raise WireError("conflicting duplicate DATA for buffered sequence")
            self.ack_needed = True
            return []
        self.pending[seq] = item
        self.ack_needed = True
        messages: list[bytes] = []
        while self.next_sequence in self.pending:
            meta, ciphertext = self.pending.pop(self.next_sequence)
            if (meta & ~7) or (meta & 3) == 3:
                raise WireError("unsupported DATA metadata flags")
            plaintext = decrypt(ciphertext)
            self.next_sequence = (self.next_sequence + 1) & 0xFFFF
            fragment, packed = meta & 3, bool(meta & 4)
            if fragment == 1:
                if self.fragment is not None:
                    raise WireError("nested fragment start")
                self.fragment = bytearray(plaintext)
                self.fragment_packed = packed
                if len(self.fragment) > self.max_message:
                    raise WireError("assembled message exceeds max_message")
                continue
            if self.fragment is not None:
                if packed != self.fragment_packed:
                    raise WireError("fragment packed-bit mismatch")
                self.fragment.extend(plaintext)
                if len(self.fragment) > self.max_message:
                    raise WireError("assembled message exceeds max_message")
                if fragment != 2:
                    continue
                plaintext = bytes(self.fragment)
                packed = self.fragment_packed
                self.fragment = None
            elif fragment == 2:
                raise WireError("fragment end without start")
            if len(plaintext) > self.max_message:
                raise WireError("message exceeds max_message")
            self.consumed_sequence = self.next_sequence
            messages.extend(unpack_messages(plaintext) if packed else [plaintext])
        return messages

    def build_ack(self) -> SafeAck:
        """Compute current SafeAck reflecting contiguous decoded/consumed boundaries and gaps."""
        runs: list[int] = []
        if self.pending:
            max_delta = max(seq_distance(seq, self.next_sequence) for seq in self.pending)
            idx = 0
            expect_missing = True
            while idx <= max_delta:
                run_len = 0
                while idx <= max_delta and (((self.next_sequence + idx) & 0xFFFF) in self.pending) != expect_missing:
                    run_len += 1
                    idx += 1
                runs.append(run_len)
                expect_missing = not expect_missing
            if len(runs) % 2:
                runs.pop()
        return SafeAck(self.next_sequence, self.consumed_sequence, tuple(runs))


class SafeSender:
    """Native Safe channel 0/1 sender: encrypts once, fragments to 1017B, caches sealed datagrams."""

    def __init__(self, peer_slot: int, channel: int = 0, window: int = 1024):
        if channel not in (0, 1) or not 1 <= window < 32768:
            raise WireError("invalid SafeSender channel/window")
        self.peer_slot = peer_slot
        self.channel = channel
        self.window = window
        self.base = 0
        self.next_sequence = 0
        self.pending: dict[int, bytes] = {}
        self.acknowledged: set[int] = set()

    def queue(self, plaintext: bytes, encrypt, *, packed: bool = False) -> tuple[bytes, ...]:
        """Fragment plaintext if >1017B, encrypt each datagram once, and cache sealed bytes."""
        data = bytes(plaintext)
        if not data:
            raise WireError("empty application payload")
        count = (len(data) + MAX_FRAGMENT_PAYLOAD - 1) // MAX_FRAGMENT_PAYLOAD
        if count + seq_distance(self.next_sequence, self.base) > self.window:
            raise WireError("send window full")
        result: list[bytes] = []
        for index in range(count):
            chunk = data[index * MAX_FRAGMENT_PAYLOAD : (index + 1) * MAX_FRAGMENT_PAYLOAD]
            ciphertext = encrypt(chunk)
            if len(ciphertext) != len(chunk):
                raise WireError("stream cipher changed payload length")
            fragment = 0 if count == 1 else (1 if index == 0 else 2 if index == count - 1 else 0)
            meta = fragment | (4 if packed else 0)
            seq = self.next_sequence
            body = pack_header(FRAME_DATA, self.peer_slot, self.channel) + struct.pack("<HB", seq, meta)
            raw = seal_frame(body + ciphertext)
            self.pending[seq] = raw
            self.next_sequence = (seq + 1) & 0xFFFF
            result.append(raw)
        return tuple(result)

    def queue_messages(self, messages: list[bytes] | tuple[bytes, ...], encrypt) -> tuple[bytes, ...]:
        """Send one message directly or pack multiple messages with VN2 lengths."""
        if len(messages) == 1:
            return self.queue(messages[0], encrypt, packed=False)
        return self.queue(pack_messages(messages), encrypt, packed=True)

    def retry_bytes(self, sequence: int) -> bytes:
        """Return previously encrypted datagram for retransmission without calling cipher."""
        if sequence in self.acknowledged or sequence not in self.pending:
            raise WireError("sequence is not an unacknowledged pending datagram")
        return self.pending[sequence]

    def unacked_datagrams(self) -> list[tuple[int, bytes]]:
        """Return pending unacknowledged (seq, raw_datagram) ordered from base."""
        return [
            (seq, self.pending[seq])
            for seq in sorted(self.pending, key=lambda s: seq_distance(s, self.base))
            if seq not in self.acknowledged
        ]

    def apply_ack(self, ack: SafeAck) -> int:
        """Update acknowledged/retired pending datagrams from peer SafeAck."""
        ack.validate()
        span = seq_distance(self.next_sequence, self.base)
        decoded = seq_distance(ack.decoded_next, self.base)
        consumed = seq_distance(ack.consumed_next, self.base)
        if decoded >= 32768 or consumed >= 32768:
            return 0
        if decoded > span or consumed > decoded or decoded + sum(ack.runs) > span:
            raise WireError("ACK claims unsent sequence")
        received = {seq for seq in self.pending if seq_distance(seq, self.base) < decoded}
        offset = decoded
        for index, run in enumerate(ack.runs):
            if index & 1:
                received.update((self.base + n) & 0xFFFF for n in range(offset, offset + run))
            offset += run
        self.acknowledged.update(received)
        retired = 0
        for seq in list(self.pending):
            if seq_distance(seq, self.base) < consumed:
                del self.pending[seq]
                self.acknowledged.discard(seq)
                retired += 1
        self.base = ack.consumed_next
        return retired


class PlainReceiver:
    """Native plaintext LastSafe (channel 2) and RT (channel 3) receiver."""

    def __init__(self, channel: int, local_slot: int = 0, max_message: int = DEFAULT_MAX_MESSAGE):
        if channel not in (2, 3):
            raise WireError("PlainReceiver only supports channels 2 and 3")
        self.channel = channel
        self.local_slot = local_slot
        self.max_message = max_message
        self.next_sequence = 0
        self.ack_due = False

    def feed(self, raw: bytes) -> list[bytes]:
        kind, slot, channel = open_frame(raw)
        if kind != FRAME_DATA or slot != self.local_slot or channel != self.channel or len(raw) <= 7:
            raise WireError("invalid plain DATA direction/channel")
        if raw[6] != 0 or len(raw) - 7 > self.max_message:
            raise WireError("plain DATA must be unfragmented/unpacked and bounded")
        self.ack_due = False
        if self.channel == 2:
            seq = struct.unpack_from("<H", raw, 4)[0]
            delta = seq_distance(seq, self.next_sequence)
            if delta == 65535:
                self.ack_due = True
                return []
            if delta >= 32768:
                return []
            self.next_sequence = (seq + 1) & 0xFFFF
            self.ack_due = True
        return [bytes(raw[7:])]


def _u32(value: int) -> int:
    if type(value) is not int or not 0 <= value <= 0xFFFFFFFF:
        raise WireError("timestamp must fit uint32")
    return value


def _signed32(value: int) -> int:
    return ((value + 0x80000000) & 0xFFFFFFFF) - 0x80000000


@dataclass(frozen=True)
class NoopFrame:
    slot: int
    sent_at: int
    echoed_at: int
    stage: int


@dataclass(frozen=True)
class AdvertisedTimers:
    noop_interval_ms: int
    drop_timeout_ms: int
    address_window_ms: int


def encode_noop(peer_slot: int, sent_at: int, echoed_at: int, stage: int) -> bytes:
    """Encode a 13-byte type-7 NOOP keepalive datagram."""
    if type(stage) is not int or not 0 <= stage <= 255:
        raise WireError("NOOP stage must be uint8")
    return seal_frame(pack_header(FRAME_NOOP, peer_slot) + struct.pack("<IIB", _u32(sent_at), _u32(echoed_at), stage))


def decode_noop(raw: bytes, local_slot: int | None = None) -> NoopFrame:
    """Decode and validate a 13-byte type-7 NOOP keepalive datagram."""
    if len(raw) != 13:
        raise WireError("NOOP must be exactly 13 bytes")
    kind, slot, channel = open_frame(raw)
    if kind != FRAME_NOOP or channel != 0:
        raise WireError("not a canonical NOOP header")
    if local_slot is not None and slot != local_slot:
        raise WireError("NOOP destination slot mismatch")
    sent_at, echoed_at, stage = struct.unpack_from("<IIB", raw, 4)
    return NoopFrame(slot, sent_at, echoed_at, stage)


def build_noop_reply(noop: NoopFrame, peer_slot: int, now_ms: int) -> bytes | None:
    """Build stage+1 echo reply for stages 0/1; return None for terminal stage >= 2."""
    if noop.stage > 1:
        return None
    return encode_noop(peer_slot, _u32(now_ms), noop.sent_at, noop.stage + 1)


def update_rtt(previous_ms: int, now_ms: int, noop: NoopFrame) -> int:
    """Native EWMA RTT update matching signed 32-bit tick math clamped to [4, 2000]."""
    if noop.stage == 0:
        return previous_ms
    total = _signed32(_u32(now_ms) - noop.echoed_at + 15 * previous_ms)
    smoothed = total // 16 if total >= 0 else -((-total) // 16)
    return min(2000, max(4, smoothed))


def read_advertised_timers(challenge_raw: bytes) -> AdvertisedTimers:
    """Extract (noop_interval_ms, drop_timeout_ms, address_window_ms) from type-2 CHALLENGE."""
    decoded = decode_challenge(challenge_raw)
    return AdvertisedTimers(
        decoded["noop_interval_ms"],
        decoded["drop_timeout_ms"],
        decoded["address_window_ms"],
    )


# ---------------------------------------------------------------------------
# Client Routing & Native GMS / World Application Business Codecs
# ---------------------------------------------------------------------------

ROUTE_CHANNEL_NORMAL = 0x66
ROUTE_CHANNEL_HIGH = 0x67
ROUTE_GMS = 0x1E
ROUTE_CURRENT_GZS = 0xFF
MAX_EXPLICIT_GZS_ROUTE = 0x33


def wrap_client_route(route_idx: int, body: bytes, *, high_priority: bool = False) -> bytes:
    """Wrap an outbound client business message with XCLS2 route byte + route_idx."""
    if not (route_idx in (ROUTE_GMS, ROUTE_CURRENT_GZS) or 0 <= route_idx <= MAX_EXPLICIT_GZS_ROUTE):
        raise WireError(f"unsupported XCLS2 route index {route_idx}")
    if not body:
        raise WireError("routed business body must be non-empty")
    prefix = ROUTE_CHANNEL_HIGH if high_priority else ROUTE_CHANNEL_NORMAL
    return bytes([prefix, route_idx]) + bytes(body)


def unwrap_client_route(payload: bytes) -> tuple[int, int, bytes]:
    """Decode inbound client-to-CLS routed payload into (channel_byte, route_idx, body)."""
    if len(payload) < 3 or payload[0] not in (ROUTE_CHANNEL_NORMAL, ROUTE_CHANNEL_HIGH):
        raise WireError("expected 0x66/0x67 client route prefix")
    route_idx = payload[1]
    if not (route_idx in (ROUTE_GMS, ROUTE_CURRENT_GZS) or 0 <= route_idx <= MAX_EXPLICIT_GZS_ROUTE):
        raise WireError(f"invalid XCLS2 route index {route_idx}")
    return payload[0], route_idx, bytes(payload[2:])


def _encode_short_string(value: str, max_bytes: int, encoding: str = "ascii") -> bytes:
    raw = value.encode(encoding)
    if len(raw) > min(255, max_bytes) or b"\x00" in raw:
        raise WireError("short string outside native bounds")
    return bytes([len(raw)]) + raw


def _decode_short_string(raw: bytes, offset: int, max_bytes: int, encoding: str = "ascii") -> tuple[str, int]:
    if offset >= len(raw):
        raise WireError("truncated short string length")
    size = raw[offset]
    if size > max_bytes or offset + 1 + size > len(raw):
        raise WireError("short string exceeds bounds")
    text = raw[offset + 1 : offset + 1 + size].decode(encoding)
    return text, offset + 1 + size


def _encode_prop_string(field: int, value: str, max_bytes: int) -> bytes:
    raw = value.encode("ascii")
    if b"\x00" in raw or len(raw) >= max_bytes:
        raise WireError("property string exceeds native bounds")
    return b"\x01" + struct.pack("<H", field) + encode_vn2(len(raw)) + raw


def encode_gms_login_req(
    account: str,
    password: str,
    *,
    auth_code: str = "",
    character_password_md5: str = "",
    user_info: str = "",
    new_version: bool = False,
) -> bytes:
    """Encode GMS opcode 0x03 LOGIN request with AUTO v2/v2 VData."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{2,18}", account) or not password:
        raise WireError("valid account (2-18 chars) and non-empty password required")
    if type(new_version) is not bool:
        raise WireError("new_version must be bool")
    properties = (
        _encode_prop_string(0, password, 4096)
        + _encode_prop_string(1, auth_code, 4096)
        + _encode_prop_string(3, character_password_md5, 33)
        + _encode_prop_string(4, user_info, 4096)
        + b"\x01\x05\x00"
        + bytes([int(new_version)])
    )
    stream = b"\x00\x02\x00\x02\x00" + properties + b"\xFF"
    if len(stream) > 1024:
        raise WireError("LOGIN VData exceeds 1024-byte native decoder buffer")
    return b"\x03" + _encode_short_string(account, 63) + encode_vn2(len(stream)) + stream


def _decode_login_extension(stream: bytes, offset: int, previous: bytes) -> tuple[bytes, int]:
    extension = bytearray(previous)
    while offset < len(stream):
        operation = stream[offset]
        offset += 1
        if operation == 0x21:
            return bytes(extension), offset
        if operation not in (0x22, 0x23):
            raise WireError("invalid LOGIN extension operation")
        index, offset = decode_vn2(stream, offset)
        count = 1
        if operation == 0x23:
            count, offset = decode_vn2(stream, offset)
        if index == 0 or count == 0 or index - 1 + count > len(extension) or offset + count > len(stream):
            raise WireError("invalid LOGIN extension bounds")
        extension[index - 1 : index - 1 + count] = stream[offset : offset + count]
        offset += count
    raise WireError("unterminated LOGIN extension")


def decode_gms_login_req(body: bytes) -> dict:
    """Decode GMS opcode 0x03 LOGIN request body."""
    if not body or body[0] != 0x03:
        raise WireError("not a GMS LOGIN request")
    account, pos = _decode_short_string(body, 1, 63)
    vlen, pos = decode_vn2(body, pos)
    if pos + vlen != len(body) or vlen > 1024:
        raise WireError("LOGIN VData boundary invalid")
    stream = body[pos:]
    if stream[:5] != b"\x00\x02\x00\x02\x00":
        raise WireError("LOGIN AUTO header mismatch")
    spos = 5
    props: dict[int, str | bool] = {}
    extension = bytes(8)
    while spos < len(stream):
        tag = stream[spos]
        if tag == 0xFF and spos == len(stream) - 1:
            break
        if spos + 3 > len(stream):
            raise WireError("invalid LOGIN property tag")
        field = struct.unpack_from("<H", stream, spos + 1)[0]
        spos += 3
        expected_tag = 0x20 if field == 2 else 1
        if tag != expected_tag:
            raise WireError(f"invalid LOGIN property tag for field {field}")
        if field == 2:
            extension, spos = _decode_login_extension(stream, spos, extension)
        elif field == 5:
            if spos >= len(stream):
                raise WireError("truncated LOGIN bool field 5")
            props[field] = bool(stream[spos])
            spos += 1
        elif field in (0, 1, 3, 4):
            plen, spos = decode_vn2(stream, spos)
            if spos + plen > len(stream):
                raise WireError("truncated LOGIN string field")
            # Preserve native payload bytes so optional user info cannot abort login decoding.
            props[field] = stream[spos : spos + plen].decode("ascii", errors="surrogateescape")
            spos += plen
        else:
            raise WireError(f"unsupported LOGIN property index {field}")
    return {
        "account": account,
        "password": props.get(0, ""),
        "auth_code": props.get(1, ""),
        "extension": extension,
        "character_password_md5": props.get(3, ""),
        "user_info": props.get(4, ""),
        "new_version": bool(props.get(5, False)),
    }


def encode_gms_login_reply(result_code: int, client_id: int, account_id: int) -> bytes:
    """Encode native GMS-to-CLS 0x70-prefixed LOGIN reply matching WriteModifiedValueToStream."""
    if not (0 <= result_code <= 0xFF and 0 <= client_id <= 0xFFFFFFFF and 0 <= account_id < (1 << 64)):
        raise WireError("LOGIN reply field out of bounds")
    stream = (
        b"\x00\x02\x00\x02\x00"
        + b"\x01\x00\x00"
        + bytes([result_code])
        + b"\x01\x01\x00"
        + struct.pack("<I", client_id)
        + b"\x01\x05\x00"
        + struct.pack("<Q", account_id)
    )
    return b"\x70\x03" + encode_vn2(len(stream)) + stream


def decode_gms_login_reply(msg: bytes) -> dict:
    """Decode native 0x70 0x03 LOGIN reply."""
    if not msg.startswith(b"\x70\x03"):
        raise WireError("not a 0x70 0x03 LOGIN reply")
    command = msg[1:]
    size, pos = decode_vn2(command, 1)
    stream = command[pos : pos + size]
    if len(stream) != size or stream[:5] != b"\x00\x02\x00\x02\x00" or any(command[pos + size :]):
        raise WireError("invalid LOGIN reply envelope")
    widths = {0: 1, 1: 4, 2: 4, 3: 4, 4: 2, 5: 8, 6: 2, 7: 4}
    fields: dict[int, int] = {}
    spos = 5
    while spos < len(stream) and stream[spos] != 0xFF:
        if spos + 3 > len(stream) or stream[spos] != 1:
            raise WireError("unsupported LOGIN reply property")
        index = struct.unpack_from("<H", stream, spos + 1)[0]
        if index not in widths or index in fields or spos + 3 + widths[index] > len(stream):
            raise WireError("invalid LOGIN reply property field")
        fields[index] = int.from_bytes(stream[spos + 3 : spos + 3 + widths[index]], "little")
        spos += 3 + widths[index]
    if not (spos == len(stream) or (spos == len(stream) - 1 and stream[spos] == 0xFF)) or 0 not in fields:
        raise WireError("LOGIN reply missing required status")
    return {
        "result_code": fields[0],
        "client_id": fields.get(1),
        "account_id": fields.get(5),
        "fields": fields,
    }


def encode_gms_charinfo_req() -> bytes:
    """Encode GMS opcode 0x04 0x01 GETALLCHARINFO_SMP request."""
    return b"\x04\x01"


def encode_gms_charinfo_reply(result_code: int, character_id: int = 0) -> bytes:
    """Encode native 0x70 0x04 0x01 character info reply (12B success or 4B error)."""
    if not 0 <= result_code <= 0xFF:
        raise WireError("charinfo result_code must be uint8")
    if result_code == 0:
        if not 0 <= character_id < (1 << 64):
            raise WireError("character_id must fit uint64")
        return b"\x70\x04\x01\x00" + struct.pack("<Q", character_id)
    return b"\x70\x04\x01" + bytes([result_code])


def decode_gms_charinfo_reply(msg: bytes) -> dict:
    """Decode native 0x70 0x04 0x01 character info reply."""
    if not msg.startswith(b"\x70\x04\x01") or len(msg) < 4:
        raise WireError("not a 0x70 0x04 0x01 CHARINFO reply")
    code = msg[3]
    if code == 0 and len(msg) == 12:
        return {"result_code": 0, "character_id": struct.unpack_from("<Q", msg, 4)[0]}
    if code != 0 and len(msg) == 4:
        return {"result_code": code, "character_id": None}
    raise WireError("CHARINFO reply length mismatch")


def encode_gms_select_char_req(character_id: int, character_password_md5: str = "") -> bytes:
    """Encode GMS opcode 0x04 0x04 SELECT_CHARACTER request."""
    if type(character_id) is not int or not 0 < character_id < (1 << 63):
        raise WireError("character_id must be positive signed int64")
    return b"\x04\x04" + struct.pack("<q", character_id) + _encode_short_string(character_password_md5, 32)


def decode_gms_create_char_req(body: bytes) -> tuple[str, int, int, int]:
    if not body.startswith(b"\x04\x03"):
        raise WireError("not a GMS character creation request")
    name, offset = _decode_short_string(body, 2, 32, encoding="gbk")
    if not name.strip() or "\0" in name or len(body) != offset + 6:
        raise WireError("invalid GMS character creation request")
    career, model, _, line = struct.unpack_from("<BHHB", body, offset)
    return name, career, model, line


def decode_gms_select_char_req(body: bytes) -> dict:
    """Decode GMS opcode 0x04 0x04 SELECT_CHARACTER request."""
    if not body.startswith(b"\x04\x04") or len(body) < 11:
        raise WireError("not a SELECT_CHARACTER request")
    character_id = struct.unpack_from("<q", body, 2)[0]
    pwd, pos = _decode_short_string(body, 10, 32)
    if pos != len(body) or character_id <= 0:
        raise WireError("invalid SELECT_CHARACTER boundary or ID")
    return {"character_id": character_id, "character_password_md5": pwd}


def encode_gms_select_char_reply(result_code: int, character_id: int) -> bytes:
    """Encode 0x70 0x04 0x04 SELECT_CHARACTER reply."""
    if not (0 <= result_code <= 0xFF and 0 <= character_id < (1 << 63)):
        raise WireError("SELECT_CHARACTER reply field out of bounds")
    return b"\x70\x04\x04" + bytes([result_code]) + struct.pack("<q", character_id)


def decode_gms_select_char_reply(msg: bytes) -> dict:
    """Decode 0x70 0x04 0x04 SELECT_CHARACTER reply."""
    if len(msg) != 12 or not msg.startswith(b"\x70\x04\x04"):
        raise WireError("invalid SELECT_CHARACTER reply")
    return {"result_code": msg[3], "character_id": struct.unpack_from("<q", msg, 4)[0]}


def encode_gms_start_game_req() -> bytes:
    """Encode GMS opcode 0x18 START_GAME request."""
    return b"\x18"


def encode_gms_start_verify(transaction_id: int) -> bytes:
    """Encode 10-byte 0x70 0x70 STARTGAME_VERIFY request (kind=7, int32 tid)."""
    if type(transaction_id) is not int or not 0 < transaction_id < (1 << 31):
        raise WireError("positive int32 transaction_id required")
    return b"\x70\x70" + struct.pack("<ii", 7, transaction_id)


def decode_gms_start_verify(msg: bytes) -> dict:
    """Decode 10-byte 0x70 0x70 STARTGAME_VERIFY message."""
    if len(msg) != 10 or not msg.startswith(b"\x70\x70"):
        raise WireError("not a 10-byte STARTGAME_VERIFY message")
    kind, tid = struct.unpack_from("<ii", msg, 2)
    if kind != 7 or tid <= 0:
        raise WireError("invalid STARTGAME_VERIFY kind or transaction_id")
    return {"kind": kind, "transaction_id": tid}


def encode_gms_confirm_start_req(transaction_id: int) -> bytes:
    """Encode GMS opcode 0x05 CONFIRM_START_GAME request."""
    if type(transaction_id) is not int or not 0 < transaction_id < (1 << 31):
        raise WireError("positive int32 transaction_id required")
    return b"\x05" + struct.pack("<i", transaction_id)


def decode_gms_confirm_start_req(body: bytes) -> int:
    """Decode GMS opcode 0x05 CONFIRM_START_GAME request -> transaction_id."""
    if len(body) != 5 or body[0] != 0x05:
        raise WireError("invalid CONFIRM_START_GAME request")
    tid = struct.unpack_from("<i", body, 1)[0]
    if tid <= 0:
        raise WireError("CONFIRM_START_GAME transaction_id must be positive")
    return tid


def encode_gms_start_result(result_code: int, queue_size: int | None = 0) -> bytes:
    """Encode native 0x70 0x05 START_GAME result VData matching startgame_result reader."""
    if not 0 <= result_code <= 0xFF or (queue_size is not None and not 0 <= queue_size <= 0xFFFF):
        raise WireError("START_GAME result field out of bounds")
    obj = b"\x00\x00\x00\x00\x00\x01\x00\x00" + bytes([result_code])
    if queue_size is not None:
        obj += b"\x01\x01\x00" + struct.pack("<H", queue_size) + b"\xFF"
    return b"\x70\x05" + encode_vn2(len(obj)) + obj


def decode_gms_start_result(msg: bytes) -> dict:
    """Decode native 0x70 0x05 START_GAME result VData."""
    if not msg.startswith(b"\x70\x05"):
        raise WireError("not a 0x70 0x05 START_GAME result")
    command = msg[1:]
    size, pos = decode_vn2(command, 1)
    if pos + size != len(command):
        raise WireError("START_GAME exact VData boundary required")
    obj = command[pos:]
    if obj[:5] != b"\x00" * 5:
        raise WireError("START_GAME requires AUTO v0/0 header")
    widths = {0: 1, 1: 2}
    fields: dict[int, int] = {}
    spos = 5
    while spos < len(obj):
        if obj[spos] == 0xFF and spos == len(obj) - 1:
            spos += 1
            break
        if obj[spos] != 1 or spos + 3 > len(obj):
            raise WireError("START_GAME invalid property tag")
        idx = struct.unpack_from("<H", obj, spos + 1)[0]
        if idx not in widths or idx in fields or spos + 3 + widths[idx] > len(obj):
            raise WireError("START_GAME invalid property field")
        fields[idx] = int.from_bytes(obj[spos + 3 : spos + 3 + widths[idx]], "little")
        spos += 3 + widths[idx]
    if spos != len(obj) or 0 not in fields:
        raise WireError("START_GAME result missing required field 0")
    return {
        "result_code": fields[0],
        "queue_size": fields.get(1),
        "success": fields[0] == 1,
    }


def encode_gms_endgame_reply(ok: bool) -> bytes:
    """Encode 3-byte 0x70 0x06 ENDGAME / RETURN_TO_SELECTION reply."""
    return b"\x70\x06\x01" if ok else b"\x70\x06\x00"


def decode_gms_endgame_reply(msg: bytes) -> dict:
    """Decode 3-byte 0x70 0x06 ENDGAME reply."""
    if msg not in (b"\x70\x06\x00", b"\x70\x06\x01"):
        raise WireError("invalid 0x70 0x06 ENDGAME reply")
    return {"success": msg[2] == 1}


def encode_world_move(x: float, y: float, z: float, area_id: int) -> bytes:
    """Encode 28-byte world SCTS_CHA_CurTask move packet (opcode 0x4A, task=4, wPara=1)."""
    if not 0 < area_id < (1 << 64):
        raise WireError("area_id must fit uint64")
    return struct.pack("<BBH4xfffQ", 0x4A, 4, 1, float(x), float(y), float(z), area_id)


def encode_world_stop() -> bytes:
    """Encode 28-byte world SCTS_CHA_CurTask stop-movement packet (opcode 0x4A, task=0)."""
    return struct.pack("<BBH4xfffQ", 0x4A, 0, 0, 0.0, 0.0, 0.0, 0)


def decode_world_task(body: bytes) -> dict:
    """Decode 28-byte world 0x4A SCTS_CHA_CurTask move or stop command."""
    if len(body) != 28 or body[0] != 0x4A:
        raise WireError("expected 28-byte 0x4A world task command")
    _op, task, wpara, x, y, z, area_id = struct.unpack("<BBH4xfffQ", body)
    return {
        "task": task,
        "wpara": wpara,
        "x": x,
        "y": y,
        "z": z,
        "area_id": area_id,
    }


def decode_world_skill_task(body: bytes) -> dict:
    """Decode both area records of a 52-byte SCTS_CHA_CurTask."""
    if len(body) != 52 or body[:2] != b"\x4a\x02":
        raise WireError("expected 52-byte world skill task command")
    skill, target = struct.unpack_from("<HH", body, 2)
    # CServerChaPlayer::Receive passes body + 8 to the task as SAreaPos.
    aim = struct.unpack_from("<fffQ", body, 8)
    x, y, z, area_id = struct.unpack_from("<fffQ", body, 28)
    if not all(math.isfinite(value) for value in (x, y, z)):
        raise WireError("nonfinite world skill task position")
    return {"skill_id": skill, "target_id": target, "position": (x, y, z), "area_id": area_id,
            "aim_xyz": aim[:3], "aim_navigation": aim[3],
            "client_tick": struct.unpack_from("<I", body, 48)[0]}


def encode_world_return_to_selection(ping: int = 0) -> bytes:
    """Encode 6-byte world RETURN_TO_SELECTION command (0x2C 0x01 + int32 ping)."""
    return b"\x2C\x01" + struct.pack("<i", int(ping))


def decode_world_return_to_selection(body: bytes) -> int:
    """Decode 6-byte 0x2C 0x01 RETURN_TO_SELECTION command -> ping."""
    if len(body) != 6 or not body.startswith(b"\x2C\x01"):
        raise WireError("expected 6-byte 0x2C 0x01 return command")
    return struct.unpack_from("<i", body, 2)[0]


def encode_private_chat_req(target: str, text: str) -> bytes:
    """Encode Safe channel-1 private chat request (01 01 + u8 target + u16LE GB18030 text)."""
    target_raw = target.encode("gb18030")
    text_raw = text.encode("gb18030")
    if not target_raw or len(target_raw) > 255 or not text_raw or len(text_raw) > 65535:
        raise WireError("private chat target/text empty or out of bounds")
    return b"\x01\x01" + bytes([len(target_raw)]) + target_raw + struct.pack("<H", len(text_raw)) + text_raw


def decode_private_chat_req(body: bytes) -> dict:
    """Decode Safe channel-1 private chat request (01 01)."""
    if len(body) < 6 or not body.startswith(b"\x01\x01"):
        raise WireError("not a 0x01 0x01 private chat request")
    target_len = body[2]
    if 3 + target_len + 2 > len(body):
        raise WireError("truncated private chat target")
    target = body[3 : 3 + target_len].decode("gb18030")
    text_len = struct.unpack_from("<H", body, 3 + target_len)[0]
    text_start = 5 + target_len
    if text_start + text_len != len(body):
        raise WireError("private chat text boundary mismatch")
    text = body[text_start:].decode("gb18030")
    return {"target": target, "text": text}


def encode_private_chat_delivery(sender: str, text: str, vip: int = 0) -> bytes:
    """Encode Safe channel-1 server-to-client private chat delivery (c9 02 01 ...)."""
    sender_raw = sender.encode("gb18030")
    text_raw = text.encode("gb18030")
    if not sender_raw or len(sender_raw) > 255 or not text_raw or len(text_raw) > 65535:
        raise WireError("private chat sender/text empty or out of bounds")
    return (
        b"\xC9\x02\x01"
        + bytes([len(sender_raw)])
        + sender_raw
        + struct.pack("<i", int(vip))
        + b"\x00"
        + struct.pack("<H", len(text_raw))
        + text_raw
    )


def decode_private_chat_delivery(msg: bytes) -> dict:
    """Decode Safe channel-1 server-to-client private chat delivery (c9 02 01)."""
    if len(msg) < 11 or not msg.startswith(b"\xC9\x02\x01"):
        raise WireError("not a 0xC9 0x02 0x01 private chat delivery")
    sender_len = msg[3]
    if 4 + sender_len + 7 > len(msg):
        raise WireError("truncated private chat sender")
    sender = msg[4 : 4 + sender_len].decode("gb18030")
    vip = struct.unpack_from("<i", msg, 4 + sender_len)[0]
    if msg[8 + sender_len] != 0:
        raise WireError("unexpected private chat VIP padding byte")
    text_len = struct.unpack_from("<H", msg, 9 + sender_len)[0]
    text_start = 11 + sender_len
    if text_start + text_len != len(msg):
        raise WireError("private chat delivery boundary mismatch")
    text = msg[text_start:].decode("gb18030")
    return {"sender": sender, "vip": vip, "text": text}
