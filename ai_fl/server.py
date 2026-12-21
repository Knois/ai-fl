"""MCP server: sound design for Serum 2 and control of the open FL Studio project."""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable
from datetime import datetime
from functools import lru_cache, partial
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Image
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import audio, compare, mix, music
from .fl import bridge, effects, flp
from .fl.bridge import FLError
from .fl.notes import pitch
from .fl.render import OUTPUT, render, stems
from .fl.studio import Studio
from .serum import build, catalog, fit
from .serum import render as serum
from .serum.container import Preset, PresetError, read

INSTRUCTIONS = """serum_* tools create Serum 2 presets as files. The user loads them from Serum's preset
browser (User > AI). Read one or two factory presets of the same kind first: they show realistic values.
fl_* tools read and change the project open in FL Studio. Start with fl_status. They cannot load presets
or samples, place Playlist clips or save the project: ask the user to do that, or make a new project file
with fl_write_project, which takes Serum sounds, notes, clips, automation and a mixer with effects, but no
samples. fl_effects lists FL's own effects and their knobs; docs/mixing.md and docs/fl-effects.md tell how to use them.
When recreating a track, synthesize every instrument including drums and effects. Use the original only
for measurement and comparison. Never reuse its audio in clips, samples, noise oscillators, wavetables
or the rendered mix. Sequence MIDI and automation and render the saved project.
audio_compare and audio_compare_sound tell how ours differs, serum_fit turns knobs
until Serum sounds like an example, fl_render_stems and audio_balance find the levels and the master.
serum_render plays and compares sound variants without FL; fl_render_project turns a saved project into a
WAV and measures it; audio_analyze measures any audio files. Measurements show level, tone and width, not
taste: ask how it sounds before calling a sound finished."""

SOUND_HELP = """Modules and their parameters, e.g.
{"osc_a": {"wavetable": "Basic Mini", "octave": -1, "unison": 7, "detune": 0.15, "volume": 0.7},
 "sub": {"shape": "Triangle", "octave": -1, "route": "bypass"},
 "filter1": {"type": "MgL24", "cutoff": 0.4, "resonance": 15},
 "env1": {"attack": 0.005, "decay": 0.6, "sustain": 0.8, "release": 0.2},
 "lfo1": {"rate_hz": 0.3}, "macro1": {"name": "GROWL", "value": 0},
 "global": {"mono_toggle": true, "portamento_time": 0.08},
 "fx": [{"effect": "distortion", "mode": "kTapeSat", "drive": 30, "wet": 40}],
 "mods": [{"from": "lfo1", "to": "filter1.cutoff", "amount": 20, "bipolar": true}]}
Modules: osc_a osc_b osc_c noise sub, filter1-2, env1-4 (env1 is the amp), lfo1-10, macro1-8,
global, voice. Only osc_a feeds the filters by default: give every other source a
route (filter1, filter2, both, bypass). Effects run in list order and are modulated as fx1.wet.
A mod may also have "via" (a second source that scales it).
Use generated noise for track recreation, e.g. "noise": {"noise_type": "White"}.
For separate sample design tasks only, never from a reference track, a recorded note can supply a
wavetable via "osc_a": {"wavetable_from": {"file": "/full/path.wav", "pitch": 41,
"starts": [0.19, 0.47], "seconds": 0.27}}; starts are repeats of that note in seconds of the file. Its frames
follow the note in time: move table_pos over them with an envelope (attack = seconds, curve1 50, sustain 1) and
a mod to osc_a.table_pos with amount 100."""

# Knob scales that a parameter's range does not give away.
UNITS = {
    "filter": "cutoff 0..1, roughly 0.25=65Hz 0.35=130Hz 0.45=320Hz 0.55=700Hz 0.65=1.6kHz "
    "0.75=3.5kHz 0.85=7.5kHz (measured on a 24 dB low-pass); resonance, drive, wet in %",
    "env": "attack, hold, decay, release in seconds; sustain 0..1",
    "lfo": "rate_hz in Hz, or sync 1/4 or 1/8; amount and direction live in mods",
    "osc": "octave, pitch (semitones), fine (cents), volume 0..1, detune 0..1, table_pos 1..256",
    "fx": "wet, feedback, size in %; FXEQ, FXDelay, FXPhaser freq in Hz; FXComp attack and release in ms, "
    "thresh 0..1; FXDelay time in seconds unless beat-synced",
}

mcp = MCPServer("ai-fl", instructions=INSTRUCTIONS)

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITES_FILE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)


@lru_cache(maxsize=1)
def _index() -> dict[str, dict[str, Any]]:
    factory = {}
    for path in catalog.preset_files():
        if not path.is_relative_to(build.USER_DIR):
            factory[path.relative_to(catalog.ROOT / "Presets").as_posix()] = read(path).header
    return factory


def _presets() -> dict[str, dict[str, Any]]:
    own = {
        path.relative_to(catalog.ROOT / "Presets").as_posix(): read(path).header
        for path in sorted(build.USER_DIR.glob("*.SerumPreset"))
    }
    return _index() | own


def _find(name: str) -> tuple[str, Preset]:
    wanted = name.lower().removesuffix(".serumpreset")
    paths = [p for p in _presets() if p.lower().removesuffix(".serumpreset") == wanted]
    paths = paths or [p for p in _presets() if Path(p).stem.lower() == wanted]
    if len(paths) != 1:
        raise PresetError(f"{len(paths)} presets are named {name!r}; use a path from serum_find_presets")
    return paths[0], read(catalog.ROOT / "Presets" / paths[0])


@mcp.tool(annotations=READ_ONLY)
def serum_find_presets(
    query: Annotated[str, Field(description="Words to match in folder, name, author, tags, description")] = "",
    limit: Annotated[int, Field(ge=1, le=100)] = 25,
) -> dict[str, Any]:
    """Search the installed Serum 2 presets."""
    words = query.lower().split()
    hits = []
    for path, header in _presets().items():
        text = " ".join((path, header["presetAuthor"], header["presetDescription"], *header["tags"])).lower()
        if all(word in text for word in words):
            hits.append({"path": path, "tags": header["tags"], "about": header["presetDescription"][:120]})
    return {"total": len(hits), "presets": hits[:limit]}


@mcp.tool(annotations=READ_ONLY)
def serum_read_preset(
    name: Annotated[str, Field(description="Preset name or path from serum_find_presets")],
) -> dict[str, Any]:
    """Show how a preset is made, in the same form serum_create_preset takes."""
    try:
        path, preset = _find(name)
        return {"path": path, "about": preset.header["presetDescription"], "sound": build.describe(preset)}
    except PresetError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(annotations=READ_ONLY)
def serum_list_parameters(
    module: Annotated[str, Field(description="osc_a, noise, sub, filter1, env1, lfo1, global, mods, or an effect type")],
) -> dict[str, Any]:
    """List a module's parameters with the ranges and options this Serum accepts."""
    known = catalog.load()
    effects = {catalog.normalize(k).removeprefix("fx"): k for k in known.fx_types}
    wanted = catalog.normalize(module).removeprefix("fx")
    if module in build.MODULES:
        scopes = build.MODULES[module][1]
    elif module == "mods":
        scopes = ("ModSlot",)
    elif wanted in effects:
        scopes = (effects[wanted],)
    else:
        raise ToolError(f"modules: {', '.join(build.MODULES)}, mods; effects: {', '.join(sorted(effects))}")
    params: dict[str, Any] = {}
    for scope in scopes:
        for param in known.params.get(scope, {}).values():
            if param.options:
                params[catalog.snake(param.key)] = [name for name, _ in param.options.most_common()]
            elif param.is_flag:
                params[catalog.snake(param.key)] = "switch"
            else:
                params[catalog.snake(param.key)] = "{:g}..{:g}".format(*param.bounds)
    result: dict[str, Any] = {"parameters": dict(sorted(params.items()))}
    if module == "mods":
        result["sources"] = list(build.SOURCES)
    else:
        result["can_be_modulated"] = sorted(catalog.snake(k) for (s, _), (k, _) in known.targets.items() if s in scopes)
    family = "fx" if wanted in effects else "osc" if module in build.OSC_SLOTS else module.rstrip("0123456789")
    if family in UNITS:
        result["units"] = UNITS[family]
    return result


@mcp.tool(annotations=READ_ONLY)
def serum_list_wavetables(
    query: Annotated[str, Field(description="Part of a name or folder, e.g. 'analog' or 'vowel'")] = "",
) -> dict[str, Any]:
    """List the wavetables, convolution impulses and noise samples installed with Serum 2."""
    known, text = catalog.load(), query.lower()
    return {
        "wavetables": [name for name in known.tables if text in name.lower()],
        "impulses": [name for name in sorted(known.impulses) if text in name.lower()],
        "noise_samples": [name for name in known.noises if text in name.lower()],
    }


@mcp.tool(annotations=WRITES_FILE)
def serum_create_preset(
    name: Annotated[str, Field(description="Preset name, e.g. 'BA - Dark Reese'")],
    sound: Annotated[dict[str, Any], Field(description=SOUND_HELP)],
    description: Annotated[str, Field(description="One line shown in Serum's browser")] = "",
    tags: Annotated[list[str] | None, Field(description="Browser tags; Wavetable plus Mono or Poly if omitted")] = None,
    base: Annotated[str | None, Field(description="Start from this preset instead of a blank one")] = None,
    overwrite: Annotated[bool, Field(description="Replace a preset of this name made by this tool")] = False,
) -> dict[str, Any]:
    """Build a Serum 2 preset and save it to the User > AI folder.

    With a base, only the named parameters change; fx replaces the main effect
    chain and mods are added to the existing ones.
    """
    try:
        origin = _find(base)[1] if base else None
        preset = build.build(catalog.load(), sound, origin)
        if tags is None:
            mono = sound.get("global", {}).get("mono_toggle")
            tags = origin.header["tags"] if origin else ["Wavetable", "Mono" if mono else "Poly"]
        build.rename(preset, name, description, tags)
        path = build.save(preset, overwrite)
    except PresetError as exc:
        raise ToolError(str(exc)) from exc
    return {"path": str(path), "sound": build.describe(preset)}


CHANGES_PROJECT = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)

Channel = Annotated[int | str, Field(description="Channel number from fl_status, or its name")]
OptionalChannel = Annotated[int | str | None, Field(description="Channel holding an instrument")]
EffectTrack = Annotated[int | None, Field(ge=0, description="Mixer track of an effect; 0 is the master")]
EffectSlot = Annotated[int | None, Field(ge=1, description="Effect slot on that track; 1 is the top one")]
Pattern = Annotated[int | None, Field(ge=1, description="Pattern number; the current one if omitted")]

_studio = Studio()
_fl_lock = threading.Lock()


def _fl(action: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    # Tools may run in parallel threads, but a change is several steps in FL.
    with _fl_lock:
        try:
            return action()
        except FLError as exc:
            raise ToolError(str(exc)) from exc


@mcp.tool(annotations=READ_ONLY)
def fl_status() -> dict[str, Any]:
    """Show the open FL Studio project: tempo, pattern, channels with their plugins, mixer tracks in use."""
    return _fl(_studio.status)


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_transport(
    playing: bool | None = None,
    tempo: Annotated[float | None, Field(description="BPM")] = None,
    mode: Literal["pattern", "song"] | None = None,
) -> dict[str, Any]:
    """Start or stop playback, set the tempo, switch between pattern and song mode."""
    return _fl(lambda: _studio.transport(playing, tempo, mode))


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_pattern(
    number: Pattern = None,
    new: Annotated[bool, Field(description="Select the first unused pattern")] = False,
    name: str | None = None,
    beats: Annotated[int | None, Field(ge=1, le=999, description="Length; 4 is one bar of 4/4")] = None,
) -> dict[str, Any]:
    """Select a pattern or start a new one, and optionally name it and set its length."""
    return _fl(lambda: _studio.pattern(number, new, name, beats))


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_channel(
    channel: Channel,
    name: str | None = None,
    volume_db: float | None = None,
    pan: Annotated[float | None, Field(description="-1 left .. 1 right")] = None,
    mute: bool | None = None,
    mixer_track: Annotated[int | None, Field(ge=0, description="Send the channel to this mixer track")] = None,
) -> dict[str, Any]:
    """Change a Channel Rack channel. With only a channel given, just shows it."""
    return _fl(lambda: _studio.set_channel(channel, name, volume_db, pan, mute, mixer_track))


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_mixer_track(
    track: Annotated[int, Field(ge=0, description="0 is the master")],
    name: str | None = None,
    volume_db: float | None = None,
    pan: Annotated[float | None, Field(description="-1 left .. 1 right")] = None,
    mute: bool | None = None,
    sends: Annotated[
        dict[int, bool | float] | None,
        Field(description="Routes to other tracks: true or false, or their level in dB, e.g. {0: true, 20: -12}"),
    ] = None,
) -> dict[str, Any]:
    """Change a mixer track. With only a track given, just shows it and where it sends to."""
    return _fl(lambda: _studio.set_mixer_track(track, name, volume_db, pan, mute, sends))


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_effect_slot(
    track: Annotated[int, Field(ge=0, description="Mixer track; 0 is the master")],
    slot: Annotated[int, Field(ge=1, description="1 is the top one")],
    on: Annotated[bool | None, Field(description="False bypasses the effect, e.g. to compare with and without")] = None,
    mix: Annotated[float | None, Field(ge=0, le=1, description="How much of the effect is heard; 1 is all")] = None,
) -> dict[str, Any]:
    """Switch an effect of the open project on or off, or blend it with the dry sound. Its knobs stay."""
    return _fl(lambda: _studio.effect_slot(track, slot, on, mix))


@mcp.tool(annotations=READ_ONLY)
def fl_effects(
    name: Annotated[str | None, Field(description="Effect to look at; all are listed if omitted")] = None,
    query: Annotated[str, Field(description="Words a knob's name must contain")] = "",
) -> dict[str, Any]:
    """FL's own effects as fl_write_project puts them on inserts: their knobs, what each shows, their presets.

    FL is not needed. The texts also suit fl_set_plugin_parameters. docs/fl-effects.md tells what to take for what.
    """
    try:
        return effects.describe(name, query) if name else {"effects": effects.names()}
    except FLError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(annotations=READ_ONLY)
def fl_list_plugins(kind: Literal["instrument", "effect"] = "instrument") -> dict[str, Any]:
    """List the plugins fl_add_plugin can add: those in FL's Add menu."""
    return _fl(lambda: {"plugins": _studio.menu.offered(kind)})


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_add_plugin(
    name: Annotated[str, Field(description="As in fl_list_plugins, e.g. 'Serum 2'")],
    mixer_track: Annotated[
        int | None, Field(ge=0, description="For an effect: the mixer track to put it on; 0 is the master")
    ] = None,
) -> dict[str, Any]:
    """Add an instrument on a new channel, or with mixer_track an effect to that track.

    FL comes to the front and opens the plugin's window. fl_undo removes the plugin
    again as long as nothing else was changed in the project since.
    """
    return _fl(lambda: _studio.add_plugin(name, mixer_track))


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_plugin_presets(
    channel: OptionalChannel = None,
    track: EffectTrack = None,
    slot: EffectSlot = None,
    query: Annotated[str, Field(description="Part of a preset name to list only those")] = "",
    select: Annotated[int | str | None, Field(description="Preset to load: its number or name")] = None,
) -> dict[str, Any]:
    """List the presets of a loaded plugin, or load one. Works for FL's own plugins.

    Most VSTs, Serum 2 among them, keep presets in a browser of their own that FL
    cannot reach; this tool says so then. Loading a preset replaces all knob settings.
    """
    return _fl(lambda: _studio.presets(_studio.plugin(channel, track, slot), query, select))


@mcp.tool(annotations=READ_ONLY)
def fl_plugin_parameters(
    channel: OptionalChannel = None,
    track: EffectTrack = None,
    slot: EffectSlot = None,
    query: Annotated[str, Field(description="Words a parameter name must contain, e.g. 'filter cutoff'")] = "",
    limit: Annotated[int, Field(ge=1, le=300)] = 60,
) -> dict[str, Any]:
    """Search the knobs of a loaded plugin, native or VST, with their current settings."""
    return _fl(lambda: _studio.parameters(_studio.plugin(channel, track, slot), query, limit))


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_set_plugin_parameters(
    values: Annotated[
        dict[str, float | str],
        Field(
            description="Parameter name or id to a knob position 0..1, or to the text the plugin should show: "
            "'800 Hz', '-6 dB', '1/4', 'Low 24'. Text is found by moving the knob, so avoid it while recording."
        ),
    ],
    channel: OptionalChannel = None,
    track: EffectTrack = None,
    slot: EffectSlot = None,
) -> dict[str, Any]:
    """Turn knobs of a loaded plugin and report what it shows afterwards."""
    return _fl(lambda: _studio.set_parameters(_studio.plugin(channel, track, slot), values))


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_automate(
    control: Annotated[
        str,
        Field(
            description="Name or id of a plugin parameter; or 'channel volume' / 'channel pan' with a channel; "
            "or 'volume' / 'pan' with a track and no slot"
        ),
    ],
    points: Annotated[
        list[dict[str, Any]],
        Field(
            min_length=2,
            max_length=200,
            description="Each: beat from the start of the pattern, and value: a position 0..1, or for plugins the "
            'text it should show, e.g. [{"beat": 0, "value": "200 Hz"}, {"beat": 16, "value": "4 kHz"}]. '
            "FL moves in straight lines of knob position between them",
        ),
    ],
    channel: OptionalChannel = None,
    track: EffectTrack = None,
    slot: EffectSlot = None,
    pattern: Pattern = None,
) -> dict[str, Any]:
    """Automate a control inside a pattern.

    FL can only record automation, so this plays the pattern twice, audibly: once to
    record and once to check. The pattern has to be long enough; use one of its own to
    keep automation separate from notes. Playback must be stopped.
    """

    def run() -> dict[str, Any]:
        try:
            curve = [(float(point["beat"]), point["value"]) for point in points]
        except (KeyError, TypeError, ValueError) as exc:
            raise FLError("each point needs a beat and a value") from exc
        return _studio.automate(control, curve, channel, track, slot, pattern)

    return _fl(run)


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_watch_peaks(
    seconds: Annotated[float, Field(gt=0, le=300)] = 8,
    play: Annotated[bool, Field(description="Start playback for this time if the project is stopped")] = True,
) -> dict[str, Any]:
    """Watch the mixer's meters while the project plays and report the highest peak of every track in dB.

    Pass the length of the loudest part. over marks tracks above 0 dB. Peaks between
    two looks of the meter can be missed: for exact levels render and measure.
    """
    return _fl(lambda: _studio.watch_peaks(seconds, play))


@mcp.tool(annotations=READ_ONLY)
def fl_playlist() -> dict[str, Any]:
    """List the Playlist's markers and its named or muted tracks. Clips cannot be read."""
    return _fl(_studio.playlist)


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_playlist_track(
    track: Annotated[int, Field(ge=1)],
    name: Annotated[str | None, Field(description="Empty text brings the default name back")] = None,
    color: Annotated[str | None, Field(description="#RRGGBB")] = None,
    mute: bool | None = None,
) -> dict[str, Any]:
    """Name, color or mute a Playlist track."""
    return _fl(lambda: _studio.set_playlist_track(track, name, color, mute))


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_add_markers(
    markers: Annotated[
        list[dict[str, Any]],
        Field(min_length=1, max_length=50, description='E.g. [{"bar": 1, "name": "Intro"}, {"bar": 17, "name": "Drop"}]'),
    ],
) -> dict[str, Any]:
    """Add section markers to the Playlist. Bars are counted from 1 in the project's main time signature."""

    def run() -> dict[str, Any]:
        try:
            wanted = [(float(marker["bar"]), str(marker["name"])) for marker in markers]
        except (KeyError, TypeError, ValueError) as exc:
            raise FLError("each marker needs a bar and a name") from exc
        return _studio.add_markers(wanted)

    return _fl(run)


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_steps(
    channel: Channel,
    steps: Annotated[str | None, Field(description="x = hit, - = rest, e.g. 'x--- x--- x--- x---'")] = None,
    pattern: Pattern = None,
) -> dict[str, Any]:
    """Read a channel's step sequencer row, or replace it."""
    return _fl(lambda: _studio.steps(channel, pattern, steps))


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_read_notes(channel: Channel, pattern: Pattern = None) -> dict[str, Any]:
    """Read a channel's piano roll notes. FL comes to the front for a moment.

    Times are in beats. If notes are selected in the piano roll, FL returns only those.
    """
    return _fl(lambda: _studio.notes(channel, pattern))


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_write_notes(
    channel: Channel,
    notes: Annotated[
        list[dict[str, Any]],
        Field(
            description="Each: pitch (0..127 or a name, C5 = 60), start and length in beats, "
            "optional velocity 0..1 (0.8), pan 0..1 (0.5), slide, porta"
        ),
    ],
    pattern: Pattern = None,
    replace: Annotated[bool, Field(description="Remove the notes already there first")] = True,
) -> dict[str, Any]:
    """Write piano roll notes for a channel. FL comes to the front for a moment."""
    return _fl(lambda: _studio.notes(channel, pattern, notes, replace))


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_play_note(
    channel: Channel,
    note: Annotated[int | str, Field(description="0..127 or a name, C5 = 60")] = 60,
    seconds: Annotated[float, Field(gt=0, le=8)] = 1.0,
    velocity: Annotated[float, Field(gt=0, le=1)] = 0.8,
) -> dict[str, Any]:
    """Play one note on a channel so the user can hear its sound. Changes nothing."""
    return _fl(lambda: _studio.play_note(channel, pitch(note), seconds, velocity))


@mcp.tool(annotations=CHANGES_PROJECT)
def fl_undo() -> dict[str, Any]:
    """Take back the latest change made by these tools in this project."""
    return _fl(_studio.undo)


MEASURES = """loudness_lufs is the perceived level, loudest_30s that of the loudest passage of a longer file, which
is what loud masters are compared by. true_peak_dbtp is the peak between samples, which a limiter's ceiling has to
keep low. Band db values are relative to the whole sound, so they compare tone regardless of level; correlation is 1
for mono, 0 for wide, negative when the band cancels out in mono. attack_ms runs to within 3 dB of the loudest moment,
so it reads far too long for detuned sounds that beat. partials are the strongest peaks. over_time follows level and
brightness."""


@mcp.tool(
    annotations=WRITES_FILE,
    description="Render a saved .flp to a new WAV and measure it.\n\nRuns a second, separate FL Studio for a few "
    "seconds or longer; the open one is not touched. Only what is saved in the file is rendered: ask the user to "
    "save first. FL renders the Playlist, so a project with an empty Playlist gives silence; saved in pattern mode, "
    "it gives one pattern. "
    "Two renders of one project may differ slightly.\n" + MEASURES,
)
def fl_render_project(
    project: Annotated[str, Field(description="Full path of the .flp file")],
    max_minutes: Annotated[float, Field(gt=0, le=60)] = 10,
) -> dict[str, Any]:
    path = Path(project)

    def run() -> dict[str, Any]:
        with _studio.bridge.exclusive():
            output = render(path, max_minutes * 60)
        saved = datetime.fromtimestamp(path.expanduser().stat().st_mtime)
        return {"project_saved": saved.isoformat(" ", "seconds"), **_measure(output)}

    return _fl(run)


@mcp.tool(annotations=WRITES_FILE)
def fl_render_stems(
    project: Annotated[str, Field(description="Full path of the .flp file")],
    channels: Annotated[list[str] | None, Field(description="Names of channels; all that play if omitted")] = None,
    max_minutes: Annotated[float, Field(gt=0, le=60, description="For each channel")] = 10,
) -> dict[str, Any]:
    """Render every channel that plays in a saved .flp alone into a WAV of its own, e.g. for audio_balance.

    Each takes a run of a second FL Studio, so a full song needs minutes. Samplers and audio clips count as
    channels too. The files hold the level at which a channel enters the master, before the master's own fader,
    equalizer and effects, and may exceed full scale. Automation and the effects on other mixer tracks stay, but an
    effect that listens to another channel, such as a sidechain, hears nothing. A channel that is silent, as it is
    muted somewhere, gets no file. The project file is not changed.
    """

    def run() -> dict[str, Any]:
        with _studio.bridge.exclusive():
            return {"stems": stems(Path(project), channels, max_minutes * 60)}

    return _fl(run)


@mcp.tool(annotations=WRITES_FILE)
def fl_write_project(
    output: Annotated[str, Field(description="Full path of the new .flp; an existing file is never replaced")],
    tempo: Annotated[float, Field(ge=10, le=522)],
    channels: Annotated[
        list[dict[str, Any]],
        Field(
            min_length=1, max_length=100,
            description="Serum 2 channels, each: name, preset (a preset name) and/or sound (as in serum_create_preset), "
            "insert (mixer track; 0, the master, if omitted), volume_db (0 = as Serum puts it out; what the fader "
            "cannot add is added inside Serum), color like #B33C4D. Inserts of the built-in base: 2-4 BASS, 6-10 LEAD, "
            "11 KICK, 12 kick effects, 13-16 SNARE, 17-20 HATS",
        ),
    ],
    patterns: Annotated[
        list[dict[str, Any]],
        Field(
            description='Each pattern has a name, bars, optional color and notes by channel as '
            '[pitch, start, length, velocity]. Pitch is a number or name (C5 = 60). Times are in beats from the '
            'pattern start. Velocity is over 0 and at most 1 (default 0.8). The writer shortens notes at the '
            'pattern end. Use a longer pattern for sustained notes, e.g. '
            '{"name": "Verse", "bars": 2, "notes": {"Bass": [["C3", 3.5, 1.5, 0.8]]}}'
        ),
    ],
    clips: Annotated[
        list[dict[str, Any]],
        Field(
            description="Playlist clips, each: pattern (its name), track, bar (from 1), times (repeats in a row), "
            "bars (length, if not the whole pattern), offset_bars (where in the pattern it begins). A clip ends with its "
            "pattern at the latest"
        ),
    ],
    automation: Annotated[
        list[dict[str, Any]] | None,
        Field(
            description='Automation clips, each: name, track, points as [bar, value 0..1], times, color, and the channel '
            'and macro (1-8) to turn. Without a channel, name an automation clip of the base project, once each: "kick '
            'chain" and "snare chain" duck inserts 2-4 and 6-10 of the built-in one. Those rest at 0.8 and duck below '
            'it, e.g. [[1, 0.8], [1.01, 0.5], [1.25, 0.8]] with times'
        ),
    ] = None,
    tracks: Annotated[dict[int, str] | None, Field(description="Names of Playlist tracks by number")] = None,
    master: Annotated[
        dict[str, float] | None,
        Field(
            description="Fruity Soft Clipper on the master: threshold (0.05-1) and output_db, as audio_balance gives them. "
            "Takes the place of one the base has there"
        ),
    ] = None,
    base: Annotated[
        str | None,
        Field(
            description="A 4/4 project to start from: the new one gets all it has, such as mixer, effects and channels, "
            "but not its patterns and clips. A cleaned copy of the user's template if omitted"
        ),
    ] = None,
    inserts: Annotated[
        list[dict[str, Any]] | None,
        Field(
            description="Mixer tracks to set up, each: insert (0 is the master), name, volume_db, pan -1..1, effects in "
            'their order, sends as {other insert: dB} such as {"20": -12} to one with a reverb, to_master (true). An '
            'effect: plugin (as in fl_effects), preset, settings like {"Ceiling": "-1 dB"} or a knob position 0..1, mix '
            "0..1 (1), on, sidechain (the insert a Fruity Limiter or Fruity Compressor listens to). They take the first "
            "free slots; on inserts 2-4 and 6-10 of the built-in base that is before the ducking"
        ),
    ] = None,
) -> dict[str, Any]:
    """Make a new FL Studio project file with Serum sounds, notes, Playlist clips and automation in place.

    FL is not needed and the open project is not touched: the user opens the file, or fl_render_project
    renders it. Map sounds that move to named macros and automate those. 4/4 only.
    """

    def run() -> dict[str, Any]:
        allowed = {"name", "preset", "sound", "insert", "volume_db", "color"}
        made = []
        for number, channel in enumerate(channels, 1):
            if unknown := set(channel) - allowed:
                raise FLError(f"channel {number} takes {', '.join(sorted(allowed))}, not {', '.join(sorted(unknown))}")
            name = str(channel.get("name") or "")
            try:
                made.append(channel | {"name": name, "preset": _made(channel)})
            except PresetError as exc:
                raise FLError(f"channel {name or number!r}: {exc}") from exc
        return flp.write(
            Path(output), tempo, made, patterns, clips, automation, tracks, master, Path(base) if base else None, inserts
        )

    return _fl(run)


def _made(wanted: dict[str, Any]) -> Preset:
    """The preset a channel asks for, named after the channel if it is a new sound."""
    base, sound = wanted.get("preset"), wanted.get("sound")
    if not (base or sound):
        raise PresetError("give a preset, a sound or both")
    preset = _find(str(base))[1] if base else None
    if sound:
        tags = preset.header["tags"] if preset else ["Wavetable", "Poly"]
        preset = build.build(catalog.load(), sound, preset)
        build.rename(preset, str(wanted.get("name") or "Sound"), "", tags)
    return preset


def _measure(path: Path, start: float = 0.0, seconds: float | None = None) -> dict[str, Any]:
    try:
        return audio.analyze(path.expanduser(), start, seconds)
    except audio.AudioError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(
    annotations=READ_ONLY,
    description="Measure audio files (WAV, FLAC, MP3, OGG, AIFF); with several, also show how each differs from "
    "the first.\n\nUse start and seconds to compare the same passage of two renders.\n" + MEASURES,
)
def audio_analyze(
    files: Annotated[list[str], Field(min_length=1, max_length=6, description="Full paths")],
    start: Annotated[float, Field(ge=0, description="Seconds from the beginning")] = 0.0,
    seconds: Annotated[float | None, Field(gt=0, description="Length to measure; to the end if omitted")] = None,
) -> dict[str, Any]:
    return _compared([_measure(Path(file), start, seconds) for file in files])


AudioFile = Annotated[str, Field(description="Full path of a WAV, FLAC, MP3, OGG or AIFF file")]
Start = Annotated[float, Field(ge=0, description="Seconds from the beginning")]
Length = Annotated[float | None, Field(gt=0, description="Seconds to listen to; to the end if omitted")]


@mcp.tool(annotations=READ_ONLY)
def audio_tempo_and_key(file: AudioFile, start: Start = 0.0, seconds: Length = None) -> dict[str, Any]:
    """Estimate the tempo and key of a loop or song, with alternatives.

    Half and double tempo are always listed: pick by genre. bars means that the file is exactly that many
    4/4 bars long at this tempo. The key is reliable for harmony, where it may still name the relative key
    (C major for A minor), and a guess for drums, effects or a lone voice. Without a beat or pitch a list is empty.
    """
    return _heard(lambda: music.tempo_and_key(Path(file).expanduser(), start, seconds))


@mcp.tool(annotations=READ_ONLY)
def audio_melody(
    file: AudioFile,
    tempo: Annotated[
        float | None, Field(ge=20, le=400, description="BPM, to get times in beats, ready for fl_write_notes")
    ] = None,
    start: Start = 0.0,
    seconds: Length = None,
) -> dict[str, Any]:
    """Turn a sung, whistled or played line into notes. One voice only: chords and mixes give nonsense.

    Covers 55 to 1400 Hz. Times are as performed: round them to the grid before writing them into FL, and
    drop the name field. detune_cents is how far the performer was from standard tuning, already compensated.
    """
    return _heard(lambda: music.melody(Path(file).expanduser(), tempo, start, seconds))


def _heard[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except audio.AudioError as exc:
        raise ToolError(str(exc)) from exc


Tempo = Annotated[float, Field(ge=20, le=400, description="BPM of both; must be exact, or bars drift apart")]
FirstBeat = Annotated[float, Field(description="Second of the original at which bar 1 begins; to the millisecond")]
OursFirstBeat = Annotated[float, Field(description="The same for ours; 0 for a render of FL")]
Original = Annotated[str, Field(description="Full path of the recording")]
Ours = Annotated[str, Field(description="Full path of our version")]


def _tracks(original: str, ours: str, tempo: float, beats: tuple[float, float]) -> list[compare.Track]:
    return [compare.Track.load(Path(f), compare.Grid(tempo, beat)) for f, beat in zip((original, ours), beats)]


@mcp.tool(annotations=READ_ONLY)
def audio_compare(
    original: Original,
    ours: Ours,
    tempo: Tempo,
    first_beat: FirstBeat,
    ours_first_beat: OursFirstBeat = 0.0,
    sections: Annotated[
        list[tuple[float, float]] | None,
        Field(description="Passages as [first bar, bar after the last], e.g. [[1, 9], [17, 33]]; every 8 bars if omitted"),
    ] = None,
    picture: Annotated[
        tuple[float, float] | None, Field(description="Also draw these bars, 2 to 8 of them, as two spectrograms")
    ] = None,
    picture_notes: Annotated[tuple[int, int], Field(description="Lowest and highest note drawn, C5 = 60")] = (36, 108),
) -> list:
    """Show how our version of a recording differs from it, section by section.

    All changes are ours minus original in dB. mid is what both speakers share, side what makes it wide; their
    values belong to the bands between band_hz, null where neither is heard. error_db is the mean size of these,
    weighted by audibility. too_loud and too_quiet are the notes whose level is most wrong. crest_db is how far peaks
    rise over the mean: a lower one in the original means that a limiter or clipper is at work there. cut_short names
    the file that ends within the section. The picture has the original above and ours below.
    Good numbers here do not mean that the sounds are the same: check each with audio_compare_sound.
    """

    def run() -> list[Any]:
        first, second = _tracks(original, ours, tempo, (first_beat, ours_first_beat))
        result: list[Any] = [compare.sections(first, second, sections)]
        if picture:
            result.append(Image(data=compare.picture(first, second, *picture, *picture_notes), format="png"))
        return result

    return _heard(run)


@mcp.tool(annotations=READ_ONLY)
def audio_compare_sound(
    original: Original,
    ours: Ours,
    notes: Annotated[
        list[dict[str, Any]],
        Field(
            min_length=1, max_length=compare.MAX_NOTES,
            description="Notes or hits of one part where little else plays, each: bar (from 1, with a fraction: beat 3 of "
            "bar 5 is 5.5), beats (length), pitch (C5 = 60; leave out for drums)",
        ),
    ],
    tempo: Tempo,
    first_beat: FirstBeat,
    ours_first_beat: OursFirstBeat = 0.0,
) -> dict[str, Any]:
    """Compare a single sound with the recording: partials, tuning, voices, attack and tail.

    Changes are ours minus original in dB, null where neither is heard. partials_change is the median over
    the notes for partials 1 to 8; differences between the notes show a sound that moves over the song. cents is
    how far the strongest tone is off the note, spread_cents how widely detuned voices scatter around it (their
    standard deviation), which says nothing unless it exceeds cents_resolution. after_onset has the bands
    between band_hz for four windows after the beginning: a missing click, a short tail or mono noise show there.
    """

    wanted = []
    for note in notes:
        try:
            if set(note) - {"bar", "beats", "pitch"}:
                raise ValueError("unknown field")
            made = {"bar": float(note["bar"]), "beats": float(note.get("beats", 1))}
            wanted.append(made | ({"pitch": pitch(note["pitch"])} if note.get("pitch") is not None else {}))
        except (KeyError, TypeError, ValueError, FLError) as exc:
            raise ToolError(f"a note needs a bar, and takes beats and a pitch, not {note!r}: {exc}") from exc
    return _heard(lambda: compare.sound(*_tracks(original, ours, tempo, (first_beat, ours_first_beat)), wanted))


@mcp.tool(annotations=READ_ONLY)
def audio_balance(
    original: Original,
    parts: Annotated[dict[str, str], Field(min_length=1, description="Files of fl_render_stems by channel name")],
    tempo: Tempo,
    first_beat: FirstBeat,
) -> dict[str, Any]:
    """Find the volumes and the master clipper that bring a mix closest to a recording. Takes a minute or two.

    Add change_db to the volume_db of every channel and give master to fl_write_project as it is. Parts that
    stand out probably have the wrong sound: a search can only turn them up or down. For parts that are hardly
    heard the recording says little: they only move with the others, so judge those by ear. In bars_without_parts
    the original plays something that none of the parts has; they are left out of the search.
    """

    def run() -> dict[str, Any]:
        tracks = {name: partial(compare.Track.load, Path(file), compare.Grid(tempo)) for name, file in parts.items()}
        return mix.balance(compare.Track.load(Path(original), compare.Grid(tempo, first_beat)), tracks)

    return _heard(run)


def _compared(results: list[dict[str, Any]]) -> dict[str, Any]:
    for result in results[1:]:
        result["change_from_first"] = audio.difference(results[0], result)
    return {"files": results}


_serum_lock = threading.Lock()


@mcp.tool(
    annotations=WRITES_FILE,
    description="Play sounds through the installed Serum 2 without FL Studio, record each to a WAV and compare "
    "them with the first.\n\nUse it to try variants before serum_create_preset: nothing is added to Serum's "
    "library. Takes about 10 seconds per variant. The project's tempo is unknown here, so do not judge the speed of "
    "synced LFOs, and the channel, mixer and effects of the project are not heard.\n" + MEASURES,
)
def serum_render(
    variants: Annotated[
        list[dict[str, Any]],
        Field(
            min_length=1,
            max_length=6,
            description="Each: base (a preset name, as is or to start from) and/or sound (as in "
            'serum_create_preset), optional label, e.g. [{"base": "BA - AI Dark Reese"}, '
            '{"base": "BA - AI Dark Reese", "sound": {"filter1": {"cutoff": 0.6}}, "label": "brighter"}]',
        ),
    ],
    notes: Annotated[
        list[dict[str, Any]] | None,
        Field(
            description="Each: pitch (0..127 or a name, C5 = 60), optional start (0) and length (2) in seconds, "
            "velocity 0..1 (0.8). One C5 if omitted; use the register the sound is meant for"
        ),
    ] = None,
    tail: Annotated[float, Field(ge=0, le=20, description="Seconds recorded after the last note")] = 1.0,
) -> dict[str, Any]:
    try:
        played = _serum_notes(notes or [{"pitch": 60}])
        sounds = []
        for number, variant in enumerate(variants, 1):
            base, sound = variant.get("base"), variant.get("sound")
            if not (base or sound) or set(variant) - {"base", "sound", "label"}:
                raise PresetError("a variant takes base, sound or both, and an optional label")
            preset = _find(base)[1] if base else None
            if sound or preset is None:
                preset = build.build(catalog.load(), sound, preset)
            sounds.append((str(variant.get("label") or (Path(base).stem if base else f"sound {number}")), preset))
        with _serum_lock:
            files = serum.render_all(sounds, played, tail, OUTPUT)
    except (PresetError, FLError) as exc:
        raise ToolError(str(exc)) from exc
    return _compared([_measure(file) for file in files])


@mcp.tool(annotations=READ_ONLY)
def serum_fit(
    sound: Annotated[dict[str, Any], Field(description="Where to start, as in serum_create_preset")],
    vary: Annotated[
        dict[str, tuple[float, float]],
        Field(
            description='Up to 8 parameters with the range to search, e.g. {"filter1.cutoff": [0.3, 0.8], '
            '"osc_a.detune": [0, 0.2], "fx1.wet": [0, 50], "mod2.amount": [0, 60]}; fx and mods count from 1, and an '
            "LFO's speed is lfo1.rate_hz"
        ),
    ],
    example: Annotated[str, Field(description="Full path of a recording in which the sound is heard")],
    notes: Annotated[
        list[dict[str, Any]],
        Field(
            min_length=1, max_length=fit.MAX_NOTES,
            description="What the example plays, each: pitch (C5 = 60), start in seconds after the start below, length",
        ),
    ],
    start: Annotated[float, Field(ge=0, description="Second of the file from which the example counts")] = 0.0,
    tonal: Annotated[bool, Field(description="Compare partials and tuning too; false for drums and noise")] = True,
    hz: Annotated[
        tuple[float, float], Field(description="Compare only between these, where no other instrument plays")
    ] = (20, 20000),
    tries: Annotated[int, Field(ge=20, le=fit.MAX_TRIES, description="0.1 to 0.3 s each")] = 200,
    base: Annotated[str | None, Field(description="Preset the sound is applied to, instead of a blank one")] = None,
) -> dict[str, Any]:
    """Search for the settings with which Serum comes closest to a recorded sound. Takes a minute or so.

    Build the sound's structure by hand first: the search only finds numbers for it. distance is in dB, 0 for
    the same sound; around 2 or 3 is close for a real recording. A parameter named in at_the_edge wants a wider
    range, or the sound lacks something. gain_db is what the result needs to reach the example's level.
    remaining shows what still differs, as in audio_compare_sound. The result's sound can go to
    serum_create_preset or fl_write_project.
    """
    try:
        played = _serum_notes(notes)
        with _serum_lock:
            return fit.fit(
                sound, {name: list(limits) for name, limits in vary.items()}, Path(example).expanduser(), start, played,
                tonal, tries, catalog.ROOT / "Presets" / _find(base)[0] if base else None, hz,
            )
    except (PresetError, FLError) as exc:
        raise ToolError(str(exc)) from exc


def _serum_notes(notes: list[dict[str, Any]]) -> list[serum.Note]:
    try:
        return [
            serum.Note(pitch(note["pitch"]), **{key: float(value) for key, value in note.items() if key != "pitch"})
            for note in notes
        ]
    except (KeyError, TypeError, ValueError) as exc:
        raise FLError(f"a note needs a pitch and takes start, length and velocity: {exc}") from exc


def main() -> None:
    if sys.argv[1:] == ["install"]:
        try:
            path, changed = bridge.install()
        except FLError as exc:
            sys.exit(str(exc))
        print(f"{'Installed' if changed else 'Already up to date'}: {path}")
        return
    mcp.run()


if __name__ == "__main__":
    main()
