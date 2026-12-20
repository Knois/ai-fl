"""Plays a preset through the installed Serum 2 without FL Studio and records it to a WAV.

Serum runs in a child process: a state it dislikes crashes the process that hosts it.
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from .container import Preset, PresetError, pack

PLUGIN = Path(os.environ.get("SERUM2_VST3", "/Library/Audio/Plug-Ins/VST3/Serum2.vst3"))
RATE = 44100
TIMEOUT = 120
MAX_SECONDS = 60

# What a preset file holds but the state a host saves does not.
FILE_ONLY = {
    "ClipPlayer", "Filter", "SerumGUI", "GranularOsc", "MultiSampleOsc", "Osc", "SpectralOsc", "WTOsc",
    "arpBankDisplayName", "clipBankDisplayName", "fileType", "presetName", "presetAuthor", "presetDescription",
    "mpeEnabled", "mpeConfig", "mpePitchBendRange",
}
FILE_ONLY_INSIDE = {
    "Macro": {"name"},
    "FXRack": {"displayName"},
    "MidiClip": {"displayLength_Beats", "gridWidth_Beats", "gridYOffset_Rows", "laneTabs", "name"},
}
JUCE_ALPHABET = np.frombuffer(b".ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+", np.uint8)


@dataclass
class Note:
    pitch: int
    start: float = 0.0
    length: float = 2.0
    velocity: float = 0.8


def _expanded(node: Any) -> Any:
    """A copy in which modules left at their defaults have an empty parameter map."""
    if isinstance(node, dict):
        return {
            key: {} if key == "plainParams" and value == "default" else _expanded(value)
            for key, value in node.items()
        }
    if isinstance(node, list) and any(isinstance(value, dict) for value in node[:1]):
        return [_expanded(value) for value in node]
    return node


def processor_tree(preset: Preset) -> dict[str, Any]:
    """The preset as Serum's audio half stores it. Keeps the version: Serum migrates old presets by it."""
    tree = {key: _expanded(value) for key, value in preset.tree.items() if key not in FILE_ONLY}
    for key, module in tree.items():
        kind = key.rstrip("0123456789")
        if kind != key and isinstance(module, dict):
            for name in FILE_ONLY_INSIDE.get(kind, ()):
                module.pop(name, None)
            if kind == "Arp":
                module.setdefault("activeClip", 0)
    return tree | {"component": "processor"}


def _juce_base64(data: bytes) -> str:
    """JUCE's own variant: a length prefix, its own alphabet and the lowest bit first."""
    parts = []
    for start in range(0, len(data), 3 << 20):  # a multiple of 3 bytes ends on a whole character
        bits = np.unpackbits(np.frombuffer(data, np.uint8)[start : start + (3 << 20)], bitorder="little")
        bits = np.concatenate([bits, np.zeros(-len(bits) % 6, np.uint8)]).reshape(-1, 6)
        parts.append(JUCE_ALPHABET[np.packbits(bits, axis=1, bitorder="little")[:, 0]].tobytes())
    return f"{len(data)}." + b"".join(parts).decode("ascii")


def plugin_state(preset: Preset) -> bytes:
    """The preset in the form a JUCE host hands to the VST3."""
    tree = processor_tree(preset)
    header = {key: tree[key] for key in ("component", "product", "productVersion", "url", "vendor", "version")}
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<VST3PluginState><IComponent>'
        f"{_juce_base64(pack(header, tree))}</IComponent></VST3PluginState>"
    ).encode()
    return b"VC2!" + len(xml).to_bytes(4, "little") + xml + b"\0"


def run_child(module: str, job: dict[str, Any], timeout: float) -> None:
    """Run one of our modules on a job in a process of its own, where Serum may crash."""
    if not PLUGIN.exists():
        raise PresetError(f"Serum 2 is not at {PLUGIN}; set SERUM2_VST3 to its .vst3")
    try:
        done = subprocess.run(
            [sys.executable, "-P", "-m", module], input=json.dumps(job), capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        raise PresetError(f"Serum did not finish within {timeout:g} s") from None
    if done.returncode < 0:
        raise PresetError("Serum crashed while loading or playing this sound")
    if done.returncode:
        raise PresetError("Serum could not play this sound: " + (done.stderr.strip().splitlines() or ["no reason given"])[-1])


def render(preset: Preset, notes: list[Note], seconds: float, output: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="ai-fl-") as folder:
        state = Path(folder) / "state"
        state.write_bytes(plugin_state(preset))
        job = {"state": str(state), "notes": [asdict(n) for n in notes], "seconds": seconds, "output": str(output)}
        run_child("ai_fl.serum.render", job, TIMEOUT)


def check(notes: list[Note]) -> None:
    for note in notes:
        if note.start < 0 or note.length <= 0 or not 0 < note.velocity <= 1:
            raise PresetError("a note needs start >= 0, length > 0 and velocity in 0..1")


def render_all(sounds: list[tuple[str, Preset]], notes: list[Note], tail: float, folder: Path) -> list[Path]:
    """Record every labelled preset playing the same notes into new files."""
    check(notes)
    seconds = max(note.start + note.length for note in notes) + tail
    if seconds > MAX_SECONDS:
        raise PresetError(f"at most {MAX_SECONDS} seconds can be recorded")
    folder.mkdir(parents=True, exist_ok=True)
    stamp, files = time.strftime("%Y-%m-%d %H.%M.%S"), []
    for number, (label, preset) in enumerate(sounds, 1):
        files.append(folder / f"{re.sub(r'[/:\\\x00-\x1f]', '-', label)[:80]} {stamp} {number}.wav")
        render(preset, notes, seconds, files[-1])
    return files


def open_plugin() -> Any:
    """For child processes only."""
    import pedalboard

    return pedalboard.VST3Plugin(str(PLUGIN), plugin_name="Serum 2")


def play(plugin: Any, state: bytes, notes: list[dict[str, Any]], seconds: float) -> np.ndarray:
    """(frames, 2) samples of these notes. Nothing of an earlier sound is left in them."""
    plugin.raw_state = state
    messages, following = [], {}
    for note in sorted(notes, key=lambda note: note["start"], reverse=True):
        pitch, start = note["pitch"], note["start"]
        if following.get(pitch) == start:
            continue
        # A release that comes with the next note of that pitch, or after it, would end that one.
        end = min(start + note["length"], following.get(pitch, math.inf) - 2 / RATE)
        following[pitch] = start
        messages.append((bytes([0x90, pitch, max(1, round(note["velocity"] * 127))]), start))
        messages.append((bytes([0x80, pitch, 0]), max(end, start)))
    messages.sort(key=lambda message: message[1])
    return plugin(messages, duration=seconds, sample_rate=RATE, num_channels=2, buffer_size=512).T


def _play(job: dict[str, Any]) -> None:
    import soundfile

    sound = play(open_plugin(), Path(job["state"]).read_bytes(), job["notes"], job["seconds"])
    soundfile.write(job["output"], sound, RATE, subtype="FLOAT")


if __name__ == "__main__":
    _play(json.load(sys.stdin))
