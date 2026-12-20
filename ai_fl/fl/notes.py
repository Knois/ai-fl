"""Piano roll access.

FL exposes notes only to piano roll scripts, which it bars from files and
sockets, and it has no call that starts one. So a request is baked into one
script file, FL's "run last script again" shortcut runs it, and it reports back
through FL's hint bar, which the controller script can read. The user has to run
the script from the menu once per FL launch to make it the last one.

Between requests the file holds a version that only reads, so running it by hand
never repeats a change.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
import uuid
from collections.abc import Callable
from typing import Any

from .bridge import SETTINGS, STATE, FLError
from .desktop import osascript

SCRIPT = SETTINGS / "Piano roll scripts" / "AI FL Notes.pyscript"
ARMED = STATE / "armed"
MAX_NOTES = 4000

ARM_HELP = (
    "The note script has to be started by hand once per FL launch, or after you ran another piano roll "
    "script: open the piano roll menu and choose Tools > Scripting > AI FL Notes. That run only reads. "
    "Then repeat the request."
)

# Everything a note carries, so that undo brings notes back whole.
FIELDS = (
    "number", "time", "length", "velocity", "pan", "release", "color", "fcut", "fres",
    "pitchofs", "slide", "porta", "muted", "selected", "group", "repeats",
)

TEMPLATE = '''# Script.Name = "AI FL Notes"
# Written by ai-fl; edits are lost.
import json

import flpianoroll as flp

REQUEST = {request!r}
NOTES = {notes!r}
REPLACE = {replace!r}
IN_BEATS = {in_beats!r}

score = flp.score
fields = [name for name in {fields!r} if hasattr(flp.Note(), name)]
before = []
for index in range(score.noteCount):
    note = score.getNote(index)
    before.append([getattr(note, name) for name in fields])

# While notes are selected FL shows a script only those, so a change could lose the rest for good.
partial = any(row[fields.index("selected")] for row in before)
if NOTES is not None and not partial:
    if REPLACE:
        try:
            score.clearNotes(True)
        except TypeError:
            score.clearNotes()
    for row in NOTES:
        note = flp.Note()
        for name, value in row.items():
            if IN_BEATS and name in ("time", "length"):
                value = max(int(name == "length"), int(round(value * score.PPQ)))
            setattr(note, name, value)
        note.selected = False
        score.addNote(note)

answer = {{
    "ppq": score.PPQ, "fields": fields, "before": before, "partial": partial, "count": score.noteCount
}}
flp.Utils.ProgressMsg("AIFL " + REQUEST + " " + json.dumps(answer, separators=(",", ":")), 1, 1)
'''

# Checks that FL really is in front: the shortcut means something else elsewhere.
# Key code 16 is the Y key; keystroke "y" would miss it in a non-Latin layout.
PRESS = """
tell application id "com.image-line.flstudio" to activate
delay 0.3
tell application "System Events"
    if bundle identifier of (first application process whose frontmost is true) is not "com.image-line.flstudio" then
        error "FL Studio did not come to the front"
    end if
    key code 16 using {command down, option down}
end tell
"""

NAMES = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11}


def pitch(value: Any) -> int:
    """A MIDI number or a name in FL's octaves, where C5 is 60."""
    if isinstance(value, str) and (match := re.fullmatch(r"([a-gA-G])([#b]?)(-?\d+)", value.strip())):
        letter, accidental, octave = match.groups()
        value = NAMES[letter.lower()] + {"#": 1, "b": -1, "": 0}[accidental] + 12 * int(octave)
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 127:
        raise FLError(f"{value!r} is not a note: use 0..127 or a name like C5 (C5 is 60)")
    return value


def rows(notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Notes as the script takes them, with times still in beats."""
    result = []
    for note in notes:
        unknown = set(note) - {"pitch", "start", "length", "velocity", "pan", "slide", "porta"}
        if unknown:
            raise FLError(f"unknown note fields: {', '.join(sorted(unknown))}")
        try:
            start, length = float(note["start"]), float(note["length"])
            velocity, pan = float(note.get("velocity", 0.8)), float(note.get("pan", 0.5))
            number = pitch(note["pitch"])
        except KeyError as exc:
            raise FLError(f"a note needs {exc.args[0]}") from None
        if not (0 <= start < 1e5 and 0 < length < 1e5 and 0 <= velocity <= 1 and 0 <= pan <= 1):
            raise FLError(f"note out of range: {note}")
        row = {"number": number, "time": start, "length": length, "velocity": velocity, "pan": pan}
        result.append(row | {name: True for name in ("slide", "porta") if note.get(name)})
    if len(result) > MAX_NOTES:
        raise FLError(f"at most {MAX_NOTES} notes at once")
    return result


def readable(found: list[dict[str, Any]], ppq: int) -> list[dict[str, Any]]:
    notes = []
    for row in sorted(found, key=lambda row: (row["time"], row["number"])):
        note = {
            "pitch": row["number"],
            "start": round(row["time"] / ppq, 4),
            "length": round(row["length"] / ppq, 4),
            "velocity": round(row["velocity"], 2),
        }
        if abs(row["pan"] - 0.5) > 0.005:
            note["pan"] = round(row["pan"], 2)
        notes.append(note | {name: True for name in ("slide", "porta", "muted") if row.get(name)})
    return notes


def press_shortcut() -> None:
    osascript("-e", PRESS)


def fl_launch() -> str:
    """Identifies the running FL Studio process."""
    return subprocess.run(
        ["ps", "-Ao", "pid=,lstart=,ucomm="], capture_output=True, text=True, timeout=5
    ).stdout.partition("OsxFL")[0].rpartition("\n")[2].strip()


class NoteScript:
    def __init__(self, press: Any = press_shortcut, launch: Any = fl_launch, wait: float = 4.0) -> None:
        self._press = press
        self._launch = launch
        self._wait = wait
        self._idle = uuid.uuid4().hex

    def _save(self, request: str, notes: Any = None, replace: bool = False, in_beats: bool = False) -> None:
        SCRIPT.parent.mkdir(exist_ok=True)
        script = TEMPLATE.format(
            request=request, notes=notes, replace=replace, in_beats=in_beats, fields=FIELDS
        )
        SCRIPT.write_text(script, encoding="ascii")

    def _armed(self, report: Callable[[], str]) -> bool:
        """Whether our script was the last one we know to have run in this FL process.

        Without that the shortcut could run some other script on the user's notes.
        """
        if report().startswith(f"AIFL {self._idle} "):
            return True
        return ARMED.is_file() and ARMED.read_text() == self._launch()

    def run(
        self,
        report: Callable[[], str],
        notes: list[dict[str, Any]] | None = None,
        replace: bool = False,
        in_beats: bool = True,
    ) -> dict[str, Any]:
        """Read the open piano roll and, if notes are given, change it.

        report returns the last message a note script left in FL's hint bar.
        """
        if not self._armed(report):
            self._save(self._idle)
            raise FLError(ARM_HELP)
        request = uuid.uuid4().hex
        self._save(request, notes, replace, in_beats)
        try:
            self._press()
            deadline = time.monotonic() + self._wait
            while time.monotonic() < deadline:
                text = report()
                if text.startswith(f"AIFL {request} "):
                    ARMED.parent.mkdir(parents=True, exist_ok=True)
                    ARMED.write_text(self._launch())
                    answer = json.loads(text.split(" ", 2)[2])
                    answer["before"] = [
                        dict(zip(answer["fields"], row, strict=True)) for row in answer["before"]
                    ]
                    return answer
                time.sleep(0.1)
        finally:
            self._idle = uuid.uuid4().hex
            self._save(self._idle)
        ARMED.unlink(missing_ok=True)
        raise FLError(f"FL Studio did not run the note script; nothing should have changed. {ARM_HELP}")
