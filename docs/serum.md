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
- `volume` is linear, but a mod that raises it from 0 acts squared: amount 60 is 9 dB below 100, not 4.
- Gain: `utils` `level_out` 0.5 = 0 dB, 0.6 = +3.2, 0.8 = +8.2, 1.0 = +12, and several `utils` add up; `master_volume`
  1.0 = +11.9. Such a stage goes to the end, as mods address effects by position (`fx2.gain1`): `build.amplify()`.
- What is routed `direct` passes the effects by, so no `utils` changes it: a source, a filter, or an effect bus whose
  `fx_bus1_dest` is 1. `direct_vol` in `global` does: 0.5 = 0 dB, 1.0 = +5.8, 2.0 = +11.8 at most.
- `S2 Tables/Default Shapes.wav` at `table_pos` 1.6 and 15 is a saw, 30 and 45 a sine, 60 and 80 a triangle, 100 and 140
  a square.
