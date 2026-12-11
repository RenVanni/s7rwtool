"""Background execution: cyclic poller thread and one-shot tasks."""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from PySide6.QtCore import QObject, QThread, Signal, Slot

from .plc import ConnectionLost, PlcClient
from .injection import play


class Poller(QThread):
    """Reads the current tag set every ``interval_ms`` until stopped."""

    results = Signal(object, float)  # {row_id: (value, error)}, cycle time ms (object: int keys survive)
    lost = Signal(str)              # connection dropped
    failed = Signal(str)            # unexpected error (polling stops)

    def __init__(self, plc: PlcClient, interval_ms: int, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._plc = plc
        self._interval = interval_ms / 1000.0
        self._items: list = []
        self._items_lock = threading.Lock()
        self._stop = threading.Event()

    def set_items(self, items: list) -> None:
        with self._items_lock:
            self._items = list(items)

    def set_interval(self, interval_ms: int) -> None:
        self._interval = interval_ms / 1000.0

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        while not self._stop.is_set():
            t0 = time.perf_counter()
            with self._items_lock:
                items = self._items
            try:
                res = self._plc.read(items)
            except ConnectionLost as e:
                self.lost.emit(str(e))
                return
            except Exception as e:  # pragma: no cover - defensive
                self.failed.emit(f"{type(e).__name__}: {e}")
                return
            elapsed = time.perf_counter() - t0
            if not self._stop.is_set():
                self.results.emit(res, elapsed * 1000.0)
            self._stop.wait(max(self._interval - elapsed, 0.0))


class Injector(QThread):
    """Plays one recorded signal into one tag (see ``injection.play``)."""

    progress = Signal(object)  # injection.Progress
    ended = Signal(str)        # why playback ended (finished, stopped, write errors)
    lost = Signal(str)         # connection dropped
    failed = Signal(str)       # unexpected error

    def __init__(self, plc: PlcClient, key, tag, times, payloads, period: float, *,
                 loop: bool = True, speed: float = 1.0, end_payload: bytes | None = None,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.key, self.tag = key, tag
        self._args = (plc, key, tag, times, payloads, period)
        self._opts = dict(loop=loop, speed=speed, end_payload=end_payload)
        self._stop = threading.Event()
        self.outcome: str | None = None  # set when run() ends, readable after wait()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        try:
            reason = play(*self._args, self._stop, on_progress=self.progress.emit, **self._opts)
        except ConnectionLost as e:
            self.outcome = f"Connection lost: {e}"
            self.lost.emit(str(e))
        except Exception as e:  # pragma: no cover - defensive
            self.outcome = f"Failed: {type(e).__name__}: {e}"
            self.failed.emit(self.outcome)
        else:
            self.outcome = reason
            self.ended.emit(reason)


class _Bridge(QObject):
    """Lives on the GUI thread; signals emitted from the worker thread are
    therefore delivered (queued) to the slots on the GUI thread."""

    done = Signal(object)
    error = Signal(object)

    def __init__(self, on_done, on_error) -> None:
        super().__init__()
        self._on_done = on_done
        self._on_error = on_error
        self.done.connect(self._handle_done)
        self.error.connect(self._handle_error)

    @Slot(object)
    def _handle_done(self, r) -> None:
        _running.discard(self)
        self._on_done(r)

    @Slot(object)
    def _handle_error(self, e) -> None:
        _running.discard(self)
        self._on_error(e)


_running: set[_Bridge] = set()


def run_in_background(
    fn: Callable[[], Any],
    on_done: Callable[[Any], None],
    on_error: Callable[[BaseException], None],
) -> None:
    """Run ``fn`` on a worker thread; callbacks fire on the GUI thread."""
    bridge = _Bridge(on_done, on_error)
    _running.add(bridge)

    def target():
        try:
            r = fn()
        except BaseException as e:  # noqa: BLE001 - forwarded to GUI
            bridge.error.emit(e)
        else:
            bridge.done.emit(r)

    threading.Thread(target=target, daemon=True).start()
