"""Minimal WHSC/DPK reader/writer (pure Python, no external crypto deps).

Format reverse-engineered from oddhw/XunxianDpkViewer (MIT-less public repo):
- package password: tianxiawudi
- content password: gandiaosifu
- flags byte at offset 15: bit0 zlib, bit1 encrypted, bit2 content password
"""
import hashlib
import struct
import zlib

BLOCK = 1024
ROOT_PAYLOAD_OFFSET = 32
CHAIN_PAYLOAD_OFFSET = 8
PACKAGE_PASSWORD = b"tianxiawudi"
CONTENT_PASSWORD = b"gandiaosifu"

# ---------------------------------------------------------------- DES tables
IP = [58,50,42,34,26,18,10,2,60,52,44,36,28,20,12,4,
      62,54,46,38,30,22,14,6,64,56,48,40,32,24,16,8,
      57,49,41,33,25,17,9,1,59,51,43,35,27,19,11,3,
      61,53,45,37,29,21,13,5,63,55,47,39,31,23,15,7]
FP = [40,8,48,16,56,24,64,32,39,7,47,15,55,23,63,31,
      38,6,46,14,54,22,62,30,37,5,45,13,53,21,61,29,
      36,4,44,12,52,20,60,28,35,3,43,11,51,19,59,27,
      34,2,42,10,50,18,58,26,33,1,41,9,49,17,57,25]
E = [32,1,2,3,4,5,4,5,6,7,8,9,8,9,10,11,12,13,12,13,14,15,16,17,
     16,17,18,19,20,21,20,21,22,23,24,25,24,25,26,27,28,29,28,29,30,31,32,1]
P = [16,7,20,21,29,12,28,17,1,15,23,26,5,18,31,10,
     2,8,24,14,32,27,3,9,19,13,30,6,22,11,4,25]
PC1 = [57,49,41,33,25,17,9,1,58,50,42,34,26,18,10,2,59,51,43,35,27,19,11,3,
       60,52,44,36,63,55,47,39,31,23,15,7,62,54,46,38,30,22,14,6,61,53,45,37,29,21,13,5,28,20,12,4]
PC2 = [14,17,11,24,1,5,3,28,15,6,21,10,23,19,12,4,26,8,16,7,27,20,13,2,
       41,52,31,37,47,55,30,40,51,45,33,48,44,49,39,56,34,53,46,42,50,36,29,32]
SHIFTS = [1,1,2,2,2,2,2,2,1,2,2,2,2,2,2,1]
SBOX = [
 [14,4,13,1,2,15,11,8,3,10,6,12,5,9,0,7,0,15,7,4,14,2,13,1,10,6,12,11,9,5,3,8,
  4,1,14,8,13,6,2,11,15,12,9,7,3,10,5,0,15,12,8,2,4,9,1,7,5,11,3,14,10,0,6,13],
 [15,1,8,14,6,11,3,4,9,7,2,13,12,0,5,10,3,13,4,7,15,2,8,14,12,0,1,10,6,9,11,5,
  0,14,7,11,10,4,13,1,5,8,12,6,9,3,2,15,13,8,10,1,3,15,4,2,11,6,7,12,0,5,14,9],
 [10,0,9,14,6,3,15,5,1,13,12,7,11,4,2,8,13,7,0,9,3,4,6,10,2,8,5,14,12,11,15,1,
  13,6,4,9,8,15,3,0,11,1,2,12,5,10,14,7,1,10,13,0,6,9,8,7,4,15,14,3,11,5,2,12],
 [7,13,14,3,0,6,9,10,1,2,8,5,11,12,4,15,13,8,11,5,6,15,0,3,4,7,2,12,1,10,14,9,
  10,6,9,0,12,11,7,13,15,1,3,14,5,2,8,4,3,15,0,6,10,1,13,8,9,4,5,11,12,7,2,14],
 [2,12,4,1,7,10,11,6,8,5,3,15,13,0,14,9,14,11,2,12,4,7,13,1,5,0,15,10,3,9,8,6,
  4,2,1,11,10,13,7,8,15,9,12,5,6,3,0,14,11,8,12,7,1,14,2,13,6,15,0,9,10,4,5,3],
 [12,1,10,15,9,2,6,8,0,13,3,4,14,7,5,11,10,15,4,2,7,12,9,5,6,1,13,14,0,11,3,8,
  9,14,15,5,2,8,12,3,7,0,4,10,1,13,11,6,4,3,2,12,9,5,15,10,11,14,1,7,6,0,8,13],
 [4,11,2,14,15,0,8,13,3,12,9,7,5,10,6,1,13,0,11,7,4,9,1,10,14,3,5,12,2,15,8,6,
  1,4,11,13,12,3,7,14,10,15,6,8,0,5,9,2,6,11,13,8,1,4,10,7,9,5,0,15,14,2,3,12],
 [13,2,8,4,6,15,11,1,10,9,3,14,5,0,12,7,1,15,13,8,10,3,7,4,12,5,6,11,0,14,9,2,
  7,11,4,1,9,12,14,2,0,6,10,13,15,3,5,8,2,1,14,7,4,10,8,13,15,12,9,0,3,5,6,11],
]


def _bits(data):
    out = []
    for byte in data:
        for shift in range(7, -1, -1):
            out.append((byte >> shift) & 1)
    return out


def _bytes(bits):
    out = bytearray()
    for i in range(0, len(bits), 8):
        value = 0
        for bit in bits[i:i + 8]:
            value = (value << 1) | bit
        out.append(value)
    return bytes(out)


def _permute(bits, table):
    return [bits[i - 1] for i in table]


def _subkeys(key):
    kb = _permute(_bits(key), PC1)
    c, d = kb[:28], kb[28:]
    keys = []
    for shift in SHIFTS:
        c = c[shift:] + c[:shift]
        d = d[shift:] + d[:shift]
        keys.append(_permute(c + d, PC2))
    return keys


def _des_block(block, keys, decrypt=False):
    bits = _permute(_bits(block), IP)
    left, right = bits[:32], bits[32:]
    order = reversed(keys) if decrypt else keys
    for key in order:
        expanded = _permute(right, E)
        mixed = [a ^ b for a, b in zip(expanded, key)]
        s_out = []
        for i in range(8):
            chunk = mixed[i * 6:i * 6 + 6]
            row = (chunk[0] << 1) | chunk[5]
            col = (chunk[1] << 3) | (chunk[2] << 2) | (chunk[3] << 1) | chunk[4]
            val = SBOX[i][row * 16 + col]
            s_out.extend([(val >> 3) & 1, (val >> 2) & 1, (val >> 1) & 1, val & 1])
        left, right = right, [a ^ b for a, b in zip(left, _permute(s_out, P))]
    return _bytes(_permute(right + left, FP))


def des_ecb_decrypt(data, key):
    if len(data) % 8:
        raise ValueError("DES data length must be a multiple of 8")
    keys = _subkeys(key)
    return b"".join(_des_block(data[i:i + 8], keys, decrypt=True) for i in range(0, len(data), 8))


def decrypt_whsc(data, *, decode_blocks=None):
    if len(data) < 48 or data[:7] != b"whsc1.0":
        raise ValueError("not WHSC")
    flags = data[15]
    digest = data[16:32]
    reserved, plain_size, stored_size = struct.unpack_from("<III", data, 32)
    if reserved != 0 or stored_size > len(data) - 48:
        raise ValueError("bad WHSC header")
    payload = data[48:48 + stored_size]
    if flags & 2:
        source = CONTENT_PASSWORD if flags & 4 else PACKAGE_PASSWORD
        key = source[:8]
        full = len(payload) // 8 * 8
        result = bytearray(len(payload))
        previous = bytes(8)
        if full and decode_blocks:
            result[:full] = decode_blocks(payload[:full], key)
            previous = payload[full-8:full]
        elif full:
            decoded = des_ecb_decrypt(payload[:full], key)
            for off in range(0, full, 8):
                for i in range(8):
                    result[off + i] = decoded[off + i] ^ previous[i]
                previous = payload[off:off + 8]
        if full < len(payload):
            residual = bytearray(payload[full:])
            parity = (residual[-1] + residual[0]) & 1
            for left in range(len(residual) // 2):
                right = len(residual) - left - 1
                if ((residual[right] + residual[left]) & 1) == parity:
                    residual[left], residual[right] = residual[right], residual[left]
            prior = 0
            for i, value in enumerate(residual):
                result[full + i] = value ^ key[i] ^ prior ^ previous[i]
                prior = value
        payload = bytes(result)
    if flags & 1:
        payload = zlib.decompress(payload)
    if len(payload) != plain_size:
        raise ValueError(f"size mismatch {len(payload)} != {plain_size}")
    if hashlib.md5(payload).digest() != digest:
        raise ValueError("md5 mismatch")
    return payload


class Dpk:
    def __init__(self, path):
        self.path = path
        with open(path, "rb") as stream:
            self.bytes = stream.read()
        if self.bytes[:12].rstrip(b"\0") != b"whpackage1.0":
            raise ValueError("not a whpackage1.0 DPK")
        self.block_count = struct.unpack_from("<I", self.bytes, 28)[0]
        self.entries = {}

    def read_virtual(self, root):
        root_block = self.bytes[root * BLOCK:(root + 1) * BLOCK]
        previous, nxt, tail, size = struct.unpack_from("<IIII", root_block, 0)
        out = bytearray(root_block[ROOT_PAYLOAD_OFFSET:min(BLOCK, ROOT_PAYLOAD_OFFSET + size)])
        last = root
        current = nxt
        while current and len(out) < size:
            block = self.bytes[current * BLOCK:(current + 1) * BLOCK]
            block_prev, block_next = struct.unpack_from("<II", block, 0)
            if block_prev != last:
                raise ValueError("block chain broken")
            out += block[CHAIN_PAYLOAD_OFFSET:CHAIN_PAYLOAD_OFFSET + min(BLOCK - CHAIN_PAYLOAD_OFFSET, size - len(out))]
            last = current
            current = block_next
        if last != tail:
            raise ValueError("tail mismatch")
        return bytes(out)

    def extract(self, root):
        return decrypt_whsc(self.read_virtual(root))

    def load_entries_from_json(self, path):
        import json
        for entry in json.load(open(path, encoding="utf-8")):
            self.entries[entry["Path"]] = entry["RootBlock"]


def encode_whsc_uncompressed(payload):
    """Build a WHSC stream with flags=0 (plain), used by existing packers."""
    header = bytearray(48)
    header[:7] = b"whsc1.0"
    header[16:32] = hashlib.md5(payload).digest()
    struct.pack_into("<II", header, 36, len(payload), len(payload))
    return bytes(header) + payload


def replace_entry_bytes(dpk_bytes, root, payload):
    """Return a copy of a DPK with one entry replaced by an uncompressed WHSC chain.

    The root block index stays the same (the directory tree is untouched);
    the new chain is appended at the end of the archive.
    """
    data = bytearray(dpk_bytes)
    old = data[root * BLOCK:(root + 1) * BLOCK]
    if len(old) != BLOCK:
        raise ValueError("root block outside archive")
    stored = encode_whsc_uncompressed(payload)
    tail = stored[992:]
    needed = (len(tail) + 1015) // 1016
    blocks = struct.unpack_from("<I", data, 28)[0]
    data.extend(b"\0" * (needed * BLOCK))
    chain = list(range(blocks, blocks + needed))
    first = bytearray(BLOCK)
    first[:32] = old[:32]
    struct.pack_into("<IIII", first, 0, 0, chain[0] if chain else 0,
                     chain[-1] if chain else root, len(stored))
    take = min(992, len(stored))
    first[32:32 + take] = stored[:take]
    data[root * BLOCK:(root + 1) * BLOCK] = first
    previous = root
    for i, block in enumerate(chain):
        chunk = tail[i * 1016:(i + 1) * 1016]
        record = bytearray(BLOCK)
        struct.pack_into("<II", record, 0, previous,
                         chain[i + 1] if i + 1 < len(chain) else 0)
        record[8:8 + len(chunk)] = chunk
        data[block * BLOCK:(block + 1) * BLOCK] = record
        previous = block
    struct.pack_into("<I", data, 28, blocks + needed)
    return bytes(data)
