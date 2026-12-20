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

- Load a preset into a VST, load a sample, place or read Playlist clips, save, tell the project's path, delete a
  channel or plugin (other than by undo), read automation, add automation other than by recording it.
- Switch presets of most VSTs. Serum 2 shows FL 128 names `Prog 1`... that change nothing when selected; `presets()`
  refuses such lists. FL's own plugins work.
- Read notes: only piano roll scripts can, and FL has no call to start one (`notes.py`). While notes are selected,
  scripts see only those.

Automatable controls are numbers: `midi.REC_Chan_Vol + getRecEventId(channel)` and pan one above;
`CHANNEL_PLUGIN + getRecEventId + parameter` for an instrument; `MIXER_PLUGIN + getTrackPluginId(track, slot) +
parameter` for an effect; `REC_Mixer_Vol + getTrackPluginId(track, 0)` for a mixer track.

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
- The Add menu holds the favorites of FL's plugin database, not every installed plugin. Its names are English.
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
- Time depends on the plugins: 4:25 of music with 12 Serums took 21 s, another project full of Serum about as long
  as it plays.

## Writing a project file

A `.flp` written by `fl/flp.py` does what the API cannot: presets loaded inside Serum, clips in the Playlist, automation
clips, mixer inserts. FL 26.1.3 opens and renders it. The format is undocumented and changes between versions, so new
channels, clips and links are copies of those in a base saved by the installed FL, with other contents. `fl/base.flp` is
the user's template without its Spire: mixer groups BASS to HATS, where "kick chain" and "snare chain" duck BASS and
LEAD. It carries the registration data that FL writes into every project, so it is not for publishing.

If an FL update changes the format, open `base.flp`, save it under a new name and take that as the base (not tried yet).

A file is `FLhd` (its last two fields: channel count, 96 ticks per beat), `FLdt` and then events: an id and a value.
Ids from 0 have 1 byte, from 64 two, from 128 four, from 192 a length prefix. FL 26 puts a part of another form first:
keep everything before event 237 (`ed 10`) as raw bytes.

| What | Where |
| --- | --- |
| Tempo | In the raw part: `9c`, BPM × 1000 as 32 bits, `43 01 00 09`, then 1 for song mode. In pattern mode a render holds one pattern. |
| Channel | Starts at event 64 (index); 0 on or off, 203 name, 128 colour, 104 mixer insert, 132 cut group (0, or clones cut each other off) |
| Channel volume | Second 32-bit number of event 219; 12800 is the unchanged position of the knob below, which still adds 3 dB to the plugin |
| Serum's sound | Event 213, chunk 53: processor state and controller state, both in the preset's envelope. Macro names live in the controller's. Chunk 52 is the VST3 class id, which tells Serum 2 from its effect version. |
| Pattern | 65 number, 224 notes of 24 bytes; names, colours and lengths (193, 150, 164) follow after the first channel |
| Playlist | 233, 88 bytes a clip: start, 20480, item, length, 500 - track. Item is 20480 + pattern, or the channel of an automation clip. |
| Automation clip | A channel with points in 234, and an event 227 that links it to `0x8000 + parameter` of a channel. Serum 2's Macros 1 to 8 are 440 to 447. |
| Playlist track | 238 (number first), 43, then 239 with its name, if it has one |

Volume knobs share one curve that is no plain formula (`KNOB` in `mix.py`): half the way is -13 dB, 125 % is +5.6. More
gain than that has to come from inside Serum (`serum.md`).

Fruity Soft Clipper keeps two 32-bit numbers, threshold and post gain. `mix.soft_clip()` repeats it: the sum of stems
put through it matched FL's own render of the whole song to 0.02 dB.
