# FL's effects: which one, which knobs, what they really do

Why to use them is in `docs/mixing.md`. Here is how to get it out of FL Studio 26.1.3 Producer Edition. "Measured" means
rendered by FL from a file written by `flp.py`, against the same sound without the effect; the rest is from FL's manual.

## Two ways in

| | In a new project file | In the open project |
| --- | --- | --- |
| Tool | `fl_write_project` with `inserts` | `fl_add_plugin`, then `fl_set_plugin_parameters` |
| Which effects | The 37 of `fl_effects` | Every one in FL's Add menu, VSTs too |
| Knobs | By name, as position 0..1 or as the text FL shows | The same |
| Presets | By name, those that come with FL | `fl_plugin_presets`, FL's own plugins only |
| Slot on or off, dry/wet | `on`, `mix` | `fl_effect_slot` |
| Sends | `sends`, in dB | `fl_mixer_track` with `sends`, in dB |
| Sidechain | `sidechain`: insert to listen to | A send at -100 dB; the user picks it inside the plugin by right-click |
| Needs | Nothing, FL can be closed | FL in front once per plugin, screen unlocked |

- `fl_effects` lists the knobs with their first setting and range. Look there before writing settings: names differ from
  plugin to plugin ("Limiter ceiling", "Output ceiling", "Master post gain").
- Text is safer than a position: "-12 dB", "4:1", "250 ms", "Steep 4", "50% merged", "Off". What could mean two places
  is refused: "50%" on a knob that goes from "left" to "right".
- A synced time is steps and 48ths: "3:0" is three sixteenths, a dotted eighth; "4:0" a beat. Set "Tempo sync" "On" in
  the same call, otherwise the knob counts milliseconds.
- Effects go into the first free slots, in the order given. On BASS and LEAD of the built-in base (inserts 2-4, 6-10)
  that is before the Fruity Balances that duck them. `fl_write_project` answers with the slots.
- A send is the way to share a reverb: insert → bus insert with the effect fully wet, and `to_master` stays on.
- A loop of sends is refused by FL and by `fl_write_project`.
- Frequency Shifter: "Frequency" counts as listed only while "Type 2" is at "200Hz". In the open project its two knobs
  "Type" have one name and need an id from `fl_plugin_parameters`, like the two "Tempo sync" of Vintage Phaser.
- Not in `fl_effects`, so live only: Distructor, Hardcore, Multiband Delay, Fruity Delay Bank, Love Philter, EQUO, Gross
  Beat (a demo version in every edition), Soundgoodizer (shows FL no knobs at all), and all VSTs.

## Which effect for what

| Job | Take | Instead, or for more |
| --- | --- | --- |
| Equalizer | Fruity Parametric EQ 2 | |
| Compressor, also with sidechain | Fruity Limiter in its COMP part | Fruity Compressor: simpler, has soft knees |
| Last limiter on the master | Emphasis | Fruity Limiter; Maximus |
| Compressor by bands | Maximus | Fruity Multiband Compressor |
| Clipper | Fruity Soft Clipper | Emphasizer; presets "Hard-clipper" and "Soft-clipper" of Emphasis, whose hardness is no knob |
| Punch of drums | Transient Processor | Compressor with attack 10-30 ms |
| Saturation, distortion | Fruity Blood Overdrive, Fruity Fast Dist | Soft saturation inside Maximus; Distructor |
| Reverb | Fruity Reeverb 2 | LuxeVerb; Fruity Convolver for real rooms |
| Delay | Fruity Delay 3 | Fruity Delay 2: fewer knobs |
| Wider | Spreader for mono sounds, Stereo Shaper for stereo ones | Vintage or Hyper Chorus |
| Mono bass | Fruity Stereo Enhancer; Maximus for the lows of a mix | |
| Bass on small speakers | Low Lifter | Saturation |
| Gain that gets automated | Fruity Balance | |
| Movement | Fruity Phaser, Flanger, PanOMatic, Peak Controller | Automation |

## What was measured

### Not neutral when added

Most effects change nothing until a knob is turned. These do:

| Effect | As it comes |
| --- | --- |
| Fruity Fast Dist | 10 dB louder, distorts |
| LuxeVerb | 5 dB louder, very wet |
| Fruity Blood Overdrive, Fruity Delay 2, Fruity Delay 3 | 4 dB louder. Delay 3 stands at 5 ms, a comb filter |
| Fruity Multiband Compressor | Compresses above -15 to -18 dB in all bands |
| Maximus | Limits at 0 dB and shifts phases: the peak rises by 2 dB, the level falls by 0.5 |
| Fruity Reeverb 2 | Dry 100 %, wet and early reflections 50 %, decay 1.5 s |
| Fruity Filter | Takes 5 dB off above 8 kHz |
| Spreader, choruses, phasers, Fruity Convolver | Working |

### Fruity Parametric EQ 2

Seven bands, ±18 dB. Band 1 is a low shelf, 7 a high shelf, the others peaks.

- "Band n order" sets the slope of a pass filter: "2" 12 dB per octave, "Steep 4" and "Gentle 4" 24, "Steep 8" 48.
- A pass filter is 6 dB down at its frequency with the width it comes with, 61 %. **Leave the width there**: less makes
  it ring (+16 dB at the corner at 0 %), more makes it lazy.
- A peak of +12 dB is down to +6 at 0.3 octaves on either side with width 10 %, 1 octave with 39 % (the default), 2 with
  80 %. At 0 % it is a needle.
- A shelf has half its gain at its frequency. At width 0 % it overshoots by 1.5 dB on both sides.

### Compressing and ducking

Fruity Limiter holds a compressor and then a limiter. "Comp ratio" goes past 1:1 into expanding ("1:4.0").

- Fruity Compressor, threshold -30 dB, 4:1, on a sound at -22 dB RMS: 10 dB quieter. No automatic gain.
- **Ducking** with Fruity Limiter: "Comp threshold" "-30 dB", "Comp ratio" "8:1", "Comp attack time" "0 ms", "Comp
  release time" "150 ms", `sidechain` the kick's insert. The pad drops by 12 dB within 25 ms and is back after 100.
  Lower the ratio or raise the threshold for less, lengthen the release for a pump. Fruity Compressor does the same and
  comes back later.
- The number in the file that names the sidechain counts the inserts that send there, in their order. A new send into an
  insert shifts it. `flp.py` corrects that for these two effects; for Maximus and VSTs of a `base` it does not.
- Their factory presets are too old to hold a sidechain: give settings.

### Loud masters

A kick and a pad, +12 dB of gain, ceiling -1 dB:

| | LUFS | True peak |
| --- | --- | --- |
| Emphasis, "True peak detection" on | -9.9 | -0.9 |
| Emphasis, off | -9.9 | -0.6 |
| Fruity Limiter, "Limiter ceiling" -1 dB | -9.4 | -0.3 |
| Maximus, "Master post gain" -1 dB | -10.7 | -0.9 |

- Only Emphasis with true peak detection keeps its ceiling. With Fruity Limiter set -2 dB for -1 dBTP.
- Maximus always limits at 0 dB before its post gain, so the post gain is the ceiling.
- Emphasis' "Loud" mode measured the same as "Versatile" there.
- Fruity Soft Clipper bends what is above its threshold towards 0 dBFS, which it never passes, and then applies the post
  gain, of which **80 % is 0 dB**. It only works on what comes near 0 dBFS: a peak at -10 dB lost 0.6 dB, with the
  threshold at a tenth of its way. Drive it with "Gain" of a Fruity Limiter whose ceiling is at "12 dB".

### Drums and colour

- Transient Processor "Attack" +60 %: highs 1.7 dB up, peak +1 dB. -60 %: 2.6 dB down. Below 250 Hz (its split) little.
- Fruity Fast Dist at pre amp 50 %, threshold 0.5: peak 3.4 dB lower, 1.4 dB louder.
- Fruity Blood Overdrive, "Pre band" 0.5, "Pre amp" 0.2: 500 Hz to 4 kHz 3-4 dB up. Its knobs show plain numbers.

### Reverb and delay

- Reeverb 2 on a send: "Dry level" "0%", "Wet level" "100%". The measured decay to -60 dB is longer than the knob says:
  0.5 gives 0.75 s, 1.5 gives 2.1, 4 gives 5.6. Predelay is exact, after 8 ms that are always there.
- Delay 3 on a send: "Output dry" "0%". "Tempo sync" "On" and "Time" "3:0" gave echoes at 375, 750, 1125 ms at 120 BPM.
  Feedback 50 % lowers each echo by 6.5 dB, 25 % by 13. Its low-pass at 1.3 kHz is in the loop and on by default.

### Width

Side against middle, and what is left of the sound in mono:

| | Side vs mid | Mono sum |
| --- | --- | --- |
| Stereo Enhancer "50% separated" | +7 dB | -2.6 dB |
| Stereo Enhancer "100% merged" | -17 dB | +0.8 dB |
| Stereo Enhancer, "Phase offset" "20 ms right" | +7 to +12 dB, uneven | -2 dB |
| Stereo Shaper, both cross knobs "-6 dB inverted" | +9.5 dB | -6 dB |
| Spreader 50 % | +5 dB | +0.2 dB |
| Spreader 100 %, low bypass 150 Hz | +10 dB above it | +0.3 dB |

- **Spreader is the one that keeps the mono sum**, and it works on mono sounds: 6 dB less side than middle at 50 %, as
  much at 100 %, which is too much. Set "Low-Frequency Bypass" to 150 Hz.
- Lows mono on a bus or the master: Maximus, "Low band stereo separation" "100% merged" at "Low band frequency"
  "150 Hz" takes 11 dB off the side below it. "Master mode" "compression off" keeps it from limiting.

### Mixer

Volumes and sends from the file are what was asked for within 0.1 dB, from +5 to -24. A slot at mix 0.5 with a -12 dB
effect gives -4 dB: dry and wet are added half and half. Pan keeps the sum of both sides within 0.5 dB.

## A mix to start from

`inserts` of a project that was rendered: kick on 11, bass 40, pad 41, pluck 42, two buses, the master. Without them it
peaked at -11 dBTP with -27 LUFS; with them at -0.9 dBTP with -12.9 LUFS. Set "Input gain" so that the limiter takes
2 to 4 dB.

```python
DUCK = {"plugin": "Fruity Limiter", "sidechain": 11, "settings": {
    "Comp threshold": "-30 dB", "Comp ratio": "4:1", "Comp attack time": "0 ms", "Comp release time": "150 ms"}}
[
    {"insert": 40, "name": "BASS", "effects": [DUCK]},
    {"insert": 41, "name": "PAD", "sends": {"90": -10}, "effects": [
        {"plugin": "Fruity Parametric EQ 2", "settings": {
            "Band 1 type": "High pass", "Band 1 freq": "150 Hz", "Band 1 order": "Steep 4"}}, DUCK]},
    {"insert": 42, "name": "PLUCK", "sends": {"91": -12, "90": -18}},
    {"insert": 90, "name": "REVERB", "effects": [{"plugin": "Fruity Reeverb 2", "settings": {
        "Dry level": "0%", "Wet level": "100%", "Decay time": "1.8 sec", "Predelay": "25 ms",
        "Low cut": "200 Hz", "High cut": "8 kHz"}}, DUCK]},
    {"insert": 91, "name": "DELAY", "effects": [{"plugin": "Fruity Delay 3", "settings": {
        "Output dry": "0%", "Delay type": "Ping Pong", "Tempo sync": "On", "Time": "3:0", "Feedback level": "35%",
        "Filter mode": "HP", "Feedback cutoff": "500 Hz"}}]},
    {"insert": 0, "effects": [
        {"plugin": "Fruity Parametric EQ 2", "settings": {"Band 1 type": "High pass", "Band 1 freq": "25 Hz"}},
        {"plugin": "Maximus", "settings": {
            "Low band stereo separation": "100% merged", "Low band frequency": "120 Hz", "Low band slope": "24 dB",
            "Master mode": "compression off"}},
        {"plugin": "Emphasis", "settings": {
            "Input gain": "17 dB", "Output ceiling": "-1 dB", "True peak detection": "On"}}]},
]
```

It shows that the settings arrive and act, not that they sound good: nobody has listened to it.

## Third-party effects here

VSTs, live only and not measured: Kickstart 2 (ducker without a sidechain; its curve is out of FL's reach), Cumpressor
(compressor), NANI (distortion), Wider (widener). Their knobs work by name like those of FL's own.

## The table behind it

`ai_fl/fl/effects.json` says where each knob lies in the plugin's saved state and what it shows along its way. After an
update quit FL and run `.venv/bin/python -m ai_fl.fl.learn` (about 14 minutes, in the background, without the mouse): it
opens an FL of its own with every effect, turns the knobs, has FL save and compares, then writes random settings into a
project and checks that FL shows them. Knobs that fail that check are left out of the table and printed.

The sidechain input is no knob, so the run does not find it: after an update render a ducked sound to see whether
`SIDECHAIN` in `effects.py` still holds.
