# Mixing, mastering and sound design

What to do to a sound and why; which FL effect does it and with which knobs is in `docs/fl-effects.md`. Read in
December 2026 in the sources at the end (letters in brackets), not measured here. Every number is a place to start
from: the reference track and the user's ear decide.

## Rules that outrank the numbers

- **Fix a problem where it starts**: sound and note choice, then arrangement, then level, then EQ, then dynamics, the
  master last. A master shows a weak mix, it does not repair it. [H, L]
- **Level before everything.** Many an EQ move only sounded better because it was louder. Compare with and without at
  equal loudness, always. [H, M]
- **Decide in the full mix.** Solo is for finding a click or a resonance. What sounds thin alone can be right. [I]
- **To bring a part out, move others away** from its range before boosting it. [H, L]
- **No processor without a named problem.** Synths and drum samples often are flat or already compressed; compressing
  them again does little. [H]
- **A reference of the same genre** at equal loudness, from the start on. [H, A]

## Order of work

1. **Prepare.** One insert per part, groups for drums, bass, synths, effects. Send effects on inserts of their own.
   Take the master's loudness processing off.
2. **Balance with faders only**, kick first: put its peak at -8 to -6 dBFS and leave it there; if it is too quiet, the
   rest is too loud. [H] The whole mix peaks around -6 dBFS, which leaves room for the master. [P]
3. **Low end**: who owns the lowest octave, mono, ducking.
4. **EQ**: cut what a part does not need, then what masks another part.
5. **Dynamics and saturation**, where a part is uneven, lacks punch or vanishes on small speakers.
6. **Space**: reverb and delay as sends. Then width and panning.
7. **Automation**: levels, filters and sends differ between sections. A static mix sounds dead. [H]
8. **Check**: mono, quiet, without anything below 150 Hz (a phone), against the reference. Then master.

## Frequencies

| Range | Holds | Too much of it |
| --- | --- | --- |
| 20-40 Hz | Felt, hardly heard | Eats headroom for nothing |
| 40-100 Hz | Weight of kick and bass | Boom, limiter pumps |
| 100-250 Hz | Body, warmth, upper bass | Mud: every part wants to be here |
| 250-500 Hz | Fullness of chords | Boxy, veiled |
| 500 Hz-2 kHz | What makes instruments recognisable; bass on small speakers (1 kHz) | Nasal, honky |
| 2-6 kHz | Attack, presence; the ear is most sensitive here | Harsh, tiring |
| 6-10 kHz | Hats, sibilance, edge | Sharp |
| 10-20 kHz | Air | Hiss; brittle |

[E, F, L] Kick: weight 50-80 Hz, knock 100-200, box 200-500, click 1-5 kHz. Snare: body 150-250 Hz, box 300-500, crack
2-3.5 kHz. Hats: harsh at 3-7 kHz. Reverb returns: mud below 500 Hz. [E]

How to cut:

- High-pass what is not bass, with the whole mix playing: sweep up until it gets thin, then go back a little. Not by
  habit and not at one frequency for all: some parts carry low content on purpose. [B, L]
- Narrow for a resonance (Q around 8), wide and small for tone. In the low end narrow, in the top wide. [B, H]
- A low shelf also lifts 200-400 Hz; a small dip there makes up for it. [B]
- Nothing to boost, nothing happens: a sine has no 1 kHz. Add harmonics instead. [L]
- A steep filter turns the phase around its corner. On layers that share low notes (kick and sub) that can cancel:
  check the sum, or use linear phase, which delays the sound and can smear its attack.

## Low end

The kick and the bass make most of the master's level, so their conflict limits the loudness of the whole track. [B]

1. **One owner of the sub.** Either a deep bass with a short kick whose weight is at 100 Hz and above, or a deep kick
   with a bass that begins above it. [B]
2. **Apart in time** where the style allows: bass off the beat, shorter notes, a shorter kick tail. [B, M]
3. **Tune them.** Shift the kick's pitch so that its tone falls between the bass notes; in unison they cancel or double
   at random. [B]
4. **Duck** what is left: bass, and often chords and reverb, down with the kick. Attack near 0, back just before the
   next kick or note. 2-4 dB for space, 6-12 dB and more if the pumping is the effect.
5. **One layer carries everything below 100 Hz**, one oscillator, no detune, mono. High-pass the others. [B]
6. **Mono below 100-150 Hz.** Club systems often sum the lows. [B, T]
7. **Harmonics** (saturation on a parallel path, with its lows cut) make a sub audible on small speakers. [S, B]

## Compression

Ratio and threshold say how much, attack and release say what it sounds like.

| Goal | Attack | Release | Ratio | Gain reduction |
| --- | --- | --- | --- | --- |
| Even out hits or notes | 1-5 ms | 100 ms or more | 3:1-4:1 | 3-6 dB |
| More punch on drums | 10-30 ms | 30-100 ms | 4:1 | 3-6 dB |
| Steady bass | 1-30 ms | To the note length | 4:1 and up | 3-6 dB |
| Glue on a group or the mix | 10-30 ms | 100 ms or automatic | 1.5:1-2:1 | 1-3 dB |
| Parallel: density without losing hits | 0-1 ms | To the rhythm | 8:1 and up | 15-30 dB, mixed in 15 dB below the dry |
| Ducking by the kick | 0-1 ms | Until the next kick | 4:1 and up | See above |

[D, F, A, B, L]

- Too fast an attack rounds off the hit and distorts low notes, whose cycle takes 10 to 25 ms. [B]
- The gain should be back by 90 to 100 % before the next hit, else the compressor is just a volume knob. [F]
- A beat is 60000 / BPM ms: at 120 BPM 500 ms, an eighth 250, a sixteenth 125.
- Two gentle stages sound better than one hard one. [L]
- The low end drives a compressor on the mix: cut the lows from its detector or it pumps with the kick. [L, T]

## Saturation and clipping

Both add harmonics and shave peaks, so a sound gets denser and louder at the same peak level. [L, S]

- Single sounds and groups take it well, a full mix only traces: every partial makes harmonics with all others. [S]
- Noisy, short sounds (snare, clap, hat) hide hard clipping; chords and leads do not. [L]
- Clipping drums by 1 to 3 dB lowers their peaks unheard and gives the limiter less to do. [I, C]
- Oversampling on where the effect has it: digital clipping folds harmonics back as tones that belong to no note. [L]
- Set the output so that the loudness is the same, then judge.

## Space

- **Near**: dry, bright, loud, early reflections, long pre-delay. **Far**: wet, dark, quiet, no pre-delay. [I, V]
- Reverb and delay on inserts of their own, fully wet, fed by sends: one room for many parts, EQ and ducking on it.
- Cut the return: high-pass 100-250 Hz, more for long reverbs, low-pass 5-10 kHz. [V, E]
- Pre-delay 10-50 ms keeps the attack clear of the reverb; long ones fit the tempo. [I, A]
- Decay shorter than the gap it falls into: the snare's is gone by the next snare.
- Three sends of one room give depth: near (no pre-delay, 75 % early reflections, high cut 10 kHz), middle (25 ms, 50 %,
  5 kHz), far (50 ms, 25 %, 3 kHz), each narrower than the last. [V]
- In a dense section a quiet delay (1/8, dotted 1/8, 1/4) gives space with less mud than a reverb. [FL]
- Ducking the return by its own dry sound keeps long tails out of the way.
- Kick and sub stay dry.

## Width

- Contrast makes width: kick, bass, snare and lead in the middle, others outside. All wide is as narrow as all mono. [W]
- Two different takes or patches left and right beat any widener. Chorus, reverb and mid/side come next. [W]
- The Haas delay (5-35 ms on one side) sounds wide and cancels in mono: only on parts the mix can lose. [W]
- Raising the side signal survives mono, but quiets the middle by comparison. [W]
- Watch `correlation` per band: near 1 below 150 Hz, above 0 elsewhere. Below 0 a part disappears in mono.

## Master

A finished mix first, peaks around -6 dBFS, no limiter on it. Every step does little; if one has to do much, the fault
is in the mix.

1. **EQ**: high-pass at 20-30 Hz, broad corrections of 1-2 dB.
2. **Compressor**: 1-2 dB at 1.5:1-2:1, slow attack; or 1.1:1-1.2:1 with a low threshold for 4-5 dB. Leave it out if the
   mix already holds together. [L, C]
3. **Multiband** only for a band that misbehaves, mostly the low one.
4. **Saturation** in traces, then **width**: lows mono, highs a little wider.
5. **Clipper**: 1-2 dB off the sharpest peaks, so that the limiter does not duck the whole mix for them. [C]
6. **Limiter last**: 2-4 dB on the loudest section. More flattens the kick. [L, C]

### How loud

| | Integrated | Loudest section | True peak |
| --- | --- | --- | --- |
| Released dance records, median of 63 [H2] | -8.6 LUFS | -6.6 LUFS (39 of 63 between -8 and -6) | |
| Melodic, deep, synthwave | -11 to -9 | -10 to -8 | |
| Spotify's advice [Sp] | -14 | | -1 dBTP, -2 if louder than -14 |
| AES for distributors, single tracks [AES] | -16 | | -1 dBTP |

The sources disagree on purpose. Services turn loud masters down to -14 (Spotify) or about -16 (Apple) and do not
distort them further, so loudness gains nothing there. But the density belongs to the sound of dance music, and DJs and
downloads get no such correction. So: match a reference of the genre in its loudest section, stop earlier when the kick
gets soft, and ask the user where the track will be played. -14 is a playback level, not a goal. Ceiling -1 dBTP, for a
club file -0.2 to -0.3.

If it does not get loud, look at what the limiter reacts to: sub, a single snare, a lead. Repair that in the mix. [H2]

## Sound design

A sound is a spectrum that changes over time. Decide first what it is for: register, length, place in the mix.

| Sound | Built from |
| --- | --- |
| Kick | Sine whose pitch falls with its level, plus a click from noise or an instant attack [R]. For dance music 2 to 4 octaves within 30-80 ms, then steady on the note; length 150-500 ms. The speed of the fall is the punch. |
| Snare | Two tones near 180 and 330 Hz, each with its own short decay, plus high-passed noise with an envelope of its own [R] |
| Clap | Band-passed noise around 1 kHz, 3 to 4 bursts 10 ms apart, then a tail |
| Hat | High-passed noise or many unrelated squares above 7 kHz; open and closed differ in decay |
| Sub | Sine or triangle, one oscillator, mono, attack and release of a few ms against clicks [B] |
| Reese | Two or more detuned saws, low-pass that moves slowly, some noise; high-pass it and put a clean sub below [MR] |
| Pluck | Filter envelope: attack 0, decay 100-400 ms, sustain low; noise or pitch blip of a few ms for the attack [EP] |
| Supersaw | 7 saws, detuned, centre voice kept; high-pass 100-200 Hz; layers an octave apart; width from the voices, not from a widener [MR] |
| Lead | Fewer voices than chords, mono or nearly; glide, vibrato that comes in late, delay |
| Pad | Slow attack and release, detune or chorus, low-pass with slow movement, two layers of different character [MR] |
| Bell | FM with a ratio that is not whole, modulation that decays faster than the amplitude |
| Riser | Noise or tone, filter opens, pitch, width and reverb grow, ducked by the kick; cut dead just before the drop [MR] |

- **Layers divide the work**: attack, body, width, sub. Each gets its own range; two layers in one range need a reason.
  Align their starts, check their sum for cancellation. [M, B]
- **Movement**: something changes in every sound held longer than a beat, slowly and by little.
- **Envelopes before EQ.** Too long, too soft, too clicky are envelope faults.
- **Effects are part of the sound**, but a patch for the mix has its big reverb on a send, not inside.

## From a measurement to a move

Claude cannot hear. These readings of `audio_analyze` and `audio_compare` stand for something audible; confirm by the
reference, then by the user.

| Reading | Likely heard as | Look at |
| --- | --- | --- |
| `correlation` of `sub` or `bass` under 0.9 | Bass vanishes in mono | Unison, stereo effects on the bass; make it mono |
| `low_mid` 3 dB and more above the reference | Mud | High-pass of pads, chords, reverb returns |
| `presence` 3 dB and more above it | Harsh | Saws, hats; dip 2-5 kHz, less distortion |
| `sub` high, crest low, limiter busy | Pumping, no punch | Level and length of sub and kick |
| Crest above 12 dB on the loudest section | Thin, quiet | Peaks of drums: clip, saturate, compress the group |
| Crest below 6 dB there | Flat, tiring | Less limiter |
| `side_vs_mid_db` above -3 | Hole in the middle | Wideners, level of wide pads |
| `side_vs_mid_db` below -15 | Narrow | Pan and width of hats, pads, reverb |
| Same `over_time` level from start to end | No build-up | Arrangement, automation |

Crest limits: 8 to 12 dB suit most finished masters [I]; loud dance masters and the synthwave track of
`docs/recreating-a-track.md` had 6 to 7.5 in the full sections. The other limits in this table are rules of thumb of
mine, to be replaced when a case proves them wrong.

## Sources

- [A] Attack Magazine: mixing, reverb, drum and Synth Secrets tutorials
- [AES] TD1008 (2021), by way of two summaries. [Sp] support.spotify.com, Loudness normalization
- [B] Sound On Sound, "Mixing Bass". [D] "Compression: Fashion The Drum Sound You Want". [L] "Crafting Loud Mixes That
  Sound Great". [P] productionadvice.co.uk, Home Mastering Headstart. [R] SOS "Synth Secrets", bass and snare drum
- [S] SOS "New Harmonics". [V] SOS "How To Create 'Depth Of Field' In Your Mixes". [W] SOS and Attack on stereo width
- [C] borncreativeaudio.com and soundslikeyoumusic.com on mastering chains. [T] masteringthemix.com
- [E] iZotope "EQ Cheat Sheet". [I] iZotope on depth, pre-delay, clipping and crest factor. [F] FabFilter Learn
- [FL] FL Studio manual, "Levels, Mixing & Clipping"
- [H] hyperbits.com, mixing and mastering electronic music. [H2] the same, "How loud should my master be" (63 tracks)
- [M] majormixing.com, undergroundtalent.co.uk. [MR] MusicRadar. [EP] edmprod.com
- Without a letter: general practice from Claude's own knowledge, not looked up
