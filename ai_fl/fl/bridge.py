"""Request/response channel to the controller script inside FL Studio."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

PORT_NAME = "ai-fl"
SETTINGS = Path(
    os.environ.get("FL_SETTINGS_DIR", Path.home() / "Documents/Image-Line/FL Studio/Settings")
)
STATE = Path.home() / "Library/Application Support/ai-fl"
CONTROLLER = Path(__file__).with_name("device_ai_fl.py")
INSTALLED = SETTINGS / "Hardware" / "ai-fl" / CONTROLLER.name

# Keep in step with device_ai_fl.py.
VERSION = 4
HEADER = b"\x7dAF"
REQUEST, RESPONSE = 1, 2
CHUNK = 700

# macOS stops delivering from a virtual MIDI source for good once it sends too much:
# 80 KB at once or 14 KB/s for a few seconds does it, 40 KB at once and 9 KB/s do not
# (measured on macOS 27.2). The way back from FL has no such limit.
BURST = 24_000
BYTES_PER_SECOND = 6_000

HELP = (
    "FL Studio does not answer. Open FL Studio with a project loaded. "
    "If it is already open, restart it once: FL links the script when it starts."
)


class FLError(RuntimeError):
    """Something FL Studio refused or could not do."""


class Ports(Protocol):
    def open(self, receive: Callable[[bytes], None]) -> None: ...
    def send(self, frame: bytes) -> None: ...
    def close(self) -> None: ...


def claim() -> Any:
    """Make this the only session that talks to FL until the returned file is closed."""
    STATE.mkdir(parents=True, exist_ok=True)
    lock_file = (STATE / "bridge.lock").open("w")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        raise FLError("another session is already connected to FL Studio; close it first") from None
    return lock_file


class MidiPorts:
    """A virtual MIDI pair; FL sees both ends under one name and links them itself."""

    def __init__(self) -> None:
        self._lock_file: Any = None
        self._in: Any = None
        self._out: Any = None

    def open(self, receive: Callable[[bytes], None]) -> None:
        import rtmidi

        self._lock_file = claim()
        self._out = rtmidi.MidiOut()
        self._out.open_virtual_port(PORT_NAME)
        self._in = rtmidi.MidiIn()
        self._in.ignore_types(sysex=False)
        self._in.set_callback(lambda event, _: receive(bytes(event[0])))
        self._in.open_virtual_port(PORT_NAME)

    def send(self, frame: bytes) -> None:
        self._out.send_message(frame)

    def close(self) -> None:
        for port in (self._in, self._out):
            if port is not None:
                port.close_port()
                port.delete()
        self._in = self._out = None
        if self._lock_file is not None:
            self._lock_file.close()
            self._lock_file = None


def _pair(number: int) -> bytes:
    return bytes([number >> 7 & 0x7F, number & 0x7F])


class Bridge:
    def __init__(self, ports: Ports | None = None, timeout: float = 4.0) -> None:
        self._ports = ports or MidiPorts()
        self._timeout = timeout
        self._opened = False
        self._lock = threading.Lock()
        self._next_id = int(time.time()) & 0x3FFF
        self._waiting: bytes | None = None
        self._parts: dict[int, bytes] = {}
        self._answer: Any = None
        self._done = threading.Event()
        self._budget, self._budget_at = float(BURST), time.monotonic()
        self.session: str | None = None

    def _receive(self, data: bytes) -> None:
        data = data.removeprefix(b"\xf0").removesuffix(b"\xf7")
        if data[:3] != HEADER or len(data) < 10 or data[3] != RESPONSE or data[4:6] != self._waiting:
            return
        self._parts[data[6] << 7 | data[7]] = data[10:]
        total = data[8] << 7 | data[9]
        if len(self._parts) == total:
            self._answer = b"".join(self._parts[i] for i in range(total))
            self._done.set()

    def _exchange(self, request: dict[str, Any], timeout: float) -> Any:
        body = json.dumps(request, separators=(",", ":")).encode("ascii")
        pieces = [body[i : i + CHUNK] for i in range(0, len(body), CHUNK)]
        self._next_id = (self._next_id + 1) & 0x3FFF
        request_id = _pair(self._next_id)
        self._parts, self._waiting = {}, request_id
        self._done.clear()
        for number, piece in enumerate(pieces):
            head = HEADER + bytes([REQUEST]) + request_id + _pair(number) + _pair(len(pieces))
            frame = b"\xf0" + head + piece + b"\xf7"
            self._spend(len(frame))
            self._ports.send(frame)
        try:
            if not self._done.wait(timeout):
                raise TimeoutError
            return json.loads(self._answer)
        finally:
            self._waiting = None

    def _spend(self, size: int) -> None:
        now = time.monotonic()
        self._budget = min(BURST, self._budget + (now - self._budget_at) * BYTES_PER_SECOND) - size
        self._budget_at = now
        if self._budget < 0:
            time.sleep(-self._budget / BYTES_PER_SECOND)

    def open(self) -> None:
        if not self._opened:
            self._ports.open(self._receive)
            self._opened = True

    def close(self) -> None:
        if self._opened:
            self._ports.close()
            self._opened = False

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """No session sends requests meanwhile: a second FL instance links the same port and would answer too."""
        with self._lock:
            lock_file = None if self._opened else claim()
            try:
                yield
            finally:
                if lock_file is not None:
                    lock_file.close()

    def connect(self, wait: float | None = None) -> dict[str, Any]:
        """Wait until the controller answers; FL attaches a moment after the port appears."""
        with self._lock:
            used = self._opened
            self.open()
            start, wait = time.monotonic(), self._timeout if wait is None else wait
            while True:
                try:
                    reply = self._exchange({"op": "hello"}, 0.5)
                    break
                except TimeoutError:
                    waited = time.monotonic() - start
                    if waited > wait:
                        raise FLError(HELP) from None
                    if used and waited > wait / 3:
                        # The old port may have been cut off; FL attaches to a new one by itself.
                        used = False
                        self.close()
                        self.open()
        if "error" in reply:
            raise FLError(reply["error"])
        hello = reply["ok"]
        if hello["controller"] != VERSION:
            # FL reads the script again when the port comes back.
            self.close()
            raise FLError("the script in FL Studio is outdated: run `ai-fl install` and repeat the request")
        self.session = hello["session"]
        return hello

    def request(self, op: str, *, wait: float | None = None, **fields: Any) -> Any:
        """Run one operation in the project that was open at connect() time.

        FL answers nothing while it loads a plugin: wait longer then.
        """
        if self.session is None:
            self.connect()
        with self._lock:
            try:
                reply = self._exchange({"op": op, "session": self.session, **fields}, wait or self._timeout)
            except TimeoutError:
                self.session = None
                raise FLError(
                    "FL Studio stopped answering; a change may or may not have been applied. " + HELP
                ) from None
        if "error" in reply:
            if reply["session"] != self.session:
                self.session = None
            raise FLError(reply["error"])
        return reply["ok"]


def install() -> tuple[Path, bool]:
    """Copy the controller script into FL's settings. Returns its path and whether it changed."""
    if not (SETTINGS / "Hardware").is_dir():
        raise FLError(f"no FL Studio settings in {SETTINGS}; start FL Studio once or set FL_SETTINGS_DIR")
    if INSTALLED.is_file() and INSTALLED.read_bytes() == CONTROLLER.read_bytes():
        return INSTALLED, False
    INSTALLED.parent.mkdir(exist_ok=True)
    temporary = INSTALLED.with_suffix(".tmp")
    shutil.copyfile(CONTROLLER, temporary)
    os.replace(temporary, INSTALLED)
    return INSTALLED, True
