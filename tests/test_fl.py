"""Runs the real controller script against a stand-in for FL's scripting API."""

import importlib.util
import json
import math
import sys
import threading
import time
import types

import pytest

from ai_fl import mix
from ai_fl.fl import bridge, desktop, notes, studio
from ai_fl.fl.bridge import Bridge, FLError

TYPES = ["Low 12", "Low 24", "High 12", "Band"]


class FakeFL:
    """Values written in a tick are only visible after the next one, as in FL."""

    def __init__(self):
        self.pending = []
        self.tempo = 130000
        self.pattern = 1
        self.patterns = {1: "Intro"}
        self.lengths = {}
        self.names = ["Kick", "Serum 2", "Serum pad"]
        self.generators = ["", "Serum 2", "Serum 2"]
        self.effects = {(4, 0): "Fruity Limiter"}
        self.selected, self.track = 0, 0
        self.volumes = [0.8, 0.8, 0.8]
        self.knobs = {0: 0.5, 1: 0.25, 2: 0.0, 700: 0.1}
        self.grid = set()
        self.track_volume = {}
        self.safe = True
        self.writes = 0
        self.score = []
        self.hint = None
        self.frozen = False
        self.history, self.undone = [], 0
        self.preset_names, self.preset = ["Default", "Kick", "Radio", "Vocal"], -1
        self.markers = []
        self.lanes = {n: [f"Track {n}", -11715405, 0] for n in range(1, 501)}
        self.front = "Finder"
        self.position, self.playing, self.recording, self.song_mode = 0, False, False, False
        self.automation, self.asks, self.filter = {}, False, True
        self.levels, self.texts = {}, {}
        self.routes, self.slots = {(4, 0): 0.8}, {(4, 0): [1, 1.0]}

    def route(self, source, target, on):
        # FL does not make a loop, and says nothing.
        if on and (target, source) not in self.routes:
            self.routes.setdefault((source, target), 0.8)
        elif not on:
            self.routes.pop((source, target), None)

    def later(self, change):
        if not self.safe:
            raise AssertionError("written while FL was busy")
        self.writes += 1
        self.pending.append(change)

    def logged(self, change, back):
        """A change that FL puts in its own undo history."""
        del self.history[len(self.history) - self.undone :]
        self.undone = 0
        self.history.append(back)
        change()

    def undo_up(self):
        if self.undone < len(self.history):
            self.undone += 1
            self.history[-self.undone]()

    def next_preset(self, step):
        old, knobs, label = self.preset, dict(self.knobs), self.names[1]

        def back():
            self.preset, self.knobs, self.names[1] = old, knobs, label

        def change():
            self.preset = (old + step) % len(self.preset_names)
            self.knobs[0], self.names[1] = self.preset / 10, self.preset_names[self.preset]

        self.logged(change, back)

    def record(self):
        self.recording = not self.recording
        if self.recording and self.asks:
            self.safe = False

    def rec_event(self, event, value, flags):
        if event == 5:
            self.later(lambda: setattr(self, "tempo", value))
        elif event & 0xFFFF == 0x1F00:
            track, slot = divmod((event >> 16) - 0x7000, 64)
            self.later(lambda: self.slots[track, slot].__setitem__(0, value))
        elif 0x18000 <= event < 0x20000:
            self.knobs[event - 0x18000] = value / 2**30
            if self.recording and self.playing and self.filter and self.safe:
                self.automation[self.position] = (event - 0x18000, value / 2**30)

    def tick(self):
        pending, self.pending = self.pending, []
        for change in pending:
            change()
        if self.playing:
            length = self.lengths.get(self.pattern, 16) * 24
            # While recording FL does not start the pattern over but holds at its end.
            self.position = min(self.position + 4, length - 1) if self.recording else (self.position + 4) % length
            if not self.recording and self.position in self.automation:
                knob, value = self.automation[self.position]
                self.knobs[knob] = value

    def shows(self, knob, *_):
        v = self.knobs.get(knob, 0.0)
        if math.isnan(v):
            return "Nan"
        if knob in self.texts:
            return self.texts[knob](v)
        return {
            0: f"{20 * 1000**v:.1f} Hz" if v < 0.566 else f"{20 * 1000**v / 1000:.2f} kHz",
            1: f"{v * 100:.0f}% [{'-∞' if v == 0 else f'{20 * math.log10(v):.1f}'} dB] ",
            2: TYPES[min(int(v * 4), 3)],
        }.get(knob, "")


def fake_modules(fl, send):
    def module(name, **functions):
        made = types.ModuleType(name)
        made.__dict__.update(functions)
        return made

    def db(v):
        return -math.inf if v == 0 else 50 * math.log10(v / 0.8)

    names = {0: "Filter 1 Freq", 1: "A Level", 2: "Filter 1 Type", 700: "Filter 1 Res", 4100: "MIDI CC 4"}
    set_knob = lambda v, n, *_: fl.later(lambda: None if fl.frozen else fl.knobs.__setitem__(n, v))  # noqa: E731
    return [
        module(
            "arrangement",
            getMarkerName=lambda n: fl.markers[n][1] if n < len(fl.markers) else "",
            addAutoTimeMarker=lambda ticks, name: fl.later(
                lambda: fl.logged(lambda: fl.markers.append((ticks, name)), fl.markers.pop)
            ),
        ),
        module(
            "playlist",
            trackCount=lambda: 500,
            getTrackName=lambda n: fl.lanes[n][0],
            getTrackColor=lambda n: fl.lanes[n][1],
            isTrackMuted=lambda n: fl.lanes[n][2],
            setTrackName=lambda n, v: fl.later(lambda: fl.lanes[n].__setitem__(0, v or f"Track {n}")),
            setTrackColor=lambda n, v: fl.later(lambda: fl.lanes[n].__setitem__(1, v)),
            muteTrack=lambda n, v: fl.later(lambda: fl.lanes[n].__setitem__(2, v)),
        ),
        module("device", midiOutSysex=send),
        module(
            "midi",
            REC_Tempo=5,
            REC_UpdateValue=1,
            REC_UpdateControl=2,
            REC_MIDIController=1013,
            FromMIDI_Max=2**30,
            SONGLENGTH_ABSTICKS=2,
            PEAK_LR=2,
            REC_Mixer_Vol=0x70001FC0,
            REC_Plug_Mute=0x70001F00,
        ),
        module(
            "general",
            getVersion=lambda: 44,
            safeToEdit=lambda: fl.safe,
            getProjectTitle=lambda: "Тест",
            processRECEvent=fl.rec_event,
            getRecPPQ=lambda: 96,
            getRecPPB=lambda: 384,
            getUndoHistoryCount=lambda: len(fl.history),
            getUndoHistoryLast=lambda: fl.undone,
            undoUp=lambda: fl.later(fl.undo_up),
        ),
        module(
            "ui",
            getVersion=lambda: "FL Studio 26.1.3",
            hideWindow=lambda n: None,
            showWindow=lambda n: None,
            setFocused=lambda n: None,
            getHintMsg=lambda: fl.hint,
            setHintMsg=lambda text: setattr(fl, "hint", text),
        ),
        module(
            "transport",
            isPlaying=lambda: int(fl.playing),
            isRecording=lambda: int(fl.recording),
            getLoopMode=lambda: int(fl.song_mode),
            setLoopMode=lambda: fl.later(lambda: setattr(fl, "song_mode", not fl.song_mode)),
            start=lambda: setattr(fl, "playing", True),
            stop=lambda: setattr(fl, "playing", False),
            record=fl.record,
            getSongPos=lambda mode: fl.position,
            setSongPos=lambda v, mode: setattr(fl, "position", v),
        ),
        module(
            "patterns",
            patternNumber=lambda: fl.pattern,
            patternCount=lambda: len(fl.patterns),
            patternMax=lambda: 999,
            isPatternDefault=lambda n: n not in fl.patterns,
            getPatternName=lambda n: fl.patterns.get(n, f"Pattern {n}"),
            getPatternLength=lambda n: fl.lengths.get(n, 16),
            jumpToPattern=lambda n: fl.later(lambda: setattr(fl, "pattern", n)),
            setPatternName=lambda n, v: fl.later(lambda: fl.patterns.__setitem__(n, v)),
            setPatternLength=lambda n, v: fl.later(lambda: fl.lengths.__setitem__(n, v)),
        ),
        module(
            "channels",
            channelCount=lambda g: len(fl.names),
            selectedChannel=lambda none, offset, g: fl.selected,
            getRecEventId=lambda i, g: i << 16,
            getChannelName=lambda i, g: fl.names[i],
            getTargetFxTrack=lambda i, g: i + 1,
            getChannelVolume=lambda i, mode, g: db(fl.volumes[i]) if mode else fl.volumes[i],
            getChannelPan=lambda i, g: 0.0,
            isChannelMuted=lambda i, g: 0,
            setChannelName=lambda i, v, g: fl.later(lambda: fl.names.__setitem__(i, v)),
            setChannelVolume=lambda i, v, pickup, g: fl.later(lambda: fl.volumes.__setitem__(i, v)),
            getGridBit=lambda i, n, g: int((i, n) in fl.grid),
            setGridBit=lambda i, n, v, g: fl.later(
                lambda: fl.grid.add((i, n)) if v else fl.grid.discard((i, n))
            ),
            selectOneChannel=lambda i, g: None,
        ),
        module(
            "mixer",
            getCurrentTempo=lambda: fl.tempo,
            trackCount=lambda: 127,
            getTrackName=lambda i: "Master" if i == 0 else "Drums" if i == 4 else f"Insert {i}",
            getTrackVolume=lambda i, mode=0: 0.0 if mode else 0.8,
            getTrackPan=lambda i: 0.0,
            isTrackMuted=lambda i: 0,
            trackNumber=lambda: fl.track,
            setActiveTrack=lambda i: fl.later(lambda: setattr(fl, "track", i)),
            getTrackPeaks=lambda i, mode: fl.levels.get(i, 0.0) if fl.playing else 0.0,
            getRouteSendActive=lambda i, to: (i, to) in fl.routes,
            getRouteToLevel=lambda i, to: fl.routes[i, to],
            setRouteTo=lambda i, to, on, update: fl.later(lambda: fl.route(i, to, on)),
            setRouteToLevel=lambda i, to, v: fl.later(lambda: fl.routes.__setitem__((i, to), v)),
            getPluginMuteState=lambda i, slot: fl.slots[i, slot][0],
            setPluginMuteState=lambda i, slot, v: fl.later(lambda: fl.slots[i, slot].__setitem__(0, 0)),
            getTrackPluginId=lambda i, slot: (64 * i + slot) << 16,
            getPluginMixLevel=lambda i, slot: fl.slots[i, slot][1],
            setPluginMixLevel=lambda i, slot, v: fl.later(lambda: fl.slots[i, slot].__setitem__(1, v)),
        ),
        module(
            "plugins",
            isValid=lambda i, slot, g=False: bool(fl.generators[i]) if slot == -1 else (i, slot) in fl.effects,
            getPluginName=lambda i, slot, user=0, g=False: fl.generators[i] if slot == -1 else fl.effects[i, slot],
            getParamCount=lambda i, slot, g: 4240,
            getParamName=lambda n, i, slot, g: names.get(n, ""),
            getParamValue=lambda n, i, slot, g: fl.knobs.get(n, 0.0),
            getParamValueString=fl.shows,
            setParamValue=set_knob,
            getPresetCount=lambda i, slot, g: len(fl.preset_names),
            getName=lambda i, slot, kind, n, g: ["", *fl.preset_names][fl.preset + 1 if n < 0 else n + 1],
            nextPreset=lambda i, slot, g: fl.later(lambda: fl.next_preset(1)),
            prevPreset=lambda i, slot, g: fl.later(lambda: fl.next_preset(-1)),
        ),
    ]


class Loop:
    """Carries frames between the bridge and the controller, with FL ticking in the background."""

    def __init__(self, fl, monkeypatch):
        self.fl = fl
        self.frames = []
        self.lose = False
        for module in fake_modules(fl, self._from_fl):
            monkeypatch.setitem(sys.modules, module.__name__, module)
        spec = importlib.util.spec_from_file_location("device_ai_fl", bridge.CONTROLLER)
        self.controller = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.controller)
        self.controller.OnInit()
        self.lock = threading.Lock()
        self.running = True

    def _from_fl(self, frame):
        self.frames.append(frame)
        if not self.lose:
            self.receive(frame)

    def open(self, receive):
        self.receive = receive
        self.thread = threading.Thread(target=self._tick, daemon=True)
        self.thread.start()

    def _tick(self):
        while self.running:
            with self.lock:
                self.fl.tick()
                self.controller.OnIdle()
            time.sleep(0.001)

    def send(self, frame):
        self.frames.append(frame)
        with self.lock:
            self.controller.OnSysEx(types.SimpleNamespace(sysex=frame, handled=False))

    def close(self):
        self.running = False
        self.thread.join()


@pytest.fixture
def fl():
    return FakeFL()


@pytest.fixture
def loop(fl, monkeypatch):
    return Loop(fl, monkeypatch)


@pytest.fixture
def app(fl, loop, monkeypatch, tmp_path):
    monkeypatch.setattr(notes, "SCRIPT", tmp_path / "scripts" / "AI FL Notes.pyscript")
    monkeypatch.setattr(notes, "ARMED", tmp_path / "armed")
    notes.ARMED.write_text("first launch")

    class Note:
        def __init__(self):
            self.number, self.time, self.length, self.group, self.repeats = 60, 0, 96, 0, 0
            self.velocity, self.pan, self.release, self.fcut, self.fres = 0.8, 0.5, 0.5, 0.5, 0.5
            self.color, self.pitchofs = 0, 0
            self.slide = self.porta = self.muted = self.selected = False

    class Score:
        PPQ = 96
        noteCount = property(lambda self: len(self.visible()))

        def visible(self):
            return [n for n in fl.score if n.selected] or fl.score

        def getNote(self, index):
            return self.visible()[index]

        def clearNotes(self, everything):
            fl.score.clear()

        def addNote(self, note):
            fl.score.append(note)

    utils = types.SimpleNamespace(ProgressMsg=lambda text, position, total: setattr(fl, "hint", text))
    piano_roll = types.SimpleNamespace(score=Score(), Note=Note, Utils=utils)
    monkeypatch.setitem(sys.modules, "flpianoroll", piano_roll)
    fl.Note = Note

    def no_files(*args, **kwargs):
        raise SystemError("<class '_io.FileIO'> returned NULL without setting an exception")

    def press():
        source = notes.SCRIPT.read_text(encoding="ascii")
        with monkeypatch.context() as sandbox:
            sandbox.setattr("builtins.open", no_files)
            exec(compile(source, "script", "exec"), {})

    connection = Bridge(loop, timeout=1)
    yield studio.Studio(connection, notes.NoteScript(press, lambda: "first launch", wait=0.3))
    connection.close()


def test_controller_is_ascii():
    """FL refuses to load a script with any other byte."""
    bridge.CONTROLLER.read_bytes().decode("ascii")


def test_both_ends_speak_the_same_protocol(loop):
    for name in ("VERSION", "HEADER", "REQUEST", "RESPONSE", "CHUNK"):
        assert getattr(loop.controller, name) == getattr(bridge, name)


def test_status(app, loop):
    state = app.status()
    assert state["project"] == "Тест" and state["tempo"] == 130
    assert state["pattern"] == {"number": 1, "name": "Intro", "total": 1}
    assert state["channels"][1] == {
        "channel": 2, "name": "Serum 2", "mixer_track": 2, "volume_db": 0.0, "plugin": "Serum 2",
    }
    assert [t["track"] for t in state["mixer"]] == [0, 4]
    assert state["mixer"][1]["effects"] == [{"slot": 1, "plugin": "Fruity Limiter"}]
    assert max(map(len, loop.frames)) < 1000
    assert all(b < 0x80 for frame in loop.frames for b in frame[1:-1])


def test_long_requests_and_replies_are_split(app, loop):
    names = app._read(*(["mixer", "getTrackName", [i % 127]] for i in range(900)))
    assert len(names) == 900 and names[899] == f"Insert {899 % 127}"
    assert len(loop.frames) > 20


def test_sending_stays_within_what_macos_tolerates(app, loop, monkeypatch):
    slept = []
    monkeypatch.setattr(bridge.time, "sleep", slept.append)
    app._read(*(["mixer", "getTrackName", [1]] for _ in range(1400)))
    sent = sum(len(f) for f in loop.frames if f[4] == bridge.REQUEST)
    assert sent > bridge.BURST
    assert max(slept) == pytest.approx((sent - bridge.BURST) / bridge.BYTES_PER_SECOND, rel=0.1)


def test_a_dead_port_is_replaced(app, loop, monkeypatch):
    app.status()
    opened, real_open = [], loop.open
    loop.lose, app.bridge._timeout = True, 1.2

    def reopen(receive):
        opened.append(1)
        loop.lose, loop.running = False, True
        real_open(receive)

    monkeypatch.setattr(loop, "open", reopen)
    assert app.status()["tempo"] == 130
    assert opened == [1]


def test_parameters_past_a_gap_are_found_and_midi_ccs_are_not(app):
    found = app.parameters(app.plugin(channel="Serum 2"))
    assert [p["name"] for p in found["parameters"]] == [
        "Filter 1 Freq", "A Level", "Filter 1 Type", "Filter 1 Res",
    ]
    assert [p["id"] for p in app.parameters(app.plugin(channel=2), "filter res")["parameters"]] == [700]


def test_knobs_are_set_by_position_unit_and_name_then_undone(app, fl):
    before = dict(fl.knobs)
    done = app.set_parameters(
        app.plugin(channel=2), {"Filter 1 Freq": "1.2 kHz", "A Level": "-12 dB", "Filter 1 Type": "low 24", "#700": 0.4}
    )
    shown = {row["name"]: row["now"] for row in done["changed"]}
    hertz = 20 * 1000 ** fl.knobs[0]
    assert hertz == pytest.approx(1200, rel=0.01)
    assert shown["A Level"].endswith("[-12.0 dB]") and shown["Filter 1 Type"] == "Low 24"
    assert fl.knobs[700] == 0.4
    assert "warning" not in str(done)
    app.undo()
    assert fl.knobs == pytest.approx(before)
    with pytest.raises(FLError, match="nothing to undo"):
        app.undo()


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"Filter 1 Freq": "90 kHz"}, "out of reach"),
        ({"A Level": 0.9, "Filter 1 Freq": "90 kHz"}, "out of reach"),
        ({"Filter 1 Type": "Comb"}, "never shows 'Comb'; it shows: Low 12, Low 24, High 12, Band"),
    ],
)
def test_knob_returns_when_the_wish_is_impossible(app, fl, values, message):
    before = dict(fl.knobs)
    with pytest.raises(FLError, match=message):
        app.set_parameters(app.plugin(channel=2), values)
    assert fl.knobs == pytest.approx(before)
    with pytest.raises(FLError, match="nothing to undo"):
        app.undo()


def test_the_last_option_is_found_without_trying_every_position(app, fl):
    plugin = app.plugin(channel=2)
    app.set_parameters(plugin, {"Filter 1 Type": "Band"})
    assert fl.writes < 5


def test_bad_knob_requests_change_nothing(app, fl):
    plugin = app.plugin(channel=2)
    for values, message in (
        ({"Filter": 0.5}, "matches several"),
        ({"Wobble": 0.5}, "no parameter"),
        ({"A Level": 5}, "0..1"),
    ):
        with pytest.raises(FLError, match=message):
            app.set_parameters(plugin, values)
    assert fl.writes == 0


def test_ignored_write_is_reported(app, fl):
    fl.frozen = True
    assert "warning" in app.set_parameters(app.plugin(channel=2), {"A Level": 0.9})["changed"][0]


def test_volume_in_decibels(app, fl):
    assert app.set_channel("Kick", volume_db=-6)["volume_db"] == pytest.approx(-6, abs=0.1)
    app.undo()
    assert fl.volumes[0] == 0.8


def test_channel_is_picked_by_exact_name_first(app):
    assert app.channel_index("serum 2") == 1
    with pytest.raises(FLError, match="2 channels match"):
        app.channel_index("serum")
    with pytest.raises(FLError, match="1..3"):
        app.channel_index(4)


def test_tempo_and_undo(app, fl):
    assert app.transport(tempo=92.5)["tempo"] == 92.5
    app.undo()
    assert fl.tempo == 130000


def test_new_pattern_and_steps(app, fl):
    assert app.pattern(new=True, name="Drop", beats=8) == {"number": 2, "name": "Drop", "beats": 8}
    assert fl.lengths[2] == 32  # FL counts steps
    done = app.steps("Kick", steps="x--- x--- x--- x-x-")
    assert done["steps"] == "x--- x--- x--- x-x- ---- ---- ---- ----"
    app.pattern(1)
    app.undo()
    assert fl.grid == set() and fl.pattern == 2


def test_notes_are_written_read_and_restored(app, fl):
    chord = [{"pitch": "C5", "start": 0, "length": 2}, {"pitch": 63, "start": 0.5, "length": 0.25, "velocity": 0.5}]
    assert app.notes(2, notes=chord)["count"] == 2
    read = app.notes(2)["notes"]
    assert read == [
        {"pitch": 60, "start": 0.0, "length": 2.0, "velocity": 0.8},
        {"pitch": 63, "start": 0.5, "length": 0.25, "velocity": 0.5},
    ]
    assert app.notes(2, notes=[{"pitch": 70, "start": 4, "length": 1}], replace=False)["count"] == 3
    app.undo()
    assert app.notes(2)["notes"] == read


def test_undo_brings_back_every_property_of_a_note(app, fl):
    rich = fl.Note()
    rich.number, rich.time, rich.color, rich.fcut, rich.muted, rich.group = 50, 37, 7, 0.9, True, 3
    fl.score.append(rich)
    was = dict(vars(rich))
    app.notes(2, notes=[{"pitch": 70, "start": 0, "length": 1}])
    assert [n.number for n in fl.score] == [70]
    app.undo()
    assert [vars(n) for n in fl.score] == [was]


def test_selected_notes_block_changes_but_not_reading(app, fl):
    fl.score += [fl.Note(), fl.Note()]
    fl.score[1].selected = True
    assert "only the selected" in app.notes(2)["warning"]
    with pytest.raises(FLError, match="nothing was changed"):
        app.notes(2, notes=[{"pitch": 70, "start": 0, "length": 1}])
    assert [n.number for n in fl.score] == [60, 60]
    with pytest.raises(FLError, match="nothing to undo"):
        app.undo()


def test_shortcut_is_not_pressed_until_our_script_has_run_in_this_launch(app, fl):
    run, app.script._press = app.script._press, lambda: pytest.fail("pressed")
    app.script._launch = lambda: "second launch"
    note = [{"pitch": 60, "start": 0, "length": 1}]
    with pytest.raises(FLError, match="once per FL launch"):
        app.notes(2, notes=note, replace=False)
    run()
    assert fl.score == []
    app.script._press = run
    assert app.notes(2, notes=note, replace=False)["count"] == 1


def test_running_the_script_by_hand_never_repeats_a_change(app, fl):
    app.notes(2, notes=[{"pitch": 60, "start": 0, "length": 1}], replace=False)
    app.script._press()
    app.script._press()
    assert len(fl.score) == 1


def test_shortcut_that_ran_something_else_is_not_pressed_again(app):
    app.script._press = lambda: None
    with pytest.raises(FLError, match="did not run the note script"):
        app.notes(2)
    app.script._press = lambda: pytest.fail("pressed again")
    with pytest.raises(FLError, match="started by hand"):
        app.notes(2)


def test_busy_fl_is_left_alone(app, fl):
    plugin = app.plugin(channel=2)
    fl.safe = False
    with pytest.raises(FLError, match="busy"):
        app.set_parameters(plugin, {"A Level": 0.9})


def test_nothing_is_written_into_another_project(app, fl, loop):
    plugin = app.plugin(channel=2)
    app.set_parameters(plugin, {"A Level": 0.9})
    loop.controller.OnProjectLoad(100)
    with pytest.raises(FLError, match="another project"):
        app.set_parameters(plugin, {"A Level": 0.1})
    with pytest.raises(FLError, match="nothing to undo"):
        app.undo()
    assert fl.knobs[1] == 0.9


class Menu:
    """FL's Add menu; like FL, it answers nothing while a plugin loads."""

    def __init__(self, loop, place=None, loading=0.0, bounces=0, works=True):
        self.loop, self.place, self.loading = loop, place, loading
        self.bounces, self.works, self.pressed = bounces, works, []

    def offered(self, kind):
        return ["Serum", "Serum 2", "3x Osc"] if kind == "instrument" else ["Wider", "Kickstart 2"]

    def to_front(self):
        if self.loop.fl.front != "FL Studio":
            self.loop.fl.front, self.loop.fl.track = "FL Studio", 0

    def close_dialog(self, title):
        asked, self.loop.fl.safe = not self.loop.fl.safe, True
        return asked

    def add(self, kind, name):
        assert self.loop.fl.front == "FL Studio"
        self.pressed.append((kind, name))
        if self.bounces:
            # FL loses the focus for a moment and selects the track of its front plugin window.
            self.bounces -= 1
            self.loop.fl.track = 0
        if self.works:
            threading.Thread(target=self._load, args=(kind, name)).start()
            time.sleep(0.05)

    def _load(self, kind, name):
        fl = self.loop.fl
        with self.loop.lock:
            time.sleep(self.loading)
            if kind == "effect":
                track = fl.track
                slot = next(s for s in range(10) if (track, s) not in fl.effects)
                fl.logged(lambda: fl.effects.update({(track, slot): name}), lambda: fl.effects.pop((track, slot)))
            else:
                place = len(fl.names) if self.place is None else self.place
                columns = ((fl.names, name), (fl.generators, name), (fl.volumes, 0.8))
                fl.logged(
                    lambda: [column.insert(place, value) for column, value in columns],
                    lambda: [column.pop(place) for column, _ in columns],
                )
                fl.selected = place


def test_add_instrument(app, loop):
    app.menu = Menu(loop, loading=1.5)  # longer than the bridge waits for anything else
    app.set_channel("Kick", name="Boom")
    session = app.bridge.session
    added = app.add_plugin("serum 2")
    assert (added["channel"], added["name"], added["plugin"]) == (4, "Serum 2", "Serum 2")
    assert app.menu.pressed == [("instrument", "Serum 2")]
    assert app.bridge.session == session
    assert app.undo()["undone"] == "add Serum 2" and len(loop.fl.names) == 3
    app.undo()
    assert loop.fl.names[0] == "Kick"


@pytest.mark.parametrize("place", [1, 2])
def test_a_channel_added_in_the_middle(app, loop, place):
    """Both places look the same next to another Serum 2, and numbers behind them shift."""
    app.menu = Menu(loop, place)
    app.set_channel("Serum pad", name="Pad")
    assert app.add_plugin("Serum 2")["channel"] == place + 1
    app.undo()
    app.undo()
    assert loop.fl.names == ["Kick", "Serum 2", "Serum pad"]


def test_a_plugin_stays_when_the_user_worked_on(app, loop, fl):
    """Stepping back FL's history would take the user's own change with it."""
    app.menu = Menu(loop, 1)
    app.set_channel("Serum pad", name="Pad")
    app.add_plugin("Serum 2")
    fl.logged(lambda: fl.markers.append((0, "mine")), fl.markers.pop)
    with pytest.raises(FLError, match="changed after 'add Serum 2'"):
        app.undo()
    with pytest.raises(FLError, match="nothing to undo"):
        app.undo()
    assert len(fl.names) == 4 and fl.markers and "Pad" in fl.names


def test_a_change_made_instead_of_ours_is_not_undone(app, fl):
    app.add_markers([(1, "Intro")])
    fl.undo_up()
    fl.logged(lambda: fl.markers.append((0, "mine")), fl.markers.pop)
    with pytest.raises(FLError, match="changed after"):
        app.undo()
    assert fl.markers == [(0, "mine")]


def test_add_effect(app, loop, fl):
    app.menu = Menu(loop)
    assert app.add_plugin("Kickstart 2", 4) == {"track": 4, "slot": 2, "plugin": "Kickstart 2"}
    app.menu = Menu(loop, bounces=2)
    assert app.add_plugin("Wider", 4)["slot"] == 3 and len(app.menu.pressed) == 3
    app.menu = Menu(loop, bounces=3)
    with pytest.raises(FLError, match="kept landing on mixer track 0, not 4, and was removed again"):
        app.add_plugin("Wider", 4)
    assert set(fl.effects) == {(4, 0), (4, 1), (4, 2)}
    app.undo()
    app.undo()
    assert set(fl.effects) == {(4, 0)}


def test_presets(app, fl):
    plugin = app.plugin(channel=2)
    listed = app.presets(plugin, "k")
    assert listed["presets"] == [{"number": 2, "name": "Kick"}] and listed["current"] is None
    fl.knobs[0] = 0.77  # tweaked by hand before
    assert app.presets(plugin, select="radio") == {"plugin": "Serum 2", "undoable": True, "current": "Radio"}
    assert fl.knobs[0] == 0.2 and fl.names[1] == "Serum 2"
    app.undo()
    assert fl.knobs[0] == 0.77 and app.presets(plugin)["current"] is None
    assert app.presets(plugin, select=4)["current"] == "Vocal"
    steps = len(fl.history)
    assert app.presets(plugin, select=1)["current"] == "Default" and fl.names[1] == "Serum 2"
    assert len(fl.history) == steps + 1  # the short way round
    fl.preset_names = [f"Prog {n}" for n in range(1, 129)]
    with pytest.raises(FLError, match="own browser"):
        app.presets(plugin, select=3)


def test_playlist(app, fl):
    assert app.playlist() == {"markers": [], "track_count": 500, "tracks": []}
    done = app.set_playlist_track(3, "Bass", "#3366cc", True)
    assert done == {"track": 3, "name": "Bass", "color": "#3366CC", "muted": True}
    assert app.playlist()["tracks"] == [done]
    app.undo()
    assert fl.lanes[3] == ["Track 3", -11715405, 0]
    with pytest.raises(FLError, match="1..500"):
        app.set_playlist_track(0, "x")
    with pytest.raises(FLError, match="#RRGGBB"):
        app.set_playlist_track(1, color="red")


def test_markers(app, fl):
    assert app.add_markers([(1, "Intro"), (9, "Drop")])["markers"] == ["Intro", "Drop"]
    assert fl.markers == [(0, "Intro"), (8 * 384, "Drop")]
    app.undo()
    assert fl.markers == []
    with pytest.raises(FLError, match="counted from 1"):
        app.add_markers([(0, "Intro")])


def test_peaks(app, fl):
    fl.levels = {0: 1.1, 2: 0.5}
    with pytest.raises(FLError, match="nothing is playing"):
        app.watch_peaks(0.05, play=False)
    found = app.watch_peaks(0.1, play=True)["tracks"]
    assert [(row["track"], row["peak_db"], row.get("over")) for row in found] == [(0, 0.8, True), (2, -6.0, None)]
    assert not fl.playing
    fl.playing = True
    app.watch_peaks(0.05, play=False)
    assert fl.playing


@pytest.fixture
def recorder(app, loop, fl):
    app.menu = Menu(loop)
    fl.lengths[1] = 32  # steps
    return app


def test_automation(recorder, fl):
    fl.song_mode = True
    done = recorder.automate("Filter 1 Freq", [(0, 0.1), (4, 0.9), (8, "200 Hz")], channel=2)
    assert done == {"automated": "Serum 2 Filter 1 Freq", "pattern": 1, "beats": 8, "undoable": False}
    recorded = {tick: value for tick, (knob, value) in fl.automation.items() if knob == 0}
    assert recorded[192] == pytest.approx(0.5, abs=0.02) and recorded[384] == pytest.approx(0.9, abs=0.02)
    end = math.log(10, 1000)  # where the knob shows 200 Hz
    assert recorded[700] == pytest.approx(0.9 + (end - 0.9) * (700 - 384) / 384, abs=0.02)
    assert fl.knobs[0] == 0.5 and fl.song_mode and not fl.recording and not fl.playing


def test_automation_that_fl_did_not_take(recorder, fl):
    fl.asks = True
    with pytest.raises(FLError, match="asked what to record"):
        recorder.automate("Filter 1 Freq", [(0, 0.1), (4, 0.9)], channel=2)
    assert fl.safe and not fl.recording and not fl.automation
    fl.asks, fl.filter = False, False
    with pytest.raises(FLError, match="'Automation' is ticked"):
        recorder.automate("Filter 1 Freq", [(0, 0.1), (4, 0.9)], channel=2)
    assert fl.knobs[0] == 0.5 and not fl.recording and not fl.playing
    assert len(fl.history) == fl.undone


def test_impossible_automation(recorder, fl):
    for points, message in (
        ([(0, 0.1)], "two points"),
        ([(0, 0.1), (0, 0.2)], "growing beats"),
        ([(0, 0.1), (9, 0.2)], "8 beats long"),
        ([(0, 0.1), (4, 800)], "'800 Hz'"),
    ):
        with pytest.raises(FLError, match=message):
            recorder.automate("Filter 1 Freq", points, channel=2)
    with pytest.raises(FLError, match="give its slot"):
        recorder.automate("Mix", [(0, 0.1), (4, 0.9)], track=4)
    assert not fl.automation


def choice(*options):
    return lambda v: options[min(int(v * len(options)), len(options) - 1)]


@pytest.mark.parametrize(
    ("text", "wanted", "now"),
    [
        (lambda v: f"{30 * v - 30:.1f}dB" if v else "-InfdB", "-6 dB", "-6.0dB"),
        (lambda v: f"{30 * v - 30:.1f}dB" if v else "-InfdB", "-inf dB", "-InfdB"),
        (lambda v: f"{1 / (1 - v):.1f}:1" if v < 1 else "Inf:1", "4:1", "4.0:1"),
        (lambda v: f"{int(v * 16)}:{int(v * 768) % 48:02}", "3:24", "3:24"),
        (lambda v: f"{20 * 150**v:.0f}Hz" if v > 0.01 else "Off", "250 Hz", "250Hz"),
        (lambda v: f"{20 * 150**v:.0f}Hz" if v > 0.01 else "Off", "off", "Off"),
        (lambda v: f"{abs(200 * v - 100):.0f}% {'left' if v < 0.5 else 'right'}", "50% left", "50% left"),
        (lambda v: f"{100 - 100 * v:.0f}% Dry / {100 * v:.0f}% Wet", "0% Dry / 100% Wet", "0% Dry / 100% Wet"),
        (lambda v: f"{100 - 100 * v:.0f}% Dry / {100 * v:.0f}% Wet", "35% Dry / 65% Wet", "35% Dry / 65% Wet"),
        (lambda v: f"{100 - abs(200 * v - 100):.0f}%", "0%", "0%"),
        (lambda v: f"{abs(200 * v - 100):.0f}%", "100%", "100%"),
        (choice("1/32", "1/16", "1/8", "1/4", "1/2", "1 bar", "4 bar"), "1/4", "1/4"),
        (choice("1/32", "1/16", "1/8", "1/4", "1/2", "1 bar", "4 bar"), "1/32", "1/32"),
        (choice("12 dB/oct", "24 dB/oct", "6 dB/oct"), "24 dB/oct", "24 dB/oct"),
        (lambda v: f"{27.5 * 2 ** (v * 8):.0f} Hz (A{int(v * 8)})", "440 Hz", "440 Hz (A4)"),
    ],
)
def test_texts_as_effects_show_them(app, fl, text, wanted, now):
    fl.texts[700] = text
    done = app.set_parameters(app.plugin(track=4, slot=1), {"Filter 1 Res": wanted})
    assert done["changed"][0]["now"] == now


@pytest.mark.parametrize(
    ("text", "wanted", "message"),
    [
        (lambda v: "", "1 kHz", "shows no text to go by; give a position 0..1"),
        (lambda v: f"{abs(200 * v - 100):.0f}% {'left' if v < 0.5 else 'right'}", "50%", "could mean several things"),
        (lambda v: f"{30 * v - 30:.1f}dB" if v else "-InfdB", "3 dB", "out of reach: it goes from -InfdB to 0.0dB"),
    ],
)
def test_texts_that_lead_nowhere_leave_the_knob_alone(app, fl, text, wanted, message):
    fl.texts[700] = text
    with pytest.raises(FLError, match=message):
        app.set_parameters(app.plugin(track=4, slot=1), {"Filter 1 Res": wanted})
    assert fl.knobs[700] == 0.1 and not app._changes


def test_sends(app, fl):
    shown = app.set_mixer_track(4, sends={0: False, 20: -12, 21: True})
    assert shown["sends"] == {20: -12, 21: 0}
    assert fl.routes[4, 20] == pytest.approx(0.8 * mix.knob(-12)) and (4, 0) not in fl.routes
    assert app.set_mixer_track(4, sends={20: -3})["sends"][20] == -3
    app.undo()
    app.undo()
    assert fl.routes == {(4, 0): 0.8}
    fl.routes[30, 4] = 0.8
    before = dict(fl.routes)
    for sends, message in (
        ({0: False, 30: True}, "did not switch the route from mixer track 4 to 30; it refuses one that leads back"),
        ({20: 9}, "up to 5.6 dB"),
        ({200: True}, "cannot send to 200; the others are numbered 0..126"),
        ({4: 0}, "cannot send to 4"),
    ):
        writes = len(app._changes)
        with pytest.raises(FLError, match=message):
            app.set_mixer_track(4, name="PAD", sends=sends)
        assert fl.routes == before and len(app._changes) == writes


def test_undo_of_sends_puts_back_what_was_changed_and_no_more(app, fl):
    fl.routes = {(4, 0): 0.3, (4, 20): 0.5, (4, 21): 0.6}
    app.set_mixer_track(4, sends={0: False, 20: -3, 21: True})
    fl.routes[4, 21] = 0.1  # by the user
    app.undo()
    assert fl.routes == {(4, 0): 0.3, (4, 20): 0.5, (4, 21): 0.1}


@pytest.mark.parametrize("ask", [{"sends": {20: -12}}, {"on": False}, {"mixed": 0.5}])
def test_mixer_changes_that_fl_ignores_are_reported(app, fl, ask, monkeypatch):
    fl.routes[4, 20] = 0.8
    later = fl.later
    monkeypatch.setattr(fl, "later", lambda change: later(lambda: None))
    with pytest.raises(FLError, match="FL Studio did not (take the level|change the slot)"):
        app.set_mixer_track(4, **ask) if "sends" in ask else app.effect_slot(4, 1, **ask)
    assert not app._changes


def test_effect_slot(app, fl):
    assert app.effect_slot(4, 1) == {"track": 4, "slot": 1, "plugin": "Fruity Limiter", "on": True, "mix": 1}
    assert app.effect_slot(4, 1, on=False, mixed=0.3)["on"] is False and fl.slots[4, 0] == [0, 0.3]
    app.undo()
    assert fl.slots[4, 0] == [1, 1.0]
    app.effect_slot(4, 1, on=False)
    fl.slots[4, 0][1] = 0.4  # by the user
    app.undo()
    assert fl.slots[4, 0] == [1, 0.4]
    with pytest.raises(FLError, match="no plugin there"):
        app.effect_slot(4, 2)


def test_readings_that_are_not_numbers(app, fl):
    """Spire has such a knob; JSON has no NaN."""
    fl.knobs[1] = math.nan
    assert app.parameters(app.plugin(channel=2), "a level")["parameters"][0]["value"] is None
    with pytest.raises(FLError, match="could not be put back"):
        app.set_parameters(app.plugin(channel=2), {"A Level": 0.5})


def test_nothing_is_pressed_when_the_plugin_cannot_be_added(app, loop, fl):
    app.menu = Menu(loop)
    with pytest.raises(FLError, match="similar: Serum"):
        app.add_plugin("Serum 3")
    with pytest.raises(FLError, match="not among the effects"):
        app.add_plugin("Serum 2", 4)
    fl.safe = False
    with pytest.raises(FLError, match="busy"):
        app.add_plugin("Serum 2")
    assert app.menu.pressed == []


def test_a_press_without_effect_is_reported(app, loop, monkeypatch):
    monkeypatch.setattr(studio, "LOAD_TIME", 0.4)
    app.menu = Menu(loop, works=False)
    with pytest.raises(FLError, match="did not appear"):
        app.add_plugin("3xOsc")
    assert app.menu.pressed == [("instrument", "3x Osc")]


def test_menu_keeps_only_plugins(monkeypatch):
    items = [None, "More plugins...", None, "Serum 2", "Ogun", None, "Audio Clip", "Ogun", None, "Categories", "Pattern"]
    monkeypatch.setattr(desktop, "osascript", lambda *_, **__: json.dumps(items))
    assert desktop.offered("instrument") == ["Serum 2", "Ogun"]
    monkeypatch.setattr(desktop, "osascript", lambda *_, **__: json.dumps(items[:-2]))
    with pytest.raises(FLError, match="different than expected"):
        desktop.offered("instrument")


def test_silence_is_explained(app, loop):
    loop.lose = True
    app.bridge._timeout = 0.2
    with pytest.raises(FLError, match="does not answer"):
        app.status()


def test_install_is_idempotent(monkeypatch, tmp_path):
    target = tmp_path / "Hardware" / "ai-fl" / "device_ai_fl.py"
    monkeypatch.setattr(bridge, "SETTINGS", tmp_path)
    monkeypatch.setattr(bridge, "INSTALLED", target)
    with pytest.raises(FLError, match="no FL Studio settings"):
        bridge.install()
    (tmp_path / "Hardware").mkdir()
    assert bridge.install() == (target, True)
    assert bridge.install() == (target, False)
    assert target.read_bytes() == bridge.CONTROLLER.read_bytes()
