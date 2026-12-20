# Recreating a track

Method for rebuilding a recording in FL with Serum sounds. It comes from one synthwave track (107 BPM, 118 bars,
12 parts): the user called the first version "similar, but not the same sounds" and the second one better. What
differed between the two is the reason for most of this page. The tools came out of that work.

## The lesson: averages do not hear what the user hears

| | First version | Second | Original |
| --- | --- | --- | --- |
| Loudness, LUFS | -11.5 | -11.1 | -11.4 |
| Mean error over 15 bands, mid and side | 2.2 dB | 1.7 dB | |
| Crest factor of the full sections | 11-12 dB | 6-7.5 dB | 6.3-7.1 dB |
| Side minus mid of the snare noise (4-5.6 kHz, 20-60 ms in) | -27 dB | +1 dB | -2 dB |

By loudness and bands the first version was nearly done. Measured sound by sound, it had a chord detuned by ±58 cents,
a lead and a sub out of tune, mono drum noise, a kick without its click, a lead and a pulse that never changed, and an
uncompressed master. A band comparison says whether the mix is balanced. Whether a sound is the same has to be measured
on that sound.

## Order of work

1. **Grid.** Exact tempo (`audio_tempo_and_key`) and the second of the first beat, to the millisecond. No tool finds the
   latter. Everything after this is cut by bar numbers.
2. **Map.** Which part plays in which bars, and where each one is alone or nearly so.
3. **Notes** of every part, checked against the map.
4. **Sounds**, one at a time: `serum_fit` for the numbers, `audio_compare_sound` for the checks below.
5. **Project** with `fl_write_project`, without a master.
6. **Master and balance** together: `fl_render_stems`, `audio_balance`, then write the project with both.
7. `fl_render_project`, then `audio_compare` with a picture of every section.
8. Show the user early, ask which sound is furthest off and in which bar.

## Checks for one sound

Each of these found an error that the band comparison had missed. `audio_compare_sound` and `audio_compare` measure all
but the second, of which `spread_cents` is only the width: for left and right apart, write a few lines with
`compare.tone()` on one channel at a time.

| Measure, original against ours | Finds |
| --- | --- |
| Level of partials 1-8 for every note of the part, mid and side apart | A layer that enters later, a filter that opens over the section, a wrong waveform |
| Energy against distance in cents around a partial, left and right | Wrong detune, voice count and spread |
| Strongest frequency near the fundamental, several windows per bar | Out of tune; see the sub oscillator in `serum.md` |
| Bands at -3..20, 20-60, 60-120, 120-300 ms after the onset | A missing click, a tail too short or too long |
| Side against mid in those same windows | Mono noise, width that comes too late |
| Crest factor (99.9th percentile against RMS) per section | A limiter or clipper on the original |
| Level per semitone over two bars | Wrong balance inside a chord, a drum whose tone sings along |
| Spectrogram pair, 2 to 8 bars | Whatever nobody thought of measuring. Look at it before every delivery |

Compare the same part in several places: sounds change over a track. Here the pulse was dark in the intro and bright at
the end, the arpeggio opened over eight bars, and the lead's octave grew louder. Each became a named macro with an
automation clip.

## What to measure against

- The mix itself, in bars where the part is nearly alone, is the best reference. Separated stems (Demucs, in an
  environment of its own, not in the project's) come second: the drum stem was good enough to fit noise and clicks above
  700 Hz and to read the snare's tone; parts leak between the bass and "other" stems.
- A bass partial passes for a chord note: the 10th partial of F is an A. A real note stays when the bass moves on.
- Measure how much the original differs from itself from bar to bar. For the pulse that was 2.4 dB on a scale where our
  best fit had 3.2: closer than that there is nothing left to fit.

## Fitting a sound

- Decide by hand what the sound consists of and what moves in it. A search only finds numbers for that structure.
- Few parameters in sensible ranges. `serum_fit` found four hidden settings of a test sound to within 10 %, and for the
  real snare it agreed with an earlier fit made for that sound alone.
- Give it the frequencies where nothing else plays. A kick under the snare led it far astray until `hz` began at 500.
- If a parameter ends at the edge of its range, or the error stops far above the original's own variation, the source is
  wrong. No filter setting made mono noise wide; another noise sample did at once.
- Play the part's real notes with their real lengths. Faults of repeated notes do not show on one held note.

## Master and balance

- Compare crest factors first. 12 dB against 6.5 means that the original runs into a clipper, and its dirt between the
  partials comes from there, not from a synth.
- Balance through the clipper, not before it: levels that fit without one are wrong with it. `audio_balance` does that
  on stems, without FL.
- On a mix that was already balanced, it came out level: the same band error within 0.1 dB, slightly closer dynamics.
- The recording says little about parts that are masked in it, here the low drone, tom, hat, crash and riser.
- A balance search hides a wrong sound by turning it up or down. The snare got 11 dB more, which left its tone 12 dB too
  loud. If one gain stands out, go back to that sound.

## Handing over

- A new `.flp`, WAV and presets next to the earlier ones, never over them: the user compares versions.
- Presets come from `serum_create_preset`, one for each channel: a project holds its sounds itself, not the files.
- Presets that peak near -4 dBFS when played alone. The gain a part needs in the project is far from that.
- Name what still differs, by bar. Claude cannot hear the result, and the user can.
