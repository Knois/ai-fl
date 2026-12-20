"""Renders a saved project to WAV with FL's own command line, in an FL instance of its own."""

from __future__ import annotations

import math
import os
import plistlib
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from . import flp
from .bridge import SETTINGS, FLError

# FL's command line breaks at spaces, so the project is reached through links in a folder without
# any. The folder stays the same because FL lists the rendered path in its recent files.
WORK = Path.home() / "Library/Caches/ai-fl/render"
OUTPUT = SETTINGS.parent / "Audio" / "Rendered" / "ai-fl"

POLL = 0.25
# FL may stay open after the last write (seen by others on macOS, not here).
IDLE_AFTER_WRITING = 60.0

# A channel alone, without the master's limiter, is often louder than a 16-bit WAV can hold.
HEADROOM = 12.0
# One step of a 16-bit WAV, after that headroom: whoever is below was muted somewhere.
SILENT = 10 ** (HEADROOM / 20) / 2**14


def _info(app: Path) -> dict[str, Any]:
    with (app / "Contents/Info.plist").open("rb") as file:
        return plistlib.load(file)


def executable() -> Path:
    """The newest installed FL Studio, or the one FL_STUDIO_APP points to."""
    chosen = os.environ.get("FL_STUDIO_APP")
    apps = [Path(chosen)] if chosen else list(Path("/Applications").glob("FL Studio*.app"))
    apps = [app for app in apps if (app / "Contents/Info.plist").is_file()]
    if not apps:
        raise FLError("FL Studio is not in /Applications; set FL_STUDIO_APP to its .app")

    def version(app: Path) -> list[int]:
        return [int(part) for part in _info(app)["CFBundleShortVersionString"].split(".") if part.isdigit()]

    app = max(apps, key=version)
    return app / "Contents/MacOS" / _info(app)["CFBundleExecutable"]


def _link(project: Path) -> Path:
    """Link the project and its neighbours, where FL looks for samples saved without a path."""
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    for entry in project.parent.iterdir():
        # FL writes autosaves to Backup and the result to project.wav: neither may reach the originals.
        if entry.name.lower() not in ("backup", "project.flp", "project.wav"):
            (WORK / entry.name).symlink_to(entry)
    link = WORK / "project.flp"
    link.symlink_to(project)
    return link


def _wait(process: subprocess.Popen[bytes], result: Path, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    written, written_at = 0, time.monotonic()
    try:
        while process.poll() is None:
            now = time.monotonic()
            size = result.stat().st_size if result.exists() else 0
            if size != written:
                written, written_at = size, now
            if written and now - written_at > IDLE_AFTER_WRITING:
                return
            if now > deadline:
                raise FLError(
                    f"FL Studio did not finish within {timeout / 60:.0f} min. "
                    "It may have been waiting in a dialog, for example about a missing plugin or sample."
                )
            time.sleep(POLL)
        if process.returncode:
            raise FLError(f"FL Studio stopped with code {process.returncode} while rendering")
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def render(project: Path, timeout: float) -> Path:
    """Render the file as last saved. Hold Bridge.exclusive() meanwhile."""
    project = project.expanduser().resolve()
    if project.suffix.lower() != ".flp" or not project.is_file():
        raise FLError(f"{project} is not an FL Studio project file")
    command = [str(executable()), "-R", str(_link(project)), "-Ewav"]
    result = WORK / "project.wav"
    try:
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _wait(process, result, timeout)
        if not result.is_file():
            raise FLError("FL Studio closed without rendering anything; check that it can open this project")
        OUTPUT.mkdir(parents=True, exist_ok=True)
        output = OUTPUT / f"{project.stem} {time.strftime('%Y-%m-%d %H.%M.%S')}.wav"
        shutil.move(result, output)
        return output
    finally:
        shutil.rmtree(WORK, ignore_errors=True)


def stems(project: Path, wanted: list[str] | None, timeout: float) -> list[dict[str, Any]]:
    """Render every channel that plays alone, or the named ones, at the level it enters the master with."""
    project = project.expanduser().resolve()
    found = flp.instruments(project)
    if not found:
        raise FLError(f"no channel plays in the Playlist of {project.name}")
    if missing := set(wanted or ()) - set(found.values()):
        raise FLError(f"no channel named {', '.join(sorted(missing))} plays; there are {', '.join(found.values())}")
    folder = OUTPUT / f"{project.stem} stems {time.strftime('%Y-%m-%d %H.%M.%S')}"
    result: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="ai-fl-") as work:
        for entry in project.parent.iterdir():
            (Path(work) / entry.name).symlink_to(entry)
        for index, name in found.items():
            if wanted and name not in wanted:
                continue
            try:
                samples, rate = _alone(project, Path(work), index, timeout)
            except FLError as exc:
                done = ", ".join(f"{stem['channel']}: {stem.get('file', 'silent')}" for stem in result)
                raise FLError(f"{name}: {exc}" + (f" Finished before that: {done}" if done else "")) from exc
            peak = float(np.abs(samples).max(initial=0))
            if peak < SILENT:
                result.append({"channel": name, "silent": True})
                continue
            folder.mkdir(parents=True, exist_ok=True)
            output = folder / f"{re.sub(r'[/:\\\x00-\x1f]', '-', name)[:80]} {index + 1}.wav"
            sf.write(output, samples, rate, subtype="FLOAT")
            result.append({"channel": name, "file": str(output), "peak_dbfs": round(20 * math.log10(peak), 1)})
    return result


def _alone(project: Path, work: Path, index: int, timeout: float) -> tuple[np.ndarray, int]:
    for quieter in (HEADROOM, 2 * HEADROOM):
        alone = work / f"ai-fl solo {index} {quieter:g}.flp"
        flp.solo(project, alone, index, quieter)
        wav = render(alone, timeout)
        samples, rate = sf.read(wav, dtype="float32", always_2d=True)
        wav.unlink()
        if np.abs(samples).max(initial=0) < 0.999:
            return samples * 10 ** (quieter / 20), rate
    raise FLError(f"this channel exceeds full scale by more than {2 * HEADROOM:g} dB; turn it down")
