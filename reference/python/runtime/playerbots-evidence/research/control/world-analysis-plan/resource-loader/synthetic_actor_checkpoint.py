"""Versioned, atomically published checkpoints for the local actor fixture."""

import hashlib
import json
import math
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

FORMAT = "synthetic-actor-checkpoint"
VERSION = 1
COMPATIBILITY = "resident-scene-local-v1"
DIGEST = re.compile(r"[0-9a-fA-F]{64}")


class CheckpointError(ValueError):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code


@dataclass(frozen=True)
class SavedPlacement:
    scene_id: int
    xyz: tuple[float, float, float]


@dataclass(frozen=True)
class SavedActor:
    identity: str
    generation: int
    state: str
    placement: SavedPlacement | None = None


def _unique_object(fields):
    result = {}
    for name, value in fields:
        if name in result:
            raise ValueError(f"duplicate JSON field: {name}")
        result[name] = value
    return result


def _reject_constant(value):
    raise ValueError(f"nonfinite JSON number: {value}")


def _placement(value):
    if value is None:
        return None
    if type(value) is not dict or value.keys() != {"scene_id", "xyz"} or type(value["scene_id"]) is not int:
        raise ValueError("invalid saved placement")
    xyz = value["xyz"]
    if (type(xyz) is not list or len(xyz) != 3
            or any(not (type(v) is int or (type(v) is float and math.isfinite(v))) for v in xyz)):
        raise ValueError("saved placement must have three finite coordinates")
    return SavedPlacement(value["scene_id"], tuple(xyz))


def _decode(text):
    data = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    if (type(data) is not dict or data.keys() != {"format", "version", "compatibility", "actors"}
            or data["format"] != FORMAT or type(data["version"]) is not int or data["version"] != VERSION
            or data["compatibility"] != COMPATIBILITY or type(data["actors"]) is not list):
        raise ValueError("unsupported checkpoint header")
    records = {}
    for row in data["actors"]:
        if type(row) is not dict or row.keys() != {"identity", "generation", "state", "placement"}:
            raise ValueError("invalid checkpoint record fields")
        identity, generation, state = (row[key] for key in ("identity", "generation", "state"))
        if (type(identity) is not str or not identity.strip() or identity in records
                or type(generation) is not int or generation < 1 or state not in ("present", "removed")
                or (state == "removed" and row["placement"] is not None)):
            raise ValueError("invalid or duplicate checkpoint record")
        records[identity] = SavedActor(identity, generation, state, _placement(row["placement"]))
    return records


def _content_receipt(raw):
    return {"sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}


def read_checkpoint_with_receipt(path):
    """Decode and identify the same bytes from one open of the published file."""
    try:
        raw = Path(path).read_bytes()
        return _decode(raw.decode("utf-8")), _content_receipt(raw)
    except FileNotFoundError as exc:
        raise CheckpointError("checkpoint_missing", str(exc)) from exc
    except (ValueError, RecursionError) as exc:
        raise CheckpointError("invalid_checkpoint", str(exc)) from exc
    except OSError as exc:
        raise CheckpointError("checkpoint_read_failed", str(exc)) from exc


def read_checkpoint(path):
    return read_checkpoint_with_receipt(path)[0]


def verify_checkpoint(path, expected_digest):
    if type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None:
        raise CheckpointError("invalid_checkpoint_receipt", "expected a SHA-256 checksum from publication")
    records, receipt = read_checkpoint_with_receipt(path)
    if receipt["sha256"] != expected_digest.lower():
        raise CheckpointError("checkpoint_changed", "published bytes differ from the requested checkpoint")
    return {"state": "confirmed", "records": len(records), **receipt}


def write_checkpoint(path, records):
    path = Path(path)
    # An existing destination must already be a compatible checkpoint.
    try:
        read_checkpoint(path)
    except CheckpointError as exc:
        if exc.code != "checkpoint_missing":
            raise
    payload = {"format": FORMAT, "version": VERSION, "compatibility": COMPATIBILITY,
               "actors": [asdict(records[key]) for key in sorted(records)]}
    raw = (json.dumps(payload, ensure_ascii=True, allow_nan=False, indent=2) + "\n").encode("utf-8")
    temporary = None
    try:
        with NamedTemporaryFile(mode="wb", dir=path.parent,
                                prefix=".synthetic-checkpoint-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        raise CheckpointError("checkpoint_write_failed", str(exc)) from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return {"state": "published", **_content_receipt(raw)}
