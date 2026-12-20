# name=AI FL
# supportedDevices=ai-fl
"""Runs inside FL Studio and executes scripting API calls sent over MIDI SysEx.

FL links this script to the virtual MIDI port named in supportedDevices. Its
interpreter has no sockets or files, so SysEx is the only way in or out.
All logic lives in ai_fl.fl.studio; keep this file small, because a change
here has to be installed into FL first. FL reads it as ASCII.
"""

import json
import time

import arrangement
import channels
import device
import general
import midi
import mixer
import patterns
import playlist
import plugins
import transport
import ui

VERSION = 4

# Wire format, shared with bridge.py: F0 7D 'A' 'F' direction id(2) part(2) total(2) json F7,
# numbers as two 7-bit bytes. JSON is kept ASCII, which makes it valid SysEx data.
HEADER = b"\x7dAF"
REQUEST, RESPONSE = 1, 2
CHUNK = 700
FRAMES_PER_TICK = 8

# A change is acknowledged this many ticks later: until then FL can still report the old value.
SETTLE_TICKS = 2

# The song position standing still for this many ticks means that playback got to its end.
HELD_TICKS = 10

# FL pads every VST to 4240 parameters; from 4096 on they are MIDI CCs.
PLUGIN_PARAMS = 4096

MODULES = {
    "arrangement": arrangement,
    "channels": channels,
    "general": general,
    "mixer": mixer,
    "patterns": patterns,
    "playlist": playlist,
    "plugins": plugins,
    "transport": transport,
    "ui": ui,
}

_session = ""
_ticks = 0
_parts = {}
_held = []
_outbox = []
_report = ""
_peaks = None
_curve = None


def _new_session():
    global _session, _peaks, _curve
    _session = "%.6f" % time.time()
    _peaks = _curve = None


def _hello(request):
    return {
        "controller": VERSION,
        "fl": ui.getVersion(),
        "api": general.getVersion(),
        "session": _session,
        "editable": bool(general.safeToEdit()),
    }


def _run(module, name, args, soft):
    try:
        if module == "midi":
            return getattr(midi, name)
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(MODULES[module], name)(*args)
    except Exception as error:
        if soft:
            return None
        raise RuntimeError("%s.%s%r: %s" % (module, name, tuple(args), error))


def _call(request):
    """Run [module, function, args] calls in order; stop at the first error unless soft.

    A call with a fourth item [start, stop] runs once per number, which takes the
    place of null in args, and yields a list.
    """
    if request.get("write") and not general.safeToEdit():
        raise RuntimeError("FL Studio is busy: close the open dialog or menu and try again")
    results = []
    soft = request.get("soft")
    for call in request["calls"]:
        module, name, args = call[:3]
        if len(call) == 3:
            results.append(_run(module, name, args, soft))
        else:
            results.append(
                [_run(module, name, [n if a is None else a for a in args], soft) for n in range(*call[3])]
            )
    return results


def _params(request):
    """Named parameters in [start, stop); the unnamed slots are padding."""
    index, slot, use_global = request["plugin"]
    stop = min(request["stop"], plugins.getParamCount(index, slot, use_global), PLUGIN_PARAMS)
    found = []
    for number in range(request["start"], stop):
        name = plugins.getParamName(number, index, slot, use_global)
        if name and name.strip():
            found.append([number, name])
    return {"params": found, "more": stop == request["stop"]}


def _values(request):
    index, slot, use_global = request["plugin"]
    found = []
    for number in request["numbers"]:
        # Some VSTs (Spire) answer the first request after a change with garbage.
        plugins.getParamValueString(number, index, slot, use_global)
        found.append(
            [
                plugins.getParamValue(number, index, slot, use_global),
                plugins.getParamValueString(number, index, slot, use_global),
            ]
        )
    return found


def _effects(request):
    found = []
    for track in range(mixer.trackCount()):
        slots = mixer.getSlotCount(track) if hasattr(mixer, "getSlotCount") else 10
        for slot in range(slots):
            if plugins.isValid(track, slot):
                found.append([track, slot, plugins.getPluginName(track, slot)])
    return found


def _last_report(request):
    return _report


def _watch_peaks(request):
    """Start collecting the highest level of every mixer track, or stop and return them."""
    global _peaks
    found = _peaks
    _peaks = [0.0] * mixer.trackCount() if request["run"] else None
    return [round(peak, 5) for peak in found or []]


def _collect_peaks():
    for track in range(len(_peaks)):
        _peaks[track] = max(_peaks[track], mixer.getTrackPeaks(track, midi.PEAK_LR))


def _run_curve(request):
    """Turn a control along [tick, 0..1] points during the next playback, or tell how that went."""
    global _curve
    if "points" in request:
        _curve = {"event": request["event"], "points": request["points"], "tick": -1, "held": 0, "sent": 0, "done": False}
    return {"sent": _curve["sent"], "done": _curve["done"]} if _curve else None


def _follow_curve():
    tick = transport.getSongPos(midi.SONGLENGTH_ABSTICKS)
    points = _curve["points"]
    # While recording FL holds at the end of a pattern; otherwise it starts over.
    _curve["held"] = _curve["held"] + 1 if 0 < tick == _curve["tick"] else 0
    if tick < _curve["tick"] or tick > points[-1][0] or _curve["held"] > HELD_TICKS:
        _curve["done"] = True
        transport.stop()
        return
    _curve["tick"] = tick
    value = points[0][1]
    for (left, low), (right, high) in zip(points, points[1:]):
        if left <= tick:
            value = low + (high - low) * min(1.0, (tick - left) / max(right - left, 1))
    general.processRECEvent(_curve["event"], int(value * midi.FromMIDI_Max), midi.REC_MIDIController)
    _curve["sent"] += 1


OPERATIONS = {
    "hello": _hello,
    "call": _call,
    "params": _params,
    "values": _values,
    "effects": _effects,
    "report": _last_report,
    "peaks": _watch_peaks,
    "curve": _run_curve,
}


def _pair(number):
    return bytes([number >> 7 & 0x7F, number & 0x7F])


def _reply(request_id, payload):
    body = json.dumps(payload, separators=(",", ":"), default=str).encode("ascii")
    pieces = [body[i : i + CHUNK] for i in range(0, len(body), CHUNK)]
    for number, piece in enumerate(pieces):
        head = HEADER + bytes([RESPONSE]) + request_id + _pair(number) + _pair(len(pieces))
        _outbox.append(b"\xf0" + head + piece + b"\xf7")
    _flush()


def _flush():
    for _ in range(min(FRAMES_PER_TICK, len(_outbox))):
        device.midiOutSysex(_outbox.pop(0))


def _receive(event):
    data = bytes(getattr(event, "sysex", None) or b"")
    if data[:1] == b"\xf0":
        data = data[1:]
    if data[-1:] == b"\xf7":
        data = data[:-1]
    if data[:3] != HEADER or len(data) < 10 or data[3] != REQUEST:
        return
    event.handled = True
    request_id = data[4:6]
    part, total = data[6] << 7 | data[7], data[8] << 7 | data[9]
    if request_id not in _parts:
        # Requests never overlap, so anything older was abandoned.
        _parts.clear()
        _parts[request_id] = {}
    _parts[request_id][part] = data[10:]
    if len(_parts[request_id]) < total:
        return
    pieces = _parts.pop(request_id)
    request = {}
    try:
        request = json.loads(b"".join(pieces[i] for i in range(total)).decode("ascii"))
        expected = request.get("session")
        if expected and expected != _session:
            raise RuntimeError("another project was opened in FL Studio; look at it again first")
        payload = {"ok": OPERATIONS[request["op"]](request), "session": _session}
    except Exception as error:
        payload = {"error": str(error) or type(error).__name__, "session": _session}
    if request.get("write"):
        _held.append((_ticks + SETTLE_TICKS, request_id, payload))
    else:
        _reply(request_id, payload)


def OnInit():
    _new_session()
    print("AI FL controller %d is ready" % VERSION)


def OnProjectLoad(status):
    _new_session()


def OnIdle():
    global _ticks, _report
    _ticks += 1
    # The note script answers through the hint bar, where the next mouse move erases it.
    hint = ui.getHintMsg()
    if hint and hint.startswith("AIFL "):
        _report = hint
        ui.setHintMsg("AI FL: done")
    if _peaks is not None:
        _collect_peaks()
    if _curve and not _curve["done"] and transport.isPlaying():
        _follow_curve()
    while _held and _held[0][0] <= _ticks:
        _, request_id, payload = _held.pop(0)
        _reply(request_id, payload)
    _flush()


# FL delivers SysEx through one callback or the other depending on the build.
def OnSysEx(event):
    _receive(event)


def OnMidiMsg(event):
    _receive(event)
