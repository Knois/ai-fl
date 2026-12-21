# ai-fl

**Track recreation requires synthesis.** Follow [AGENTS.md](AGENTS.md). The source is for measurement
and comparison only. Never take samples, loops, drum hits, stems or wavetable audio from the original.
Synthesize every part, sequence it in MIDI and render the saved project.

A local MCP server that lets Claude design Serum 2 sounds and work in the open FL Studio project on this
Mac. The goal is that Claude tries, hears (by measuring) and compares sounds itself, and the user judges
the result by ear instead of acting as Claude's hands.

Read before touching the area, since most of it was found by experiment and is documented nowhere else:

- `docs/fl-studio.md` — the bridge into FL, what its API refuses, undo, focus, recording, rendering, writing a `.flp`.
- `docs/serum.md` — preset format, plugin state, rendering Serum without FL, sound design facts.
- `docs/mixing.md` — mixing, mastering, sound design: what to do to a sound, in which order, how loud.
- `docs/fl-effects.md` — FL's effects and the mixer: which one for what, knobs, what was measured, a mix to start from.
- `docs/recreating-a-track.md` — rebuilding a recording or matching one sound: order of work, what to measure.

## How it works

Claude calls a tool of `server.py`, which takes one of these ways:

- **Serum presets** are files: built from a description, checked against the factory presets, saved for Serum to load.
- **Serum by ear**: the preset becomes plugin state, the real VST3 plays it in a child process, `audio.py` measures it.
- **A recording to rebuild**: `compare.py` measures how ours differs, `serum/fit.py` and `mix.py` search for settings.
- **A new project**: `fl/flp.py` writes the file itself, sounds, clips and automation included. FL is not involved.
- **The open project**: a JSON request over a virtual MIDI port to our script inside FL, which calls FL's API.
- **What FL's API lacks**: notes go through a generated piano roll script, plugins through the Add menu.
- **A saved project**: a second FL renders it to WAV, `audio.py` measures it.

## Map

| Path | Holds |
| --- | --- |
| `ai_fl/server.py` | Every MCP tool, its description and argument checks. No logic. |
| `ai_fl/serum/container.py` | Reads and writes the `.SerumPreset` file |
| `ai_fl/serum/catalog.py` | What Serum accepts, learned from the installed factory presets |
| `ai_fl/serum/build.py` | Sound description ↔ preset |
| `ai_fl/serum/render.py` | Plays a preset through the Serum VST3 in a child process |
| `ai_fl/serum/tables.py` | Wavetable from a recorded note |
| `ai_fl/serum/fit.py` | Searches for the settings that bring Serum closest to a recording |
| `ai_fl/fl/device_ai_fl.py` | Controller script that runs **inside FL**; a copy is installed into FL's settings |
| `ai_fl/fl/bridge.py` | Request/response to that script over a virtual MIDI port; `ai-fl install` |
| `ai_fl/fl/studio.py` | What the `fl_*` tools do: every change is read back and can be undone |
| `ai_fl/fl/notes.py` | Piano roll notes, through a generated piano roll script |
| `ai_fl/fl/desktop.py` | Accessibility: the Add menu, focus, closing a dialog, the note shortcut |
| `ai_fl/fl/flp.py` | Project files: reads, writes new ones from `base.flp`, leaves one channel on |
| `ai_fl/fl/effects.py` | States of FL's own effects for project files, from `effects.json` |
| `ai_fl/fl/knobs.py` | What a knob shows ↔ where it stands |
| `ai_fl/fl/learn.py` | Makes `effects.json` by turning every knob in an FL of its own |
| `ai_fl/fl/render.py` | Saved project → WAV with FL's command line, whole or channel by channel |
| `ai_fl/audio.py` | Loudness, spectrum, stereo, shape over time |
| `ai_fl/compare.py` | A recording against ours: sections, single sounds, spectrogram pair |
| `ai_fl/mix.py` | Volumes and master clipper that match a recording; FL's volume curve |
| `ai_fl/search.py` | The search behind `fit.py` and `mix.py` |
| `ai_fl/music.py` | Tempo, key, melody to notes |

`tests/test_fl.py` runs the real controller script against a simulated FL (`FakeFL`). Teach `FakeFL` how FL
really behaves before relying on it: each surprise in `docs/fl-studio.md` was first invisible to the tests.

## Commands

- `.venv/bin/python -m pytest -q` — all tests, about 75 s, no FL or Serum needed. `test_serum*.py` and `test_flp.py`
  need Serum's factory presets on disk. There is no linter or type checker.
- `.venv/bin/ai-fl` — the server (stdio). `.venv/bin/ai-fl install` — copy the controller script into FL.
- `.venv/bin/python -m ai_fl.fl.learn` — `effects.json` anew after an FL update, about 14 min, FL closed before.
- `claude mcp get ai-fl` — its registration: local scope, this project only.

From scratch: `python3.13 -m venv .venv`, `.venv/bin/pip install -e '.[dev]'`, `.venv/bin/ai-fl install`,
`claude mcp add ai-fl --scope local -- "$PWD/.venv/bin/ai-fl"`. Then once by hand, as macOS and FL ask for it:
Accessibility permission for the app the session runs in, the note script (`ARM_HELP`), the Recording dialog
(`RECORD_HELP`).

## Changing things

- A session's server keeps running the old code: ask the user to reconnect `ai-fl` (`/mcp`) to get new tools.
- To try code at once, start a second server with `Client(StdioServerParameters(command=".venv/bin/ai-fl"))` from
  `mcp`. Only one process can hold the bridge: if this session already used an `fl_*` tool, it is refused.
- After editing `device_ai_fl.py`: raise `VERSION` there and in `bridge.py`, run `ai-fl install`. FL needs no
  restart. Keep the file ASCII and small; logic belongs in `studio.py`.
- A new tool that changes the project reads its effect back, raises `FLError` when it did not happen, and records
  an undo (`docs/fl-studio.md` §Undo).
- Errors the user or model should act on are `FLError`, `PresetError` or `AudioError`; `server.py` turns them into
  `ToolError`. Say what to do next in the message.

## Trying things in the user's FL

The open project is the user's work, saved or not.

- Reading is free. Ask before a live test that changes the project, and say what will be left behind.
- Compare `fl_status` and `fl_playlist` before and after; undo every step, including after a failed one.
- Use a mixer track, pattern or Playlist track that is empty, and delete test WAVs from `Audio/Rendered/ai-fl`.
- A test that steals the focus, plays sound or opens a dialog disturbs whoever sits there: say so first.
- Rendering a project starts a second FL for seconds to minutes. Never close an FL process that `fl/render.py`
  or `fl/learn.py` did not start.

## Making a sound

1. `serum_find_presets` and `serum_read_preset`: one or two factory presets of the same kind show real values.
2. `serum_render` a base and its variants, in the register the sound is meant for; compare the bands, not the
   loudness alone. Nothing lands in Serum's library yet.
3. `serum_create_preset`. The user picks it in Serum's browser under User > AI: FL cannot load it.
4. For the open project `fl_add_plugin`, `fl_write_notes`, `fl_automate`; the user places clips and saves. For a whole
   new one `fl_write_project`, which needs no hands.
5. Ask how it sounds. The numbers describe level, tone and width, not whether it is good.

## Decisions

- Own code instead of `rosasynthesiz/flstudio-mcp` or `synopsys0/postfader-fl-studio-mcp`. The first mislists the
  parameters of VSTs and opens a local port without a password; the second is many times the size of this and
  does not touch Serum. Ideas came from both, code from neither.
- Left out on purpose, as Claude does it better directly: chord, melody and drum generators, plugin encyclopedias,
  "make it warmer" intents, multi-step run and review bookkeeping.
- File access inside FL's scripts is blocked by Image-Line as a security measure. It is not to be worked around.
- `pedalboard` is GPLv3: fine for local use, a decision to make before this project is ever published.

Measured on macOS 27.2 (arm64), FL Studio 26.1.3 (scripting API 44) and Serum 2.0.23. After an update of any of
them, distrust the two docs first.
