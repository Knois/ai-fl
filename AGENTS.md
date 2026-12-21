# Recreating music in FL Studio

Synthesize every instrument, including drums, noise, transitions and tails. This applies
even when the user asks for an exact match or gives you a local source file.

- Use the original and any separated stems for analysis and comparison only. Measure
  timing, pitch, spectra, envelopes and stereo motion to guide sound design.
- Never cut, sample, replay or layer audio from the original. This includes isolated
  hits, filtered bands, residuals, loops and audio hidden inside a preset. Do not turn
  the reference into a wavetable, impulse response or sample bank.
- Build playable patches from oscillators, generated noise, modulation and effects.
  Use MIDI and automation for the arrangement. Render the preview from that project.
- Verify both the saved presets and the plugin states inside the FLP. Check the origin
  of custom tables and confirm the arrangement plays independently of the reference.
  Report remaining differences honestly.

Read [the reconstruction workflow](docs/recreating-a-track.md) before starting.
