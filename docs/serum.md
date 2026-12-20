# Serum 2

Xfer documents neither the preset format nor the plugin state. The factory presets on disk are the reference:
`catalog.py` learns parameters, ranges, options, modulation targets, wavetables and the blank preset from them, so
nothing is listed by hand and a Serum update is picked up by itself.

## Preset file

`container.py` writes magic, JSON header, sizes and a zstd frame with CBOR. Serum is strict about the CBOR: sorted keys,
floats as 32 bits when lossless and else 64. `tests/test_serum.py` rebuilds every factory preset byte for byte; keep it
passing, it is the only proof that the writer is right.

- A bool or int inside `plainParams` **crashes the host**, FL included. `pack()` refuses it: never write a preset or
  state around it.
- Header and tree hold the same identity fields and must agree (`SHARED_KEYS`).
- A parameter at its default is left out. Writing it can switch a stage on (`DEFAULTS` in `build.py`).
- Presets older than `MIN_VERSION` number some modulation targets differently and are not edited.
- Our presets go to `Presets/User/AI` only. Factory and other user presets are never written.

Not supported in a description: sample, granular, spectral and multisample oscillators, arpeggiator and clips,
drawn LFO shapes, LFO sync other than `LFO_SYNC`.

A wavetable can also be stored inside the preset: `embeddedWTData` in place of the path and its file data.
`wavetable_from` (`serum/tables.py`) makes one from a recorded note. Played by Serum with an envelope on `table_pos`,
its partials followed those of the recording to within 1 to 3 dB over the whole note. 64 frames make a preset of 540 KB.

## Plugin state

`serum/render.py` turns a preset into what a JUCE host hands to the VST3: the tree without what belongs to the file
(`FILE_ONLY`), `component: processor`, the same envelope, JUCE's own base64, a small XML. The preset keeps its
version, as Serum migrates old ones by it.

`Serum2.vst3` holds two plugins, "Serum 2" and "Serum 2 FX"; a host has to name one.

## Rendering without FL

- Serum runs in a child process, so a crash is an error message. Loading takes most of the roughly 8 seconds; one at a
  time (`_serum_lock`). `serum_render` starts one per sound, `serum_fit` keeps one for its whole search: a sound played
  again after another one came out bit for bit the same.
- The result is exactly repeatable: a difference between variants comes from the edit.
- A release that arrives on the sample of the next note of the same pitch, or after it, ends that one. `play()` releases
  two samples earlier, as pedalboard cuts times off to whole samples.
- Not heard: the project's tempo (so not the speed of synced LFOs), channel, mixer and effects. Whether it matches FL
  in every detail has not been checked.

## Sound facts

- Only oscillator A feeds the filters. Every other source bypasses them until it gets a `route`.
- Play a sound where it is meant to be played: with oscillators at octave -2, C5 (60, FL's default note) sounds at
  65 Hz and two octaves lower the fundamental is inaudible.
- Filter cutoff is 0..1; measured frequencies are in `UNITS` in `server.py`.
- An effect's kind is written `effect`, because the reverb and the filter have a `type` of their own.
- A wide, detuned bass loses its low end in mono: look at `correlation` of `sub` and `bass`, and use the `utils` effect
  (`lf_mono`, `lf_xover`) or keep the sub out of the filter and unison.
- `attack_ms` runs to the loudest moment, which for beating oscillators comes long after the real attack.

Measured while recreating a track (`recreating-a-track.md`):

- `detune` is the distance of the outer voices, whatever their number: 0.1 = ±11 cents, 0.2 = ±27, 0.37 = ±58.
  `detune_wid` is the level of the outer voices against the inner ones, not a width.
- Unison voices sit hard left and right by default. `unison_stereo` 0 puts them in the middle, below 0 mirrors them.
- Noise is mono: the default is the sample `Organics/AC hum1.wav`, and the generated kinds (`noise_type`), which silence
  a sample, are mono too. `hyperd` left the first 60 ms of a snare nearly so. Wide from the start: a stereo `sample`.
  `Organics/CymMicBleed.wav` has equal mid and side and a fairly even 0.7-5.6 kHz, but is quiet. Samples are WAV, FLAC
  or AIFF, and some factory presets use one from outside the noise folder (`../`).
- The sub oscillator restarts its phase on every note. In fast repeated notes its tone then locks to multiples of the
  note rate, 20 to 50 cents flat at 107 BPM eighths. `contiguous_phase: true` on `sub` cures it.
- Velocity does not change the level until a mod routes it to the oscillators' `volume`.
- `volume` is linear, but a mod that raises it from 0 acts squared: amount 60 is 9 dB below 100, not 4. So does its
  source: a velocity or macro at 0.8 is 3.8 dB down, at 0.7 6.2, at 0.5 12, at 0.35 18, at 0.2 28.
- Gain: `utils` `level_out` 0.5 = 0 dB, 0.6 = +3.2, 0.8 = +8.2, 1.0 = +12, and several `utils` add up; `master_volume`
  1.0 = +11.9. Such a stage goes to the end, as mods address effects by position (`fx2.gain1`): `build.amplify()`.
- What is routed `direct` passes the effects by, so no `utils` changes it: a source, a filter, or an effect bus whose
  `fx_bus1_dest` is 1. `direct_vol` in `global` does: 0.5 = 0 dB, 1.0 = +5.8, 2.0 = +11.8 at most.
- `S2 Tables/Default Shapes.wav` at `table_pos` 1.6 and 15 is a saw, 30 and 45 a sine, 60 and 80 a triangle, 100 and 140
  a square.

Measured on a second track, the 120 BPM excerpt of `recreating-a-track.md`:

- Any WAV under `Samples/Factory Non-Tonal/Noises/`, a folder in `User/` included, is a `sample` for the noise
  oscillator. With `one_shot` 1, `pitch_track` 0, `initial_phase` 0 and `random_phase` 0 it plays from its start at
  its own speed on every key: a kick cut from a recording came back with a correlation of 0.9998, 4 samples late and
  9.0 dB down at `volume` 1, which `volume_db` 9 on the channel made up to 0.1 dB. The preset holds only the path.
- A gain that does not act squared: `level_out` of a `utils` at the end with a macro on it. Amount -15 is 2.8 dB down
  at 0.5 and 6.2 at 1: a duck of its own for a sound that the project's chain would duck too deeply (`fl-studio.md`).
- `eq` with `freq2` and `gain2` alone is a high shelf: +6 at 2000 Hz gave +2.2 dB in 1.3-2.6 kHz, +5.5 in 2.6-5.1 and
  +6 above. `type2` 2 turns that band into a low-pass.
- A chorus leaves the attack narrow and widens after its delay; unison voices are wide from the first sample. Between
  250 and 1000 Hz a recorded bass had its side 13-20 dB under the mid in the first 12 ms and 3-8 dB after. `chorus`
  with `delay` 4.5, `delay2` 4, `depth` 10, `rate` 0.2, `feedback` 26 and `wet` 50 followed that to 6 dB or better;
  two voices at `unison_stereo` 50 stood 4-8 dB under the mid from the start.
- On a sine sub, a soft clipper (`drive` 15) and two detuned voices together hid the velocities: notes at 1.0, 0.71
  and 0.6 all came out at -12 dB. Without both they followed the velocities to 2 dB.

## Matching motion in a recording

`wavetable_from` averages power over the channels and repeats, then builds one waveform per frame. It captures
the changing strength of the partials. If the patch still sounds different, check what changes between the
left and right channels and from one repetition to the next.

For a pulsing bass, first align the kicks and check the low partials between hits. In one 120 BPM passage the
fundamental, octave and twelfth moved independently. We used three oscillators with continuous phase and one
volume macro per oscillator. This kept the sub editable alongside a separate patch for the bright attack.

For finer control we built one table per partial. For harmonic `h` use frames of
`sin(2π × h × sample / 2048 + phase)`. We used 193 frames with phase from −2π to +2π and mapped a macro to
`table_pos` on each oscillator. The centre frame adds no phase shift. Measure the phase difference against
the render near each partial, unwrap it across neighbouring windows and smooth the automation. Ignore weak or
masked partials. Check that repeated renders give stable phase first. Even a small timing offset looks like
a phase change, and a fast sweep through the table changes pitch.

### Tables of short, low notes

A bass at 49 Hz in sixteenths of 125 ms, measured on the mix after the kick was
[taken out of it](recreating-a-track.md#taking-repeating-sounds-out-of-the-mix), needed three things that
`wavetable_from` does not do. The frames were built by a script and given as `embeddedWTData`, frames × 2048 values.

- Shorter windows upwards. Those of `wavetable_from`, 2 and 3 periods, are 41 and 61 ms here. Above the 16th partial
  one period up to the 40th, 0.4 up to the 90th and 0.2 beyond, kept inside the note and divided by the noise
  bandwidth of the window where it spans several partials, followed a partial that falls 50 dB in 50 ms.
- A correction against Serum's own playing of the table, per time window and band: the mean error where the note
  is heard went from 1.3 to 0.46 dB in three passes.
- Other phases. A saw's phases put all partials in step, one spike a period: the stem peaked at +13 dBFS where the
  recording's bass peaks at +1.6, with band levels equal to 1.3 dB, and its picture had stripes at the pitch period
  that the recording lacks. Fixed random phases above the second partial, the same in every frame, left a crest of
  12.7 dB. A table is scaled to its peak, so that change alone made the patch 7.8 dB louder.

### Stereo multisamples

For keys whose stereo image evolves differently, try resynthesizing several pitches. Pick exposed notes.
Isolate a narrow band around each harmonic in mid and side, retaining the complex envelope so the beating
survives. Set each partial's level and decay, sum the partials, convert back to left and right and fade the
ends. Check each note alone for neighbouring instruments leaking through. Play the phrases from MIDI.

The following is a low-level preset edit tested with Serum 2.0.23. The sound description accepted by
`serum_create_preset` has no multisample field.

1. Put the stereo WAVs and an SFZ together under `Multisamples/User/<bank>/` in Serum's library. Use MIDI
   numbers for the original pitches and split zones halfway between keys. For roots 60 and 64 we used
   `lokey=0 hikey=62 pitch_keycenter=60` and `lokey=63 hikey=127 pitch_keycenter=64`.
2. Start with oscillator A enabled. In `Oscillator0`, set `plainParams.kParamType` to `kOsc_MultiSample` and
   reset `WTOsc0` to `{"plainParams": "default"}`. In `MultiSampleOsc0`, set `sfzPathRelative` relative to
   `Multisamples/`, `embedded_sfz` to the SFZ text and `files` to a map from each sample filename to
   `catalog.noise_meta(path)`. Keep the oscillator's attack and release consistent with the SFZ and ENV 1.
3. If Serum handles accents through velocity modulation of `osc_a.volume`, use `amp_veltrack=0` in the SFZ
   to avoid applying velocity twice. Render two velocities and test both sides of each zone boundary.
4. Keep the WAVs and SFZ with the presets and preserve their paths relative to Serum's library. The embedded
   SFZ describes the mapping. Serum still reads the audio files from disk. Single-sample oscillators use
   `SampleOsc0.samplePathRelative` under `Samples/`. Check oscillators B and C under indices 1 and 2 as well.
