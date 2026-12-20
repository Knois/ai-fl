"""The .SerumPreset container: JSON header + zstd-compressed CBOR tree.

The encoder is hand-written because Serum's CBOR is picky: map keys are sorted,
and a float is 32-bit when that is lossless, 64-bit otherwise. cbor2 offers only
"always 64-bit" or a canonical mode that also emits 16-bit floats.
"""

from __future__ import annotations

import hashlib
import json
import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cbor2
import zstandard

MAGIC = b"XferJson\0"
PAYLOAD_FORMAT = 2

# Stored in both the header and the tree; the two copies must agree.
SHARED_KEYS = (
    "fileType",
    "presetAuthor",
    "presetDescription",
    "presetName",
    "product",
    "productVersion",
    "tags",
    "url",
    "vendor",
    "version",
)


class PresetError(ValueError):
    """A preset file or a preset description that cannot be used."""


@dataclass
class Preset:
    header: dict[str, Any]
    tree: dict[str, Any]


def _head(major: int, value: int) -> bytes:
    if value < 24:
        return bytes([major << 5 | value])
    for info, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if value < 1 << (8 * size):
            return bytes([major << 5 | info]) + value.to_bytes(size, "big")
    raise PresetError(f"integer too large for CBOR: {value}")


def _encode_float(value: float) -> bytes:
    if not math.isfinite(value):
        raise PresetError(f"non-finite number in preset: {value}")
    try:
        single = struct.pack(">f", value)
    except OverflowError:
        single = None
    if single is not None and struct.unpack(">f", single)[0] == value:
        return b"\xfa" + single
    return b"\xfb" + struct.pack(">d", value)


def encode_cbor(obj: Any) -> bytes:
    if obj is None:
        return b"\xf6"
    if isinstance(obj, bool):
        return b"\xf5" if obj else b"\xf4"
    if isinstance(obj, int):
        return _head(0, obj) if obj >= 0 else _head(1, -1 - obj)
    if isinstance(obj, float):
        return _encode_float(obj)
    if isinstance(obj, str):
        raw = obj.encode()
        return _head(3, len(raw)) + raw
    if isinstance(obj, bytes):
        return _head(2, len(obj)) + obj
    if isinstance(obj, (list, tuple)):
        return _head(4, len(obj)) + b"".join(map(encode_cbor, obj))
    if isinstance(obj, dict):
        return _head(5, len(obj)) + b"".join(
            encode_cbor(key) + encode_cbor(obj[key]) for key in sorted(obj)
        )
    raise PresetError(f"cannot store {type(obj).__name__} in a preset")


def _split(data: bytes) -> tuple[dict[str, Any], bytes]:
    if not data.startswith(MAGIC):
        raise PresetError("not a Serum 2 preset file")
    start = len(MAGIC) + 8
    (header_size,) = struct.unpack_from("<Q", data, len(MAGIC))
    header = json.loads(data[start : start + header_size])
    size, fmt = struct.unpack_from("<II", data, start + header_size)
    if fmt != PAYLOAD_FORMAT:
        raise PresetError(f"unsupported Serum payload format {fmt}")
    frame = data[start + header_size + 8 :]
    cbor = zstandard.ZstdDecompressor().decompress(frame, max_output_size=size)
    if len(cbor) != size:
        raise PresetError("preset payload is truncated")
    return header, cbor


def read_cbor(path: Path) -> bytes:
    return _split(path.read_bytes())[1]


def unpack(data: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
    """What pack() put together: header and tree."""
    header, cbor = _split(data)
    return header, cbor2.loads(cbor)


def read(path: Path) -> Preset:
    try:
        return Preset(*unpack(path.read_bytes()))
    except (struct.error, json.JSONDecodeError, zstandard.ZstdError, cbor2.CBORDecodeError) as exc:
        raise PresetError(f"{path.name} is damaged: {exc}") from exc


def _check_params(node: Any, where: str) -> None:
    """Serum crashes the host on a bool or int inside plainParams."""
    if isinstance(node, dict):
        params = node.get("plainParams")
        if isinstance(params, dict):
            for name, value in params.items():
                if not isinstance(value, (float, str)):
                    raise PresetError(f"{where}.{name} must be a float, got {value!r}")
        for key, value in node.items():
            _check_params(value, f"{where}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _check_params(value, f"{where}[{index}]")


def dumps(preset: Preset) -> bytes:
    for key in SHARED_KEYS:
        if preset.header.get(key) != preset.tree.get(key):
            raise PresetError(f"header and tree disagree on {key}")
    return pack(preset.header, preset.tree)


def pack(header: dict[str, Any], tree: dict[str, Any]) -> bytes:
    """The envelope Serum uses for both preset files and the state a host saves."""
    _check_params(tree, "preset")
    cbor = encode_cbor(tree)
    frame = zstandard.ZstdCompressor().compress(cbor)
    header = {**header, "hash": hashlib.md5(frame).hexdigest()}
    raw = json.dumps(header, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return b"".join(
        (MAGIC, struct.pack("<Q", len(raw)), raw, struct.pack("<II", len(cbor), PAYLOAD_FORMAT), frame)
    )
