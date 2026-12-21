# Recreating a track

Method for rebuilding a recording in FL with Serum sounds. It comes from one synthwave track (107 BPM, 118 bars,
12 parts): the user called the first version "similar, but not the same sounds" and the second one better. What
differed between the two is the reason for most of this page. The tools came out of that work. A second track, a
146-second excerpt at 120 BPM, added the sections on wrong notes and on synths that still sound different: after two
revisions the user still heard different synths and suspected wrong notes near the end, and heard the third, made
with the techniques in `serum.md`, as closer. A parallel attempt at that excerpt took the drums
[out of the recording itself](#taking-repeating-sounds-out-of-the-mix): the user called its first version "not alike
at all", its second "a bit better", and the other attempt the better one. A third track, a 47-second drop at 98 BPM
with a growl bass, added [timbre that changes every few sixteenths](#when-the-timbre-changes-every-few-sixteenths): a
draft was "far from the original" and the version after it, at a mean band error of 2.0 dB, "not alike at all"; rebuilt
cell by cell, "the bass is more or less similar".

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
4. **Sounds**, one at a time: `serum_fit` for the numbers, `audio_compare_sound` for the checks below.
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

## Taking repeating sounds out of the mix

A drum that is one sample on an exact grid can be lifted out of the mix, and the rest read without it. Tried on the
120 BPM excerpt with scripts of the session; none of it is a tool yet.

- **Test before trusting it.** Cut every beat at the same sample of the grid and correlate the first 110 ms, before
  the next note begins. The kick gave 0.90-0.97 at lag 0 over 16 beats, and two means, of those and of 22 later ones,
  agreed to 0.92-0.99 in every band. Above 6 kHz the hats came back 0.6-0.7 from bar to bar and 0.0 from beat to
  beat: a loop of one bar.
- **The mean of the cuts** keeps what repeats; the rest sinks by 10 log N. The clap is the mean of its beats less the
  kick; its two halves agreed to 0.93-1.00 over the first 125 ms and to 0.07-0.41 after 250 ms.
- **A bass with free phase is not "the rest".** At 55 Hz it turns 27.5 times in a beat, so it is back in phase on
  every second beat and its even partials survive any mean: alternate beats correlated 0.7, neighbours 0.04. Take the
  two halves from bars with different bass notes and keep, bin by bin, only what both hold. Of the kick after the
  first bass note only the tail below 80 Hz was kept.
- **Play it from Serum's noise oscillator** (`serum.md`): the cut came back with a correlation of 0.9998.
- **Read the rest again without it.** Under every kick the bass had a note that the version before lacked: four
  sixteenths, not three. Its duck was 15 dB on the first sixteenth and 4.5 on the second, where 4-5 dB had been read
  through the kick.
- **Project every beat onto each cut** for the map: kick on every beat of 47 bars and the first of the next, clap from
  the fifth bar and gone from three bars near the end but for one hit, hat loop two bars later than the hats were
  heard. Two kick fills of the version before were not there.
- **Level above 6 kHz per sixteenth, bar by bar,** gives more of it at a glance: the tail of every clap, and a "sweep"
  that was a cymbal on the last eighth of a phrase, ringing through the next bar; four of them correlated 0.43-0.52.
- It does not reach a synth with free phase, nor what happens once. The cuts are the recording's own audio: for a
  study, not for publishing.

## Fitting a sound

- Decide by hand what the sound consists of and what moves in it. A search only finds numbers for that structure.
- Few parameters in sensible ranges. `serum_fit` found four hidden settings of a test sound to within 10 %, and for the
  real snare it agreed with an earlier fit made for that sound alone.
- Give it the frequencies where nothing else plays. A kick under the snare led it far astray until `hz` began at 500.
- And the bars. A cymbal on the last eighth of the phrase went into a wavetable of the bass as a bright floor, 5 to
  20 dB over the recording above 4 kHz late in the note. Leaving that bar out cured it.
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
- Solving the levels of the stems stretch by stretch (least squares on bands and frames) does so even more. It asked
  21 dB more of a pad swell whose filter stood too low: raised by 18 and opened, the swell was 9 dB over by its own
  note. It asked 12 dB less of a bell where the band of those bars said 4-6. A table of level per bar and band, or
  per note, was right each time.
- Sounds cut out of the master are mastered already. `audio_balance` put such a kick 2.8 dB down behind a clipper at
  0.3, and the bars of kick and bass alone stayed 4-6 dB short above 1.3 kHz. At their own level, with the clipper at
  0.9, level and bands of those bars were within 1.1 dB.

## Handing over

- Keep the previous project, render and assets together for comparison. If the requested filenames stay the same,
  verify the backup before replacing them. Give new external assets distinct names so earlier projects still play.
- FL stores the Serum state. [Sample-based presets](serum.md#stereo-multisamples) also need their external files.
  Reload the saved presets in a temporary project and sequence a note per key zone, with gaps for releases.
  Check for silence, wrong pitch and missing zones. Then render the actual arrangement with automation and effects.
- Decode the delivery file. Check the first and last beats, frame count, level and peaks. The 146-second excerpt
  had 6,438,600 valid frames at 44.1 kHz. MP3 padding inflated the displayed duration, and encoding pushed some
  peaks above full scale. A little headroom around the affected peaks preserved the level elsewhere. Encode again
  from the WAV and recheck the decoded result.
- Presets that peak near -4 dBFS when played alone. The gain a part needs in the project is far from that.
- Name what still differs, by bar. Claude cannot hear the result, and the user can.
