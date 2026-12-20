"""What the tools can do in the open FL Studio project.

Every change is read back and recorded, so that undo() can restore what it replaced.
"""

from __future__ import annotations

import difflib
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite, log10
from typing import Any

from .. import mix
from . import desktop
from .bridge import Bridge, FLError
from .desktop import Kind
from .knobs import Scale
from .notes import NoteScript, readable, rows

Call = list[Any]

SCAN_STEP = 256
LOAD_TIME = 60.0
LOOK_AGAIN = 0.3
ATTEMPTS = 3
# Pattern lengths are in steps, whatever the API documentation says.
STEPS_PER_BEAT = 4

# Arguments of plugins.getName: a preset name, and the number that stands for the current one.
PRESET_NAME, CURRENT = 6, -1
PLACEHOLDER = r"prog(ram)? ?\d+"

MARKERS = 200
# The unit for transport.getSongPos: ticks from the beginning.
SONG_TICKS = 2

# Where the parameters of a plugin start among FL's automatable controls.
CHANNEL_PLUGIN, MIXER_PLUGIN = 0x8000, 0x70008000

RECORD_HELP = (
    "FL Studio asked what to record, so nothing was recorded; the question is closed again. Once, in FL Studio: "
    "press the record button, tick 'Don't show this in the future', choose 'Notes and automation', press the "
    "record button again to switch it off, and repeat the request"
)
MASTER = 0
# Where the faders of the mixer are at 0 dB, and how far a send goes up.
UNITY, SEND_TOP = 0.8, 5.6
PIANO_ROLL = 3


@dataclass
class Plugin:
    index: int
    slot: int
    use_global: bool
    name: str

    @property
    def address(self) -> list[Any]:
        return [self.index, self.slot, self.use_global]


@dataclass
class Control:
    """Something that can be automated; positions are 0..1."""

    label: str
    event: int
    read: Callable[[], float]
    write: Callable[[float], None]
    position: Callable[[float | str], float]


@dataclass
class Change:
    label: str
    session: str | None
    restore: Callable[[], None]


class Studio:
    def __init__(
        self, bridge: Bridge | None = None, script: NoteScript | None = None, menu: Any = desktop
    ) -> None:
        self.bridge = bridge or Bridge()
        self.script = script or NoteScript()
        self.menu = menu
        self._changes: list[Change] = []
        self._params: dict[tuple[Any, ...], list[tuple[int, str]]] = {}

    # -- calls ---------------------------------------------------------------

    def _read(self, *calls: Call, soft: bool = False) -> list[Any]:
        return self.bridge.request("call", calls=calls, soft=soft)

    def _write(self, *calls: Call) -> None:
        self.bridge.request("call", calls=calls, write=True)

    def _change(self, label: str, calls: list[Call], restore: list[Call]) -> None:
        # Recorded first: if FL stops answering midway, the change is still undoable.
        self._record(label, lambda: self._write(*restore))
        self._write(*calls)

    def _record(self, label: str, restore: Callable[[], None]) -> None:
        self._changes.append(Change(label, self.bridge.session, restore))

    def _try(self, label: str, restore: Callable[[], None], attempt: Callable[[], None]) -> None:
        """Make a change that may turn out impossible; then everything goes back and nothing is recorded."""
        self._record(label, restore)
        try:
            attempt()
        except FLError:
            # When this fails too, the record stays for a later undo.
            restore()
            self._changes.pop()
            raise

    def _position(self) -> int:
        """Where the project is in FL's own undo history."""
        count, undone = self._read(["general", "getUndoHistoryCount", []], ["general", "getUndoHistoryLast", []])
        return count - undone

    def _record_in_fl(self, label: str, start: int, look: Callable[[], Any] = lambda: None) -> bool:
        """Let undo() step FL's own history back to start. False if FL kept no record.

        look() returns what the change shows as: the user may have undone it and changed something else.
        """
        end, shown = self._position(), look()
        if end <= start:
            return False

        def restore() -> None:
            if self._position() != end or look() != shown:
                self._changes.clear()
                raise FLError(f"the project was changed after '{label}', so take it back in FL Studio: Edit > Undo")
            self._step_back(end - start)

        self._record(label, restore)
        return True

    def _step_back(self, steps: int) -> None:
        for _ in range(steps):
            self._write(["general", "undoUp", []])

    def undo(self) -> dict[str, Any]:
        """Put back what the latest change replaced."""
        self.bridge.connect()
        self._changes = [c for c in self._changes if c.session == self.bridge.session]
        if not self._changes:
            raise FLError("nothing to undo in this project")
        change = self._changes[-1]
        change.restore()
        self._changes.remove(change)
        return {"undone": change.label, "left": len(self._changes)}

    # -- overview ------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        hello = self.bridge.connect()
        title, tempo, playing, song_mode, pattern, pattern_count, count, tracks = self._read(
            ["general", "getProjectTitle", []],
            ["mixer", "getCurrentTempo", []],
            ["transport", "isPlaying", []],
            ["transport", "getLoopMode", []],
            ["patterns", "patternNumber", []],
            ["patterns", "patternCount", []],
            ["channels", "channelCount", [True]],
            ["mixer", "trackCount", []],
            soft=True,
        )
        pattern_name = self._read(["patterns", "getPatternName", [pattern]])[0]
        return {
            "fl": hello["fl"],
            "project": title or "(untitled)",
            "tempo": tempo / 1000,
            "playing": bool(playing),
            "mode": "song" if song_mode else "pattern",
            "pattern": {"number": pattern, "name": pattern_name, "total": pattern_count},
            "channels": self._channels(0, count),
            "mixer": self._used_tracks(tracks),
        }

    def _channels(self, start: int, stop: int) -> list[dict[str, Any]]:
        span = [start, stop]
        columns = self._read(
            ["channels", "getChannelName", [None, True], span],
            ["channels", "getTargetFxTrack", [None, True], span],
            ["channels", "getChannelVolume", [None, 1, True], span],
            ["channels", "getChannelPan", [None, True], span],
            ["channels", "isChannelMuted", [None, True], span],
            ["plugins", "isValid", [None, -1, True], span],
            ["plugins", "getPluginName", [None, -1, 0, True], span],
            soft=True,
        )
        states = []
        for index, (name, track, volume, pan, muted, loaded, plugin) in enumerate(
            zip(*columns, strict=True), start
        ):
            state = {"channel": index + 1, "name": name, "mixer_track": track, "volume_db": _db(volume)}
            if loaded:
                state["plugin"] = plugin
            states.append(state | _extras(pan, muted))
        return states

    def _used_tracks(self, count: int) -> list[dict[str, Any]]:
        effects: dict[int, list[dict[str, Any]]] = {}
        for track, slot, name in self.bridge.request("effects"):
            effects.setdefault(track, []).append({"slot": slot + 1, "plugin": name})
        return [
            state | ({"effects": effects[state["track"]]} if state["track"] in effects else {})
            for state in self._tracks(0, count)
            if state["track"] == MASTER
            or state["track"] in effects
            or not re.fullmatch(r"Insert \d+|Current|", state["name"])
        ]

    def _tracks(self, start: int, stop: int) -> list[dict[str, Any]]:
        span = [start, stop]
        columns = self._read(
            ["mixer", "getTrackName", [None], span],
            ["mixer", "getTrackVolume", [None, 1], span],
            ["mixer", "getTrackPan", [None], span],
            ["mixer", "isTrackMuted", [None], span],
        )
        return [
            {"track": track, "name": name, "volume_db": _db(volume)} | _extras(pan, muted)
            for track, (name, volume, pan, muted) in enumerate(zip(*columns, strict=True), start)
        ]

    # -- transport and patterns ----------------------------------------------

    def transport(
        self, playing: bool | None = None, tempo: float | None = None, mode: str | None = None
    ) -> dict[str, Any]:
        now_playing, song_mode, old_tempo = self._read(
            ["transport", "isPlaying", []],
            ["transport", "getLoopMode", []],
            ["mixer", "getCurrentTempo", []],
        )
        if tempo is not None:
            if not 10 <= tempo <= 522:
                raise FLError("tempo must be 10..522 BPM")
            event, update, control = self._read(
                ["midi", "REC_Tempo", []], ["midi", "REC_UpdateValue", []], ["midi", "REC_UpdateControl", []]
            )
            setter = ["general", "processRECEvent"]
            self._change(
                f"tempo {tempo:g}",
                [[*setter, [event, round(tempo * 1000), update | control]]],
                [[*setter, [event, round(old_tempo), update | control]]],
            )
        if mode is not None and (mode == "song") != bool(song_mode):
            self._write(["transport", "setLoopMode", []])
        if playing is not None and playing != bool(now_playing):
            self._write(["transport", "start" if playing else "stop", []])
        now_playing, song_mode, old_tempo = self._read(
            ["transport", "isPlaying", []],
            ["transport", "getLoopMode", []],
            ["mixer", "getCurrentTempo", []],
        )
        return {
            "playing": bool(now_playing),
            "tempo": old_tempo / 1000,
            "mode": "song" if song_mode else "pattern",
        }

    def pattern(
        self, number: int | None = None, new: bool = False, name: str | None = None, beats: int | None = None
    ) -> dict[str, Any]:
        current, count, highest = self._read(
            ["patterns", "patternNumber", []], ["patterns", "patternCount", []], ["patterns", "patternMax", []]
        )
        if new:
            # Patterns may have gaps, so look a little past their count.
            last = min(highest, count + 50)
            empty = self._read(["patterns", "isPatternDefault", [None], [1, last + 1]])[0]
            number = next((i for i, free in enumerate(empty, 1) if free), None)
            if number is None:
                raise FLError("the project has no free pattern left")
        target = number or current
        if not 1 <= target <= highest:
            raise FLError(f"patterns are numbered 1..{highest}")
        if target != current:
            self._write(["patterns", "jumpToPattern", [target]])
        old_name, old_length = self._read(
            ["patterns", "getPatternName", [target]], ["patterns", "getPatternLength", [target]]
        )
        calls, restore = [], []
        if name is not None:
            calls.append(["patterns", "setPatternName", [target, name]])
            restore.append(["patterns", "setPatternName", [target, old_name]])
        if beats is not None:
            calls.append(["patterns", "setPatternLength", [target, beats * STEPS_PER_BEAT]])
            restore.append(["patterns", "setPatternLength", [target, old_length]])
        if calls:
            self._change(f"pattern {target}", calls, restore)
        shown, length = self._read(
            ["patterns", "getPatternName", [target]], ["patterns", "getPatternLength", [target]]
        )
        return {"number": target, "name": shown, "beats": length / STEPS_PER_BEAT}

    # -- channels and mixer --------------------------------------------------

    def channel_index(self, channel: int | str) -> int:
        count = self._read(["channels", "channelCount", [True]])[0]
        if isinstance(channel, int):
            if not 1 <= channel <= count:
                raise FLError(f"channels are numbered 1..{count}")
            return channel - 1
        names = self._read(["channels", "getChannelName", [None, True], [0, count]])[0]
        return _pick(channel, names, "channel")

    def set_channel(
        self,
        channel: int | str,
        name: str | None = None,
        volume_db: float | None = None,
        pan: float | None = None,
        mute: bool | None = None,
        mixer_track: int | None = None,
    ) -> dict[str, Any]:
        i = self.channel_index(channel)
        old = self._read(
            ["channels", "getChannelName", [i, True]],
            ["channels", "getChannelPan", [i, True]],
            ["channels", "isChannelMuted", [i, True]],
            ["channels", "getTargetFxTrack", [i, True]],
        )
        setters: list[tuple[Any, Callable[[Any], Call]]] = [
            (name, lambda v: ["channels", "setChannelName", [i, v, True]]),
            (_pan(pan), lambda v: ["channels", "setChannelPan", [i, v, 0, True]]),
            (mute, lambda v: ["channels", "muteChannel", [i, int(v), True]]),
            (mixer_track, lambda v: ["channels", "setTargetFxTrack", [i, v, True]]),
        ]
        self._apply(f"channel {i + 1}", setters, old)
        if volume_db is not None:
            self._volume(
                f"channel {i + 1} volume",
                volume_db,
                lambda mode: ["channels", "getChannelVolume", [i, mode, True]],
                lambda v: ["channels", "setChannelVolume", [i, v, 0, True]],
            )
        return self._channels(i, i + 1)[0]

    def set_mixer_track(
        self,
        track: int,
        name: str | None = None,
        volume_db: float | None = None,
        pan: float | None = None,
        mute: bool | None = None,
        sends: dict[int, bool | float] | None = None,
    ) -> dict[str, Any]:
        old = self._read(
            ["mixer", "getTrackName", [track]],
            ["mixer", "getTrackPan", [track]],
            ["mixer", "isTrackMuted", [track]],
        )
        setters: list[tuple[Any, Callable[[Any], Call]]] = [
            (name, lambda v: ["mixer", "setTrackName", [track, v]]),
            (_pan(pan), lambda v: ["mixer", "setTrackPan", [track, v, 0]]),
            (mute, lambda v: ["mixer", "muteTrack", [track, int(v)]]),
        ]
        # First what may be refused.
        if sends:
            self._route(track, sends)
        self._apply(f"mixer track {track}", setters, old)
        if volume_db is not None:
            self._volume(
                f"mixer track {track} volume",
                volume_db,
                lambda mode: ["mixer", "getTrackVolume", [track, mode]],
                lambda v: ["mixer", "setTrackVolume", [track, v, 0]],
            )
        return self._tracks(track, track + 1)[0] | {"sends": self._sends(track)}

    def _sends(self, track: int) -> dict[int, float | None]:
        """The tracks this one goes to, with the level in dB."""
        span = [0, self._read(["mixer", "trackCount", []])[0]]
        active, levels = self._read(
            ["mixer", "getRouteSendActive", [track, None], span],
            ["mixer", "getRouteToLevel", [track, None], span],
            soft=True,
        )
        return {to: _db(mix.knob_db(level / UNITY)) for to, (on, level) in enumerate(zip(active, levels)) if on}

    def _route(self, track: int, sends: dict[int, bool | float]) -> None:
        count = self._read(["mixer", "trackCount", []])[0]
        wanted: list[tuple[int, int, float | None]] = []
        for to, value in sends.items():
            if not 0 <= to < count or to == track:
                raise FLError(f"mixer track {track} cannot send to {to}; the others are numbered 0..{count - 1}")
            if isinstance(value, bool):
                wanted.append((to, int(value), None))
            elif value > SEND_TOP:
                raise FLError(f"a send goes up to {SEND_TOP} dB")
            else:
                wanted.append((to, 1, UNITY * mix.knob(value)))

        def look() -> list[tuple[int, float | None]]:
            # A route that is off has no level: asking for it is an error.
            active, levels = (
                self._read(*(["mixer", getter, [track, to]] for to in sends), soft=True)
                for getter in ("getRouteSendActive", "getRouteToLevel")
            )
            return list(zip(active, levels))

        def write(rows: list[tuple[int, int, float | None]]) -> None:
            self._write(*(["mixer", "setRouteTo", [track, to, on, True]] for to, on, _ in rows))
            there = [on for on, _ in look()]
            levels = [(to, level) for (to, on, level), now in zip(rows, there) if on and now and level is not None]
            if levels:
                self._write(*(["mixer", "setRouteToLevel", [track, *pair]] for pair in levels))

        def change() -> None:
            write(wanted)
            for (to, on, level), (active, shown) in zip(wanted, look()):
                if bool(active) != bool(on):
                    raise FLError(
                        f"FL Studio did not switch the route from mixer track {track} to {to}; it refuses one that leads back"
                    )
                if level is not None and abs(shown - level) > 0.01:
                    raise FLError(f"FL Studio did not take the level of the send from mixer track {track} to {to}")

        # What stays as it is, the level of a route that is only switched on, is the user's to change meanwhile.
        old = [
            (to, on, None if on and sends[to] is True else level) for to, (on, level) in zip(sends, look(), strict=True)
        ]
        self._try(f"mixer track {track} sends", lambda: write(old), change)

    def effect_slot(
        self, track: int, slot: int, on: bool | None = None, mixed: float | None = None
    ) -> dict[str, Any]:
        """Switch an effect on or off and blend it with the dry sound."""
        plugin, place = self.plugin(track=track, slot=slot), [track, slot - 1]
        look = [["mixer", "getPluginMuteState", place], ["mixer", "getPluginMixLevel", place]]
        base, plug, update, control = self._read(
            ["midi", "REC_Plug_Mute", []], ["mixer", "getTrackPluginId", place],
            ["midi", "REC_UpdateValue", []], ["midi", "REC_UpdateControl", []],
        )  # fmt: skip

        def write(active: bool | None, level: float | None) -> None:
            if active is not None:
                # mixer.setPluginMuteState switches off whatever it is given.
                self._write(["general", "processRECEvent", [base + plug, int(active), update | control]])
            if level is not None:
                self._write(["mixer", "setPluginMixLevel", [*place, level]])

        def change() -> None:
            write(on, mixed)
            now, level = self._read(*look)
            if (on is not None and bool(now) != on) or (mixed is not None and abs(level - mixed) > 0.01):
                raise FLError(f"FL Studio did not change the slot of {plugin.name} on mixer track {track}")

        if on is not None or mixed is not None:
            was, before = self._read(*look)
            old = None if on is None else bool(was), None if mixed is None else before
            self._try(f"{plugin.name} on mixer track {track}", lambda: write(*old), change)
        active, level = self._read(*look)
        return {"track": track, "slot": slot, "plugin": plugin.name, "on": bool(active), "mix": round(level, 3)}

    def _apply(
        self, label: str, setters: list[tuple[Any, Callable[[Any], Call]]], old: list[Any]
    ) -> None:
        wanted = [(make(new), make(was)) for (new, make), was in zip(setters, old, strict=True) if new is not None]
        if wanted:
            self._change(label, [do for do, _ in wanted], [back for _, back in wanted])

    def _volume(
        self, label: str, target: float, read: Callable[[int], Call], write: Callable[[float], Call]
    ) -> None:
        start = self._read(read(0))[0]
        self._try(
            label,
            lambda: self._write(write(start)),
            lambda: self._seek(
                target,
                lambda v: self._write(write(v)),
                lambda: self._read(read(1))[0],
                tolerance=0.1,
                label=f"{label} {target:g} dB",
            ),
        )

    # -- plugins -------------------------------------------------------------

    def add_plugin(self, name: str, track: int | None = None) -> dict[str, Any]:
        """Add an instrument on a new channel, or an effect to a mixer track."""
        kind: Kind = "instrument" if track is None else "effect"
        names = self.menu.offered(kind)
        wanted = next((n for n in names if _plain(n) == _plain(name)), None)
        if wanted is None:
            close = difflib.get_close_matches(name, names, 5, 0.4)
            raise FLError(
                f"{name!r} is not among the {kind}s in FL's Add menu"
                + (f"; similar: {', '.join(close)}" if close else "")
                + ". The menu lists the favorites of FL's plugin database"
            )
        if not self.bridge.connect()["editable"]:
            raise FLError("FL Studio is busy: close the open dialog or menu and try again")
        if track is None:
            self.menu.to_front()
            return self._added_channel(*self._press_add(kind, wanted, self._rack))
        for _ in range(ATTEMPTS):
            # When FL gets the focus it selects the track of the plugin window in front. That can happen
            # once more before the press, and the effect lands there.
            self.menu.to_front()
            self._write(["mixer", "setActiveTrack", [track]])
            if self._read(["mixer", "trackNumber", []])[0] != track:
                raise FLError(f"FL Studio did not select mixer track {track}")
            place, slot, name, start = self._added_effect(*self._press_add(kind, wanted, self._effects))
            recorded = self._record_in_fl(f"add {name} to track {place}", start, self._effects)
            if place == track:
                return {"track": place, "slot": slot + 1, "plugin": name}
            if not recorded:
                raise FLError(f"{name} landed on mixer track {place}, slot {slot + 1}, instead of track {track}")
            self.undo()
        raise FLError(f"{name} kept landing on mixer track {place}, not {track}, and was removed again")

    def _press_add(
        self, kind: Kind, wanted: str, look: Callable[..., list[Any]]
    ) -> tuple[list[Any], list[Any], int]:
        """Press the menu item; returns what look() showed before and after, and FL's history before."""
        before, start = look(), self._position()
        self.menu.add(kind, wanted)
        # Without its own long wait the bridge would take a loading FL for a dead one.
        deadline = time.monotonic() + LOAD_TIME
        while (after := look(LOAD_TIME)) == before:
            if time.monotonic() > deadline:
                raise FLError(f"{wanted} did not appear within {LOAD_TIME:.0f} s; check fl_status before another try")
            time.sleep(LOOK_AGAIN)
        return before, after, start

    def _rack(self, wait: float | None = None) -> list[Any]:
        count = self.bridge.request("call", wait=wait, calls=[["channels", "channelCount", [True]]])[0]
        span = [0, count]
        return list(
            zip(
                *self._read(
                    ["channels", "getChannelName", [None, True], span],
                    ["plugins", "getPluginName", [None, -1, 0, True], span],
                    soft=True,
                ),
                strict=True,
            )
        )

    def _effects(self, wait: float | None = None) -> list[Any]:
        return self.bridge.request("effects", wait=wait)

    def _added_channel(self, before: list[Any], after: list[Any], start: int) -> dict[str, Any]:
        places = [i for i in range(len(after)) if after[:i] + after[i + 1 :] == before]
        if not places:
            raise FLError("the channels changed in another way than by one new plugin; look at fl_status")
        # Next to a channel of the same name there are several candidates; FL selects the new one.
        selected = self._read(["channels", "selectedChannel", [False, 0, True]])[0]
        place = selected if selected in places else places[-1]
        recorded = self._record_in_fl(f"add {after[place][1] or after[place][0]}", start, self._rack)
        if not recorded and place < len(before):
            # The channels behind it got new numbers, which earlier changes still refer to.
            self._changes.clear()
        return self._channels(place, place + 1)[0]

    def _added_effect(self, before: list[Any], after: list[Any], start: int) -> tuple[int, int, str, int]:
        new = [effect for effect in after if effect not in before]
        if len(new) != 1 or len(after) != len(before) + 1:
            raise FLError("the mixer changed in another way than by one new effect; look at fl_status")
        place, slot, name = new[0]
        return place, slot, name, start

    def presets(
        self, plugin: Plugin, query: str = "", select: int | str | None = None, limit: int = 100
    ) -> dict[str, Any]:
        """The presets a plugin shows to FL; select steps to one of them."""
        count = self._read(["plugins", "getPresetCount", plugin.address], soft=True)[0] or 0
        names = self._preset_names(plugin, 0, count)
        if not names or all(re.fullmatch(PLACEHOLDER, name.strip(), re.IGNORECASE) for name in names):
            raise FLError(f"{plugin.name} keeps its presets in its own browser, where FL Studio cannot reach them")
        result: dict[str, Any] = {"plugin": plugin.name}
        if select is not None:
            result["undoable"] = self._select_preset(plugin, names, select)
        result["current"] = self._preset_names(plugin, CURRENT, CURRENT + 1)[0] or None
        if select is None:
            hits = [(n, name) for n, name in enumerate(names, 1) if query.lower() in name.lower()]
            result |= {"total": len(hits), "presets": [{"number": n, "name": name} for n, name in hits[:limit]]}
        return result

    def _preset_names(self, plugin: Plugin, start: int, stop: int) -> list[str]:
        found: list[str] = []
        for low in range(start, stop, SCAN_STEP):
            address = [plugin.index, plugin.slot, PRESET_NAME, None, plugin.use_global]
            span = [low, min(low + SCAN_STEP, stop)]
            found += self._read(["plugins", "getName", address, span], soft=True)[0]
        return [name or "" for name in found]

    def _select_preset(self, plugin: Plugin, names: list[str], select: int | str) -> bool:
        if isinstance(select, int) and not 1 <= select <= len(names):
            raise FLError(f"presets are numbered 1..{len(names)}")
        target = select - 1 if isinstance(select, int) else _pick(select, names, "preset")

        def current() -> str:
            return self._preset_names(plugin, CURRENT, CURRENT + 1)[0]

        start = self._position()
        channel = [plugin.index, True] if plugin.use_global else None
        label = self._read(["channels", "getChannelName", channel])[0] if channel else None
        ahead = (target - names.index(current())) % len(names) if current() in names else 0
        step = "prevPreset" if ahead > len(names) / 2 else "nextPreset"
        for _ in range(len(names) + 1):
            if current() == names[target]:
                break
            self._write(["plugins", step, plugin.address])
        else:
            raise FLError(f"{plugin.name} did not switch to {names[target]!r}; it shows {current()!r}")
        if channel and self._read(["channels", "getChannelName", channel])[0] != label:
            # FL names the channel after the preset, but the tools find channels by name.
            self._write(["channels", "setChannelName", [plugin.index, label, True]])
        return self._record_in_fl(f"{plugin.name} preset {names[target]}", start, current)

    def plugin(
        self, channel: int | str | None = None, track: int | None = None, slot: int | None = None
    ) -> Plugin:
        if (channel is None) == (track is None):
            raise FLError("name the plugin by channel, or by mixer track and slot")
        if channel is not None:
            address = [self.channel_index(channel), -1, True]
        elif slot is None:
            raise FLError("an effect needs a slot (1 is the top one)")
        else:
            address = [track, slot - 1, False]
        valid, name = self._read(
            ["plugins", "isValid", address],
            ["plugins", "getPluginName", [*address[:2], 0, address[2]]],
            soft=True,
        )
        if not valid:
            raise FLError("there is no plugin there; look at fl_status")
        return Plugin(*address, name=name)

    def _names(self, plugin: Plugin) -> list[tuple[int, str]]:
        key = self.bridge.session, *plugin.address, plugin.name
        if key not in self._params:
            found: list[tuple[int, str]] = []
            start, more = 0, True
            while more:
                page = self.bridge.request(
                    "params", plugin=plugin.address, start=start, stop=start + SCAN_STEP
                )
                found += [(number, name) for number, name in page["params"]]
                start, more = start + SCAN_STEP, page["more"]
            self._params[key] = found
        return self._params[key]

    def _values(self, plugin: Plugin, numbers: list[int]) -> list[tuple[float, str]]:
        found = self.bridge.request("values", plugin=plugin.address, numbers=numbers)
        return [(value, text.strip()) for value, text in found]

    def parameters(self, plugin: Plugin, query: str = "", limit: int = 60) -> dict[str, Any]:
        words = query.lower().split()
        hits = [(n, name) for n, name in self._names(plugin) if all(w in name.lower() for w in words)]
        shown = hits[:limit]
        values = self._values(plugin, [number for number, _ in shown])
        return {
            "plugin": plugin.name,
            "total": len(hits),
            "parameters": [
                {"id": number, "name": name, "value": round(value, 4) if isfinite(value) else None, "shows": text}
                for (number, name), (value, text) in zip(shown, values, strict=True)
            ],
        }

    def _parameter(self, plugin: Plugin, name: str) -> tuple[int, str]:
        known = self._names(plugin)
        if name.lstrip("#").isdigit():
            wanted = int(name.lstrip("#"))
            return next(((n, text) for n, text in known if n == wanted), None) or _missing(name, known)
        exact = [item for item in known if item[1].lower() == name.lower()]
        hits = exact or [item for item in known if name.lower() in item[1].lower()]
        if len(hits) == 1:
            return hits[0]
        if not hits:
            return _missing(name, known)
        options = ", ".join(f"{text} (id {number})" for number, text in hits[:15])
        raise FLError(f"{name!r} matches several parameters: {options}. Use an id")

    def set_parameters(self, plugin: Plugin, values: dict[str, float | str]) -> dict[str, Any]:
        """Set knobs to a 0..1 position or to the text they should show, e.g. '800 Hz' or 'Low 24'."""
        chosen = [(*self._parameter(plugin, name), value) for name, value in values.items()]
        for _, name, value in chosen:
            if not isinstance(value, str) and not 0 <= value <= 1:
                raise FLError(f"{name}: a number is a knob position 0..1; for units pass text like '{value:g} Hz'")
        before = self._values(plugin, [number for number, _, _ in chosen])
        for (_, name, _), (old, _) in zip(chosen, before, strict=True):
            if not isfinite(old):
                raise FLError(f"{plugin.name} does not tell where {name} is, so it could not be put back")
        index, slot, use_global = plugin.address

        def knob(number: int, value: float) -> Call:
            return ["plugins", "setParamValue", [value, number, index, slot, 0, use_global]]

        restore = [knob(number, old) for (number, _, _), (old, _) in zip(chosen, before, strict=True)]
        plain = [knob(number, float(value)) for number, _, value in chosen if not isinstance(value, str)]

        def turn() -> None:
            if plain:
                self._write(*plain)
            for number, name, value in chosen:
                if isinstance(value, str):
                    self._show(plugin, number, name, value, lambda v, n=number: self._write(knob(n, v)))

        self._try(
            f"{plugin.name}: {', '.join(name for _, name, _ in chosen)}",
            lambda: self._write(*restore),
            turn,
        )
        after = self._values(plugin, [number for number, _, _ in chosen])
        report = []
        for (_, name, value), (old, was), (new, now) in zip(chosen, before, after, strict=True):
            row: dict[str, Any] = {"name": name, "was": was or round(old, 4), "now": now or round(new, 4)}
            if not isinstance(value, str) and abs(new - value) > 0.01:
                row["warning"] = "the plugin moved the knob to its nearest step or ignored the change"
            report.append(row)
        return {"plugin": plugin.name, "changed": report}

    def _show(
        self, plugin: Plugin, number: int, name: str, text: str, write: Callable[[float], None]
    ) -> None:
        shown = lambda: self._values(plugin, [number])[0][1]  # noqa: E731
        seen: dict[float, str] = {}
        # Both ends, then ever finer steps: most numbers lie between the ends, and switches have few positions.
        for steps in (1, 4, 16, 128):
            for position in (step / steps for step in range(steps + 1)):
                if position not in seen:
                    write(position)
                    seen[position] = shown()
            scale = Scale(name, sorted(seen.items()))
            try:
                self._go_to(scale, text, write, shown)
                return
            except FLError:
                if steps == 128 or (steps >= 16 and (not any(seen.values()) or scale.settled(text))):
                    raise

    def _go_to(
        self, scale: Scale, text: str, write: Callable[[float], None], shown: Callable[[], str]
    ) -> None:
        """Set a knob to what it shows somewhere, going by the positions that are known so far."""
        low, high = scale.find(text)
        if low == high:
            write(low)
            # Two known positions that show the same may have something else between them.
            if not scale.matches(now := shown(), text):
                raise FLError(f"{scale.name} shows {now!r} where {text} was expected")
            return
        target = scale.target(text)

        def read() -> float:
            now = shown()
            value = scale.read(now, target)
            if value is None:
                raise FLError(f"{scale.name} shows {now!r} where {text} was expected")
            return value

        tolerance = abs(target.number) * 0.01 + 1e-3
        self._seek(target.number, write, read, tolerance, f"{scale.name} {text}", (low, high))

    @staticmethod
    def _seek(
        target: float,
        write: Callable[[float], None],
        read: Callable[[], float],
        tolerance: float,
        label: str,
        between: tuple[float, float] = (0.0, 1.0),
    ) -> None:
        """Find the knob position whose reading is the target, by bisection."""
        ends = []
        for position in between:
            write(position)
            ends.append(read())
        rising = ends[1] >= ends[0]
        if not min(ends) - tolerance <= target <= max(ends) + tolerance:
            raise FLError(f"{label} is out of reach: the range is {min(ends):g}..{max(ends):g}")
        low, high, best = *between, (float("inf"), 0.0)
        for _ in range(18):
            middle = (low + high) / 2
            write(middle)
            now = read()
            best = min(best, (abs(now - target), middle))
            if best[0] <= tolerance / 4:
                break
            if (now < target) == rising:
                low = middle
            else:
                high = middle
        write(best[1])
        if best[0] > tolerance * 5:
            raise FLError(f"{label} could not be reached; the closest was off by {best[0]:g}")

    # -- playlist ------------------------------------------------------------

    def playlist(self) -> dict[str, Any]:
        """Markers in order, and the Playlist tracks that have a name of their own or are muted."""
        count = self._read(["playlist", "trackCount", []])[0]
        span = [1, count + 1]
        columns = self._read(
            ["playlist", "getTrackName", [None], span],
            ["playlist", "getTrackColor", [None], span],
            ["playlist", "isTrackMuted", [None], span],
        )
        tracks = [
            {"track": n, "name": name, "color": _hex(color)} | _extras(None, muted)
            for n, (name, color, muted) in enumerate(zip(*columns, strict=True), 1)
            if muted or name != f"Track {n}"
        ]
        return {"markers": self._markers(), "track_count": count, "tracks": tracks}

    def set_playlist_track(
        self, track: int, name: str | None = None, color: str | None = None, mute: bool | None = None
    ) -> dict[str, Any]:
        count = self._read(["playlist", "trackCount", []])[0]
        if not 1 <= track <= count:
            raise FLError(f"Playlist tracks are numbered 1..{count}")
        if color is not None and not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise FLError("write a color as #RRGGBB")
        look: list[Call] = [
            ["playlist", "getTrackName", [track]],
            ["playlist", "getTrackColor", [track]],
            ["playlist", "isTrackMuted", [track]],
        ]
        old = self._read(*look)
        setters: list[tuple[Any, Callable[[Any], Call]]] = [
            # An empty name brings the default one back.
            (name, lambda v: ["playlist", "setTrackName", [track, "" if v == f"Track {track}" else v]]),
            (color and int(color[1:], 16), lambda v: ["playlist", "setTrackColor", [track, v]]),
            (mute, lambda v: ["playlist", "muteTrack", [track, int(v)]]),
        ]
        self._apply(f"Playlist track {track}", setters, old)
        shown, now, muted = self._read(*look)
        return {"track": track, "name": shown, "color": _hex(now)} | _extras(None, muted)

    def _markers(self) -> list[str]:
        names = self._read(["arrangement", "getMarkerName", [None], [0, MARKERS]], soft=True)[0]
        return [name for name in names if name]

    def add_markers(self, markers: list[tuple[float, str]]) -> dict[str, Any]:
        """Add named markers at bars counted from 1."""
        for bar, name in markers:
            if bar < 1 or not name.strip():
                raise FLError("a marker needs a name and a bar counted from 1")
        before, start = self._markers(), self._position()
        bar_ticks = self._read(["general", "getRecPPB", []])[0]
        self._write(
            *(["arrangement", "addAutoTimeMarker", [round((bar - 1) * bar_ticks), name]] for bar, name in markers)
        )
        after = self._markers()
        undoable = self._record_in_fl(f"{len(markers)} markers", start, self._markers)
        if len(after) != len(before) + len(markers):
            raise FLError(f"FL Studio shows these markers now: {', '.join(after) or 'none'}")
        return {"markers": after, "undoable": undoable}

    # -- levels and automation -----------------------------------------------

    def watch_peaks(self, seconds: float, play: bool) -> dict[str, Any]:
        """The highest level of every mixer track while the project plays."""
        started = not self._read(["transport", "isPlaying", []])[0]
        if started and not play:
            raise FLError("nothing is playing; start playback or pass play=true")
        if started:
            self._write(["transport", "start", []])
        try:
            self.bridge.request("peaks", run=True)
            time.sleep(seconds)
            peaks = self.bridge.request("peaks", run=False)
        finally:
            if started:
                self._write(["transport", "stop", []])
        names = self._read(["mixer", "getTrackName", [None], [0, len(peaks)]])[0]
        rows = [
            {"track": track, "name": name, "peak_db": round(20 * log10(peak), 1)} | ({"over": True} if peak > 1 else {})
            for track, (name, peak) in enumerate(zip(names, peaks, strict=True))
            if peak > 1e-4
        ]
        return {"seconds": seconds, "tracks": sorted(rows, key=lambda row: -row["peak_db"])}

    def automate(
        self,
        control: str,
        points: list[tuple[float, float | str]],
        channel: int | str | None = None,
        track: int | None = None,
        slot: int | None = None,
        pattern: int | None = None,
    ) -> dict[str, Any]:
        """Record a curve of [beat, value] points for one control into a pattern, then play it back to check."""
        beats = [beat for beat, _ in points]
        if len(points) < 2 or beats != sorted(set(beats)) or beats[0] < 0:
            raise FLError("give at least two points with growing beats, the first one at 0 or later")
        playing, recording, song_mode = self._read(
            ["transport", "isPlaying", []], ["transport", "isRecording", []], ["transport", "getLoopMode", []]
        )
        if playing or recording:
            raise FLError("stop playback and recording first")
        target = self._control(control, channel, track, slot)
        length = self.pattern(pattern)
        if beats[-1] > length["beats"]:
            raise FLError(f"pattern {length['number']} is {length['beats']:g} beats long; lengthen it with fl_pattern")

        original, start = target.read(), self._position()
        try:
            levels = [target.position(value) for _, value in points]
            quarter = self._read(["general", "getRecPPQ", []])[0]
            curve = [[round(beat * quarter), level] for beat, level in zip(beats, levels, strict=True)]
            if song_mode:
                self._write(["transport", "setLoopMode", []])
            self._record_curve(target, curve)
            target.write(original)
            if self._follow(target, curve) > 0.1:
                raise FLError(
                    f"{target.label} did not follow when the pattern was played back. Right-click FL's record button "
                    "and make sure 'Automation' is ticked"
                )
        except FLError:
            self._step_back(self._position() - start)
            raise
        finally:
            if song_mode and not self._read(["transport", "getLoopMode", []])[0]:
                self._write(["transport", "setLoopMode", []])
            target.write(original)
        undoable = self._record_in_fl(f"automation of {target.label}", start)
        return {"automated": target.label, "pattern": length["number"], "beats": beats[-1], "undoable": undoable}

    def _control(self, name: str, channel: int | str | None, track: int | None, slot: int | None) -> Control:
        own = name.lower().strip()
        if track is not None and slot is None:
            if own not in ("volume", "pan"):
                raise FLError("a mixer track has volume and pan; for an effect give its slot too")
            base, plug = self._read(["midi", "REC_Mixer_Vol", []], ["mixer", "getTrackPluginId", [track, 0]])
            getter, setter = ["mixer", f"getTrack{own.title()}", [track]], ["mixer", f"setTrack{own.title()}"]
            return self._strip(f"{own} of mixer track {track}", own, base + plug, getter, setter, [track], [0])
        if channel is not None and own in ("channel volume", "channel pan"):
            i, own = self.channel_index(channel), own.split()[1]
            event = self._read(["channels", "getRecEventId", [i, True]])[0]
            getter, setter = ["channels", f"getChannel{own.title()}", [i]], ["channels", f"setChannel{own.title()}"]
            getter[2] += [0, True] if own == "volume" else [True]
            return self._strip(f"{own} of channel {i + 1}", own, event, getter, setter, [i], [0, True])

        plugin = self.plugin(channel, track, slot)
        number, shown = self._parameter(plugin, name)
        if plugin.use_global:
            base = CHANNEL_PLUGIN + self._read(["channels", "getRecEventId", [plugin.index, True]])[0]
        else:
            base = MIXER_PLUGIN + self._read(["mixer", "getTrackPluginId", [plugin.index, plugin.slot]])[0]

        def read() -> float:
            return self._values(plugin, [number])[0][0]

        def write(value: float) -> None:
            call = [value, number, plugin.index, plugin.slot, 0, plugin.use_global]
            self._write(["plugins", "setParamValue", call])

        def position(value: float | str) -> float:
            if isinstance(value, str):
                self._show(plugin, number, shown, value, write)
                return read()
            return _knob(value)

        return Control(f"{plugin.name} {shown}", base + number, read, write, position)

    def _strip(
        self, label: str, own: str, event: int, getter: Call, setter: Call, where: list[Any], flags: list[Any]
    ) -> Control:
        """Volume or pan of a channel or mixer track; pan is -1..1 in FL and 0..1 here."""
        low, size = (-1, 2) if own == "pan" else (0, 1)

        def position(value: float | str) -> float:
            if isinstance(value, str):
                raise FLError(f"give the {own} as numbers 0..1" + ("; 0.8 is 0 dB" if own == "volume" else ""))
            return _knob(value)

        return Control(
            label,
            event + (1 if own == "pan" else 0),
            lambda: (self._read(getter)[0] - low) / size,
            lambda value: self._write([*setter, [*where, value * size + low, *flags]]),
            position,
        )

    def _record_curve(self, target: Control, curve: list[list[float]]) -> None:
        tempo = self._read(
            ["mixer", "getCurrentTempo", []], ["transport", "setSongPos", [0, SONG_TICKS]], ["transport", "record", []]
        )[0]
        try:
            time.sleep(LOOK_AGAIN)
            if not self._read(["general", "safeToEdit", []])[0] and self.menu.close_dialog("Recording"):
                raise FLError(RECORD_HELP)
            self.bridge.request("curve", event=target.event, points=curve)
            self._read(["transport", "start", []])
            quarter = self._read(["general", "getRecPPQ", []])[0]
            deadline = time.monotonic() + curve[-1][0] / quarter * 60_000 / tempo + 10
            while not (state := self.bridge.request("curve"))["done"]:
                if time.monotonic() > deadline:
                    raise FLError("playback did not get through the pattern while recording")
                time.sleep(0.05)
        finally:
            self._read(["transport", "stop", []])
            if self._read(["transport", "isRecording", []])[0]:
                self._read(["transport", "record", []])
        if not state["sent"]:
            raise FLError("FL Studio did not play while recording")

    def _follow(self, target: Control, curve: list[list[float]]) -> float:
        """Play the pattern once and return how far the control typically is from the curve."""
        self._read(["transport", "setSongPos", [0, SONG_TICKS]], ["transport", "start", []])
        errors, before = [], -1
        try:
            while True:
                tick = self._read(["transport", "getSongPos", [SONG_TICKS]])[0]
                if tick < before or tick > curve[-1][0] or len(errors) > 10_000:
                    break
                before = tick
                if tick >= curve[0][0]:
                    errors.append(abs(target.read() - _between(curve, tick)))
                time.sleep(0.04)
        finally:
            self._read(["transport", "stop", []])
        return sorted(errors)[len(errors) // 2] if errors else 1.0

    # -- notes and steps -----------------------------------------------------

    def steps(self, channel: int | str, pattern: int | None = None, steps: str | None = None) -> dict[str, Any]:
        i = self.channel_index(channel)
        current = self.pattern(pattern)
        length = max(16, round(current["beats"] * STEPS_PER_BEAT))
        if steps is not None:
            wanted = re.sub(r"[\s|]", "", steps).lower()
            if not wanted or set(wanted) - set("x-."):
                raise FLError("write steps as x and -, e.g. 'x---x---x---x---'")
            length = max(length, len(wanted))
            grid = [c == "x" for c in wanted.ljust(length, "-")]
            old = self._read(["channels", "getGridBit", [i, None, True], [0, length]])[0]
            flips = [(n, on) for n, (on, was) in enumerate(zip(grid, old, strict=True)) if on != bool(was)]
            if flips:
                self._change(
                    f"steps of channel {i + 1}",
                    [["channels", "setGridBit", [i, n, int(on), True]] for n, on in flips],
                    [["patterns", "jumpToPattern", [current["number"]]]]
                    + [["channels", "setGridBit", [i, n, int(not on), True]] for n, on in flips],
                )
        now = self._read(["channels", "getGridBit", [i, None, True], [0, length]])[0]
        text = "".join("x" if on else "-" for on in now)
        return {"channel": i + 1, "pattern": current["number"], "steps": " ".join(re.findall(".{1,4}", text))}

    def notes(
        self,
        channel: int | str,
        pattern: int | None = None,
        notes: list[dict[str, Any]] | None = None,
        replace: bool = True,
    ) -> dict[str, Any]:
        new = None if notes is None else rows(notes)
        i = self.channel_index(channel)
        number = self.pattern(pattern)["number"]
        answer = self._run_script(i, new, replace)
        before, count = answer["before"], answer["count"]
        result: dict[str, Any] = {"channel": i + 1, "pattern": number, "count": count}
        if new is None:
            result["notes"] = readable(before, answer["ppq"])
            if answer["partial"]:
                result["warning"] = "only the selected notes; deselect them in the piano roll to see all"
            return result
        self._record(
            f"notes of channel {i + 1} in pattern {number}",
            lambda: self._restore_notes(i, number, before),
        )
        expected = len(new) if replace else len(before) + len(new)
        if count != expected:
            raise FLError(f"FL Studio has {count} notes instead of {expected}; fl_undo restores the old ones")
        return result

    def _restore_notes(self, index: int, number: int, before: list[dict[str, Any]]) -> None:
        self._write(["patterns", "jumpToPattern", [number]])
        self._run_script(index, before, replace=True, in_beats=False)

    def _run_script(
        self, index: int, new: list[dict[str, Any]] | None, replace: bool, in_beats: bool = True
    ) -> dict[str, Any]:
        # An open piano roll keeps showing the old channel until it is reopened.
        self._write(
            ["channels", "selectOneChannel", [index, True]],
            ["ui", "hideWindow", [PIANO_ROLL]],
            ["ui", "showWindow", [PIANO_ROLL]],
            ["ui", "setFocused", [PIANO_ROLL]],
        )
        answer = self.script.run(lambda: self.bridge.request("report"), new, replace, in_beats)
        if new is not None and answer["partial"]:
            raise FLError(
                "nothing was changed: some notes are selected, and then FL shows scripts only those. "
                "Deselect them in the piano roll (Cmd+D) and repeat"
            )
        return answer

    def play_note(self, channel: int | str, note: int, seconds: float, velocity: float) -> dict[str, Any]:
        i = self.channel_index(channel)
        self._write(["channels", "midiNoteOn", [i, note, round(velocity * 127)]])
        try:
            time.sleep(seconds)
        finally:
            self._write(["channels", "midiNoteOn", [i, note, 0]])
        return {"channel": i + 1, "played": note}


def _db(value: float | None) -> float | None:
    return None if value is None else round(max(value, -99.0), 1)


def _extras(pan: float | None, muted: Any) -> dict[str, Any]:
    return ({"pan": round(pan, 2)} if pan else {}) | ({"muted": True} if muted else {})


def _pan(value: float | None) -> float | None:
    if value is not None and not -1 <= value <= 1:
        raise FLError("pan must be -1 (left) .. 1 (right)")
    return value


def _hex(color: int) -> str:
    return f"#{color & 0xFFFFFF:06X}"


def _knob(value: float) -> float:
    if not 0 <= value <= 1:
        raise FLError(f"{value:g} is not a position 0..1; for units pass text like '{value:g} Hz'")
    return float(value)


def _between(curve: list[list[float]], tick: float) -> float:
    for (left, low), (right, high) in zip(curve, curve[1:]):
        if tick <= right:
            return low + (high - low) * max(0.0, (tick - left) / (right - left))
    return curve[-1][1]


def _plain(name: str) -> str:
    return re.sub(r"\W", "", name).lower()


def _pick(wanted: str, names: list[str], kind: str) -> int:
    hits = [i for i, name in enumerate(names) if name.lower() == wanted.lower()]
    hits = hits or [i for i, name in enumerate(names) if wanted.lower() in name.lower()]
    if len(hits) != 1:
        raise FLError(f"{len(hits)} {kind}s match {wanted!r}: {', '.join(names[:40])}. Use a number")
    return hits[0]


def _missing(name: str, known: list[tuple[int, str]]) -> Any:
    raise FLError(f"no parameter {name!r} among {len(known)}; search with fl_plugin_parameters")
