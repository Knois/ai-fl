# Recreating a track

## Synthesize every part

Use the recording strictly as a reference for analysis and comparison. An exact match still requires
synthesizing the instruments. This includes kicks, snares, cymbals, transitions, ambience and tails.

Never cut samples from the original or play back audio derived from it. This applies to separate stems,
filtered bands, averaged hits, loops, residuals, noise oscillator samples, SFZ banks, impulse responses
and audio embedded in presets. Do not use `wavetable_from` on the reference. A MIDI note that triggers a
recorded slice still plays a sample. High waveform correlation cannot establish that a sound was synthesized.

Use pitch and rhythm measurements to write MIDI. Fit oscillators, generated noise, envelopes, filters,
effects and automation to the measured timbre and dynamics. Generate any custom tables from oscillator
formulas and document their origin. Render the saved project without mixing in the reference.

Method for rebuilding a recording in FL with Serum sounds. It comes from one synthwave track (107 BPM, 118 bars,
12 parts): the user called the first version "similar, but not the same sounds" and the second one better. What
differed between the two is the reason for most of this page. The tools came out of that work. A second track, a
146-second excerpt at 120 BPM, added the sections on wrong notes and on synths that still sound different: after two
revisions the user still heard different synths and suspected wrong notes near the end, and heard the third, made
with the techniques in `serum.md`, as closer. A third track, a 47-second drop at 98 BPM
with a growl bass, added [timbre that changes every few sixteenths](#when-the-timbre-changes-every-few-sixteenths): a
draft was "far from the original" and the version after it, at a mean band error of 2.0 dB, "not alike at all"; rebuilt
cell by cell, "the bass is more or less similar". The user judged a later version very close after work on
the [pickup and fills](#when-a-short-fill-still-sounds-wrong).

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

A finer scale did not change that. On third-octave bands in frames of 23 ms the drop of the 120 BPM excerpt came to
3.2-3.9 dB, where the recording against itself, two bars against the next two, stands at 3.1-3.8, at -6.8 LUFS and a
crest of 8.4 dB against -6.6 and 8.4. The user heard "a bit better". The attempt judged closer had worked on what such
a measure does not see: which tones are notes at all, how each partial moves between the kicks, how each key spreads
into stereo (the two sections on wrong notes and different synths below).

## Order of work

1. **Grid.** Exact tempo (`audio_tempo_and_key`) and the second of the first beat, to the millisecond. No tool finds the
   latter. Everything after this is cut by bar numbers.
2. **Map.** Which part plays in which bars, and where each one is alone or nearly so.
3. **Notes** of every part, including pickups, fills and the last repeat. Check the written lengths at pattern edges.
4. **Synthesis.** Design each voice from scratch. Use `serum_fit` to tune parameters and `audio_compare_sound` to check it.
5. **Project** with `fl_write_project`, without a master.
6. **Master and balance** together: `fl_render_stems`, `audio_balance`, then write the project with both.
7. `fl_render_project`, then `audio_compare` with a picture of every section. Recheck each changed part in the mix.
   Per bar, also the level per band in every 1/32 and the onsets against the original: a balanced mix can still have
   its sounds in the wrong cells.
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

## When the notes sound wrong

Keep the time in the source, the time in the excerpt and the beat grid separate. In the 120 BPM example the
cut began at 1:23, a second before the first full kick. A change at 3:46 in the source fell at 2:23 in the
excerpt. Set `first_beat` and `ours_first_beat` to the same musical downbeat in the two decoded files. Check
a second attack near the end before changing any MIDI. A constant offset suggests alignment, a growing one
suggests a tempo or sample-rate error.

| Check in order | What happened in the excerpt | What to try |
| --- | --- | --- |
| Chord over the bass | The last 17 seconds were first written as chord blocks. They were partials of the bass, one an octave up and 12 cents flat, over an F–G–A–G line. | Before writing a chord, check whether its tones move with the bass ([a bass partial passes for a chord note](#what-to-measure-against)). |
| Pitch under a fill | The toms masked a C to B bass move at 3:46–3:48. | Follow the fundamental and its harmonics across the hits. Check an earlier fill for the same move. |
| Note length | The high arpeggio lost sustain at the end of each short pattern. | Read back the [saved note lengths](fl-studio.md#notes-across-pattern-boundaries) before changing the release. |
| Accent | A quiet B let the preceding E dominate. | Compare successive attacks of the same pitch. Adjust velocity on individual repeats and check that the patch responds to it. |
| Decay | The G and B overtones still rang after the last fill. | Inspect the gap after the attack. Check the dry note, the effect return and any automation that closes the channel. |

For a long note, compare successive short windows through the sustain and past note-off. `audio_compare_sound`
reports a median across notes in `partials_change` and its last onset window ends at 300 ms. Read the individual
`notes` too. Use a spectrogram for the rest of the decay. A loud neighbour can occupy the same band, so treat
a measurement from the full mix as an estimate.

## When the pitches match but the synth still sounds different

- Compare the fundamental and upper partials separately in mid and side. The lead needed more side while the
  low chord tones needed less. Widening the whole mix would have moved them both the same way.
- Check how each partial changes within a note and across repeats. In the bass, the first three partials pulsed
  by different amounts between kicks. In the high arpeggio, different keys spread into stereo at different rates.
  See [the Serum techniques](serum.md#matching-motion-in-a-recording) for both cases.
- Keep a fixed set of exposed notes, dense bars and transitions for each revision. Compare against the previous
  render on each of them. Adding unison helped one bass passage and hurt the return, which needed its own patch.
  Report where differences remain. A lower spectral error alone cannot establish an identical sound.

## When the timbre changes every few sixteenths

In the 98 BPM drop the growl was one patch fitted to one window, the dark middle of an even bar, and played everywhere.
Its strongest line in the recording, A4 at 429-447 Hz over F#4 and the D1 sub, was not in it at all: the patch had F#4
alone. Two things found that, each one short script: the peaks of the growl's own cells, and a table of nine octave
bands per 1/32 cell, bar by bar, against the original.

- **Cells.** The cells of the drop, shape over 120 Hz-16 kHz plus level, fell into eight timbres in a two-bar scheme
  that repeats with variations (k-means: 4.1 dB rms at 4 groups, 3.4 at 8, 3.2 at 10). Bright with alternating pulses
  at the start of odd bars, darker and peakier mid-bar, mid and highs silent for a sixteenth after the first kick of
  even bars, the growl off after the snare on 12.
- **One patch per timbre**, fitted on all its cells, with the carriers placed at the measured peaks rather than
  searched: 0.7-1.8 dB on the bands. Notes follow the cell map; a kick or snare cell takes the timbre of the next.
- **Level per note** from the cell's level in the original, a new note where it moves over 2.5 dB. Serum's velocity,
  routed at 100 to the `level_out` of a last `utils` set to 0, gave 40 log10 of itself: -12 dB per halving.
- **What counted.** The cell map alone left the mean cell error where it was, 5.30 dB against 5.26 for the old version.
  Level per note and a snare without its tail brought 4.99, own timbres for a zap, the hits after the snare and the
  gated fill 4.13. In the first of these the user heard the first half of the drop as closer, the second as "more or
  less similar".
- **Traps.** The fit ignores level, so the patches needed -6 to +68 dB to reach one level, and `audio_balance` called
  the quiet ones "hardly heard" instead of raising them: level each with `build.amplify()` first. Floor both sides of the cell table at
  45 dB under the band's top; unfloored, the silences of the new version scored it 8.1 dB against 6.6 for the old.
  Clusters go by shape, not pitch: a part-B timbre, an octave up, landed in a part-A zap, and the user heard that half
  as further off. A group read as the snare's tail was a hit in another bar. The snare's reverb and 0.77 s noise decay
  filled 250-500 Hz after every hit, where the recording is silent below 4 kHz after about 115 ms.

## When a short fill still sounds wrong

Start a little before the time the listener gives. In the 98 BPM excerpt, the fill at 0:16 had three
lead-in accents from 15.57 s, panned right, left, left. The phrase at 0:19 began at 18.48 s.
Keep the parts that already work fixed.
We checked the bass presets, MIDI and sub automation against the previous project and compared the
rendered ending again after changing the fills.

1. **Find the same gesture elsewhere.** The first downbeat was 210 ticks into the excerpt at 96 PPQ
   (1.339 s). The pickup matched the end of a phrase eight bars later. Align the two by their attacks
   and compare pitch, note lengths and left/right levels. Here the pan directions reversed. The excerpt
   starts partway through the first note, so start its bend and level at the corresponding point.
2. **Measure the gaps.** A wide wash and a quiet tone near 300 Hz continued between the opening notes.
   The later phrase had deep gaps. Give the wash its own synth and envelope. Lengthening the notes to
   fill those gaps would also blur the attacks. Give the moving upper resonances their own bends and
   gates where they separate from the main pitch.
3. **Zoom in on repeated attacks.** At 16.03 s, seven apparent tom hits resolved into two alternating
   sounds. One struck about 62, 241, 422 and 606 ms after the downbeat. The other struck at 123,
   306 and 488 ms. Compare the high bands in 4–8 ms windows per channel. A faint click can precede
   the main hit on the opposite side. Use longer windows for the ringing pitch. One tick here is
   6.38 ms, so use the synth envelopes for finer changes and check the actual render.
4. **Check position and width separately.** Swapping left and right leaves mid and side power unchanged.
   Check left minus right in dB on each attack, then compare mid and side in the register of the voice.
   See [controlling stereo position and width in Serum](serum.md#stereo-position-and-width).

For this excerpt we compared each decoded MP3 with the recording in the same short passages.
The last row checks a part we wanted to preserve.

| Time in excerpt | Passage | v3 mean error | v4 mean error |
| --- | --- | ---: | ---: |
| 0.00–1.34 s | Opening pickup | 4.81 dB | 3.54 dB |
| 15.57–15.96 s | Three accents | 6.65 dB | 4.40 dB |
| 16.03–16.65 s | Alternating hits | 5.50 dB | 4.73 dB |
| 18.48–20.93 s | Return of the phrase | 5.63 dB | 4.39 dB |
| 40.52–46.95 s | Final chord | 2.96 dB | 2.96 dB |

These figures use separate left and right channels, 27 logarithmic bands from 120 Hz to 16.5 kHz,
and consecutive Hann windows of 1/64 note (38.3 ms). Clip both levels to −55…0 dBFS and average
the absolute differences with weight `clip((reference_dBFS + 55) / 25, 0, 1)`. This gives little weight
to quiet tails and none to silent reference bands. Check gaps and cutoffs separately. Only compare
scores computed with the same windows, bands and weighting.

## What to measure against

- The mix itself, in bars where the part is nearly alone, is the best reference. Separated stems (Demucs, in an
  environment of its own, not in the project's) come second: the drum stem was good enough to fit noise and clicks above
  700 Hz and to read the snare's tone; parts leak between the bass and "other" stems.
- A bass partial passes for a chord note: the 10th partial of F is an A. A real note stays when the bass moves on.
  Partials 5 and 7 give a series away, a third 14 cents and a seventh 31 cents under the tempered notes. Bars read as
  A minor from the level per semitone held a C#4 15 cents flat and a G4 20 cents flat: the bass on A, not a chord.
  Both attempts at the 120 BPM excerpt wrote those bars as chords, one of them twice.
- Measure how much the original differs from itself from bar to bar. For the pulse that was 2.4 dB on a scale where our
  best fit had 3.2: closer than that there is nothing left to fit.

## Measuring repeated hits

Compare onsets on the grid to find repeated kicks, claps and fills. Measure frequency peaks, attack
duration, decay and mid/side levels over several hits. Keep the measurements for programming the synth.
Avoid mistaking a periodic bass partial for the drum tail. Compare bars with different bass notes.

- For a kick, track the pitch drop and amplitude separately. Start with a sine oscillator, a pitch envelope
  and a short burst of generated noise. Adjust the click on a second envelope.
- For a snare, fit the body resonance and decay, then add filtered, generated noise. Measure how the stereo
  width changes after the onset. Check that the tail leaves space for the next note.
- For hats, sweeps and fills, measure the high bands by sixteenth. Use velocities, gates and filter automation
  to reproduce changes in the noise spectrum.

## Fitting a sound

- Decide by hand what the sound consists of and what moves in it. A search only finds numbers for that structure.
- Few parameters in sensible ranges. `serum_fit` found four hidden settings of a test sound to within 10 %, and for the
  real snare it agreed with an earlier fit made for that sound alone.
- Give it the frequencies where nothing else plays. A kick under the snare led it far astray until `hz` began at 500.
- Choose exposed bars. A cymbal over a bass note can bias a high-frequency measurement by 5 to 20 dB.
- If a fit reaches its bounds, revisit the synthesis model. For stereo noise, try independent generated
  voices panned apart and check the width during the first 20 ms.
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
- Solving the levels of the stems stretch by stretch (least squares on bands and frames) does so even more. It asked
  21 dB more of a pad swell whose filter stood too low: raised by 18 and opened, the swell was 9 dB over by its own
  note. It asked 12 dB less of a bell where the band of those bars said 4-6. A table of level per bar and band, or
  per note, was right each time.

## Handing over

- Keep the previous project, render and assets together for comparison. If the requested filenames stay the same,
  verify the backup before replacing them. Give new external assets distinct names so earlier projects still play.
- Inspect the Playlist and Channel Rack for audio clips and loaded samplers. Inspect the saved Serum files
  **and** each wrapper's processor state in the FLP. Check all oscillators, the noise source and any IR.
  Reject sample and multisample engines, external sample paths, embedded SFZ and recorded audio. Check
  the generator of each embedded wavetable. Absence of an external path alone proves little.
- For custom banks, keep the oscillator formulas, random seeds and a verification script with the presets.
  Rebuild in an empty directory without audio inputs using the same Serum catalog. Compare the rebuilt
  preset files byte for byte, then compare each oscillator's `embeddedWTData` with the corresponding
  [FLP processor state](fl-studio.md#writing-a-project-file) (event 213, chunk 53). The 98 BPM project passed
  both checks for 83 presets and 176 oscillator tables. Review the formulas as well, since a generator
  could reproduce stored audio just as reliably.
- Reload the saved patches, test representative notes and render the actual MIDI arrangement with automation
  and effects. Start with just the FLP in its render directory. Check absolute paths and plugin library
  references too, since they can still resolve elsewhere on the machine. Make the MP3 from this render.
- Decode the delivery file. Check the first and last beats, frame count, level and peaks. The 146-second excerpt
  had 6,438,600 valid frames at 44.1 kHz. MP3 padding inflated the displayed duration, and encoding pushed some
  peaks above full scale. A little headroom around the affected peaks preserved the level elsewhere. Encode again
  from the WAV and recheck the decoded result.
- Presets that peak near -4 dBFS when played alone. The gain a part needs in the project is far from that.
- Name what still differs, by bar. Claude cannot hear the result, and the user can.
