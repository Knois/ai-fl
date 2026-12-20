# FL Studio: how it really behaves

Found by experiment; FL's own API documentation is silent or wrong on most of it. Facts that concern a single
file are comments in that file.

## The bridge

FL's Python has no sockets and no files, so `bridge.py` opens a virtual MIDI pair named `ai-fl` and FL links
`device_ai_fl.py` to it because of the `supportedDevices` line. Requests and replies are JSON in SysEx, one at a time.

- FL reads the script again whenever the port appears. That is how a new version gets in, and it also starts a new
  `session`: undo records of the old one are dropped. So the port is not closed or reopened without need.
- FL answers nothing while it loads a plugin. Pass `wait` to `Bridge.request` there; otherwise the
  bridge takes FL for dead and reopens the port.
- A change is acknowledged `SETTLE_TICKS` later, because FL still reports the old value in the same tick.
- macOS cuts off a virtual MIDI source that sends too much, for good (`BURST` in `bridge.py`). Ask for columns with
  one ranged call (`[start, stop]` replaces `null`) instead of many calls.
- Any FL that starts links the same port and would answer too. Code that starts one holds `Bridge.exclusive()`.
- `general.safeToEdit()` is 0 while a dialog is open; writes are refused then.

## Numbering

Channels are 1-based in the tools and 0-based, global (`useGlobalIndex`) in the API. Effect slots are 1-based in the
tools, 0-based in the API. Mixer tracks are the same in both, 0 being the master. Patterns and Playlist tracks
start at 1 in both. Pattern length is in **steps**, although the API docs say beats.

## What the API cannot do

- Load a preset into a VST, load a sample, place or read Playlist clips, tell the project's path, delete a
  channel or plugin (other than by undo), read automation, add automation other than by recording it.
- Save under a new name. `transport.globalTransport(midi.FPT_Save, 1)` does save a project that came from a file, over
  that file and without a question. `learn.py` uses it; no tool does, as it would replace the user's work.
- Choose an effect's sidechain input: it is no parameter (`docs/fl-effects.md`).
- Switch presets of most VSTs. Serum 2 shows FL 128 names `Prog 1`... that change nothing when selected; `presets()`
  refuses such lists. FL's own plugins work.
- Read notes: only piano roll scripts can, and FL has no call to start one (`notes.py`). While notes are selected,
  scripts see only those.

Automatable controls are numbers: `midi.REC_Chan_Vol + getRecEventId(channel)` and pan one above;
`CHANNEL_PLUGIN + getRecEventId + parameter` for an instrument; `MIXER_PLUGIN + getTrackPluginId(track, slot) +
parameter` for an effect; `REC_Mixer_Vol + getTrackPluginId(track, 0)` for a mixer track; `REC_Plug_Mute +
getTrackPluginId(track, slot)` for a slot's switch, 1 being on. Only that event switches a slot on:
`mixer.setPluginMuteState` switches it off whatever it is given, though `getPluginMuteState` tells the truth.

`mixer.getRouteToLevel` raises an error for a route that is off, and `setRouteTo` silently ignores one that would loop.

## Undo

FL's history takes some changes and not others:

| Enters FL's history | Does not |
| --- | --- |
| adding a plugin, switching a preset, markers, recorded automation | plugin knobs |
| channel name and volume, mixer track pan | steps, pattern name and length |

The rest is unchecked: read `general.getUndoHistoryCount()` before and after. Hence two kinds of record in `studio.py`:

- `_change` and `_try` remember old values and write them back. For anything that has a getter and a setter.
- `_record_in_fl` steps FL's own history back. For what has no setter. Pass `look`, which returns what the change shows
  as: the history alone cannot tell our change from one the user made in its place. If the project changed since, it
  refuses, because stepping back would take the user's work with it.

Stepping back a preset change also restores knobs that were turned before it.

## Focus and the Add menu

- Menu items can be read by name while FL is in the background, but the list of windows is empty until FL is in front.
- When FL gets the focus, its front plugin window does too, and FL selects that plugin's mixer track. An effect goes to
  the selected track. So: bring FL to the front, select the track, press, look where it landed, retry.
- The Add menu holds the favorites of FL's plugin database, not every installed plugin. Its names are English. It does
  not exist for us before FL was in front once, nor while the screen is locked.
- Opening another project while the current one has changes brings up a question; `safeToEdit` is 0 until it is
  answered.
- Shortcuts are sent as key codes: the user's keyboard layout is not Latin.

## Recording automation

- Arming record opens the modal dialog "Recording" unless the user has switched it off. Nothing is recorded while it is
  open, though FL plays.
- While recording, playback holds at the end of a pattern; otherwise it starts the pattern over.
- `general.processRECEvent(event, 0..FromMIDI_Max, REC_MIDIController)` is what FL records. There is no way to read
  the result, so `automate()` plays the pattern again and watches the control.

## Command-line render

The only form that works on macOS is `OsxFL -R <project.flp> -Ewav`, with no space anywhere in the path. The forms in
the manual (`-F`, `-O`) start FL and quit without rendering or an error. The WAV appears next to the `.flp` as given,
so `fl/render.py` links the project into a folder of its own.

- It runs as a second instance next to the user's FL, without taking the focus, and writes FL's settings on exit: the
  linked path shows up in FL's recent files.
- It renders what is saved, with the export settings FL keeps itself (here 16-bit WAV). Others report that an empty
  Playlist gives a bar of silence, and that plugins render at draft quality; neither was checked.
- Two renders of one project differ a little, even in length: compare measurements, never samples.
- A project whose samples were moved or deleted opens a window "Problems loading the project" and waits there until the
  timeout. Channel event 196 holds FL sample paths. Check [Serum's own sample paths](serum.md#stereo-multisamples)
  inside the plugin state as well.
- Time depends on the plugins: 4:25 of music with 12 Serums took 21 s, another project full of Serum about as long
  as it plays.

## Writing a project file

A `.flp` written by `fl/flp.py` does what the API cannot: presets loaded inside Serum, clips in the Playlist, automation
clips, mixer inserts. FL 26.1.3 opens and renders it. The format is undocumented and changes between versions, so new
channels, clips and links are copies of those in `fl/base.flp`, with other contents. That is the user's template without
its Spire: mixer groups BASS to HATS, where "kick chain" and "snare chain" duck BASS and LEAD and rest at 0.8. It
carries the registration data that FL writes into every project, so it is not for publishing. Another project given as
`base` keeps all it has but its patterns and clips, time markers and names of Playlist tracks included. New channels
are copies of those in `base.flp` even then, as its own Serums have settings that copies would inherit.

If an FL update changes the format, open `base.flp`, save it under a new name and put that in its place (not tried yet).

A file is `FLhd` (its last two fields: channel count, 96 ticks per beat), `FLdt` and then events: an id and a value.
Ids from 0 have 1 byte, from 64 two, from 128 four, from 192 a length prefix. FL 26 puts a part of another form first:
keep everything before event 237 (`ed 10`) as raw bytes.

| What | Where |
| --- | --- |
| Tempo | In the raw part: `9c`, BPM × 1000 as 32 bits, `43` and the selected pattern as 16 bits, `09`, then 1 for song mode. In pattern mode a render holds one pattern. |
| Time signature | In the raw part: `11 04 12 04` is 4/4 |
| Channel | Starts at event 64 (index); 0 on or off, 203 name, 128 colour, 104 mixer insert, 132 cut group (0, or clones cut each other off) |
| Kind of channel | 21: 0 sampler, 2 plugin, 4 audio clip, 5 automation clip |
| Rack group | 145 in a channel: which of the names in 231 it belongs to. Every project has its own list. 146 is the one shown, -1 for all. |
| Channel volume | Second 32-bit number of event 219; 12800 is the unchanged position of the knob below, which still adds 3 dB to the plugin |
| Serum's sound | Event 213, chunk 53: processor state and controller state, both in the preset's envelope. Macro names live in the controller's. Chunk 52 is the VST3 class id, which tells Serum 2 from its effect version. |
| Pattern | 65 number, 224 notes of 24 bytes; names, colours and lengths (193, 150, 164) follow after the first channel, each group behind a 65 |
| Playlist | 233, 88 bytes a clip: start, 20480, item, length, 500 - track. Item is 20480 + pattern, or the channel of an automation or audio clip. |
| Automation clip | A channel with points in 234, and an event 227 that links it to `0x8000 + parameter` of a channel. Serum 2's Macros 1 to 8 are 440 to 447. |
| Mixer | 225, records of 12 bytes: 0, parameter, `0x7000` + 64 × insert + slot, value. `0x1fc0` is the volume (12800 unchanged), `0x1fc1` pan (±6400), `0x1fc2` separation (±64), `0x1fd0` to `0x1fd2` the equalizer (dB × 100), `0x1f00` a slot's switch, `0x1f01` its mix, `0x2000` + target the level of a send on the curve below, missing if unchanged. The insert numbered 501 is "Current". |
| Mixer track | 204 its name, if it has one, right before 236; then its ten slots; 235 a byte per target it sends to, up to the last one |
| Automated control | Links (227) name it by that same pair, the place being the channel's number for a channel (7 is its mute) and `0x4000` for the project (5 is the tempo). 216 holds the values at the start of the song in such records. |
| Effect | Its slot ends with event 98; 212 repeats its insert and slot, 201 is its name, 213 its state. FL loads its own effects from a name alone, with an empty state. Most states are a version and one 32-bit number per knob (`effects.json`); a factory preset (`.fst`) holds the same in its 213. |
| Playlist track | 238 (number first, byte 12 is 0 if muted), 43 (1 if it has a name), then 239 with that name |

Do not rely on an event being there because `base.flp` has it: of 18 projects of the user, 12 lacked 252 and 253 after
the first channel. Try a change to the reader on all projects at hand, in memory.

A stem is a copy of the project from which the notes and audio clips of all other channels are gone, and the master's
effects, pan and equalizer with them. Switching the others off is not enough: automation of their mute switches them on
again. It is turned down at the master's fader to fit a 16-bit WAV, as a compressor on an insert would answer to a
quieter channel. One that listens to another channel hears nothing, though: such ducking is missing from a stem. The
stems of a project with audio clips add up to its own render within 0.03 dB. Not handled: a master volume recorded into
a pattern, and plugins that sound without notes.

Volume knobs share one curve, (e^2.4x - 1) / (e^2.4 - 1) with x as the share of 12800: half the way is -12.7 dB, the end
at 125 % is +5.6. More gain than that has to come from inside Serum (`serum.md`).

Fruity Soft Clipper keeps two 32-bit numbers, threshold and post gain. `mix.soft_clip()` repeats it: the sum of stems
put through it matched FL's own render of the whole song to 0.01 dB.

The kick chain of the base ducks inserts 6-10 together with 2-4, by one curve; each of them holds three Fruity
Balances, in slots 8 to 10. What a value of the chain does, measured on insert 2 in a render: 0.8 is 0 dB, 0.7 -2.9,
0.6 -5.8, 0.5 -9.2, 0.4 -12.7, 0.3 -16.9, 0.2 -22.0, 0.1 -29.2, 0.05 -35.8. A part that needs another depth goes to
an insert outside these, with a gain of its own to automate (`serum.md`: a macro on `utils`). In one recording the
bass ducked by 15 dB and the synths by about 5: with one curve for both, the dense bars had a dark gap after every
kick that the recording lacks.

### Notes across pattern boundaries

`fl_write_project` takes note starts and lengths in beats from the start of the pattern. In `flp._rows` the
writer limits each length to `min(length, 4 * bars - start)` before rounding to ticks. In a one-bar pattern
`[71, 3.5, 1.5, 0.8]` therefore lasts half a beat. Repeating the clip repeats the shortened note.

When the key should stay down across a bar line, put both bars in one pattern and give the Playlist clip
room for the full phrase. At 96 ticks per beat the example then lasts 144 ticks instead of 48. Read the PPQ
of other templates as a 16-bit number at byte 12 of the file, offset 4 of the `FLhd` data. In event 224 each 24-byte note holds the start at
offset 0 and length at offset 8, both unsigned little-endian 32-bit ticks. See `test_notes_reach_their_channels`
in `tests/test_flp.py`. Check the rendered release separately, especially before another note of the same pitch.
