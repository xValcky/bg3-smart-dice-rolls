"""Roll and event pipe servers (replacement for PixelsTray's RollServer)."""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Callable

from . import winpipe
from .protocol import EVENTS_PIPE, MODES, ROLL_PIPE, dice_needed

log = logging.getLogger(__name__)


class PendingRoll:
    """A roll request from the game, waiting for an answer from the UI."""

    def __init__(self, mode: str, generation: int):
        self.mode = mode
        self.generation = generation
        self.need = dice_needed(mode)
        self.created = time.monotonic()
        self._event = threading.Event()
        self._response: dict | None = None
        self._lock = threading.Lock()

    @property
    def done(self) -> bool:
        return self._event.is_set()

    def _finish(self, response: dict) -> bool:
        with self._lock:
            if self._event.is_set():
                return False
            self._response = response
            self._event.set()
            return True

    def resolve_dice(self, values: list[int]) -> bool:
        if len(values) != self.need or not all(1 <= v <= 20 for v in values):
            raise ValueError(f"need {self.need} value(s) in 1..20, got {values}")
        resp = {"mode": self.mode, "generation": self.generation, "die1": values[0]}
        if self.need == 2:
            resp["die2"] = values[1]
        return self._finish(resp)

    def resolve_electronic(self) -> bool:
        return self._finish({"mode": self.mode, "generation": self.generation, "electronic": True})

    def cancel(self, reason: str = "cancelled") -> bool:
        return self._finish({"error": reason})

    def wait(self, timeout: float | None) -> dict:
        if not self._event.wait(timeout):
            self.cancel("timeout")
        assert self._response is not None
        return self._response


class RollServer:
    """Serves the DLL's roll requests on ROLL_PIPE."""

    def __init__(
        self,
        on_request: Callable[[PendingRoll], None],
        on_click: Callable[[str], None],
        timeout_seconds: float = 0.0,
        pipe_name: str = ROLL_PIPE,
    ):
        self.on_request = on_request
        self.on_click = on_click
        self.timeout = timeout_seconds if timeout_seconds > 0 else None
        self.pipe_name = pipe_name
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._pending: PendingRoll | None = None
        self._resolved_generations: set[int] = set()
        self.client_connected = False

    def start(self) -> None:
        self._thread = threading.Thread(
            target=winpipe.serve, args=(self.pipe_name, self._handle, self._stop),
            daemon=True, name="roll-server",
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            if self._pending:
                self._pending.cancel("server stopping")
        winpipe.wake(self.pipe_name)

    def cancel_generation(self, generation: int) -> bool:
        """The game resolved this roll by itself: drop the pending request, if any."""
        with self._lock:
            self._resolved_generations.add(generation)
            pending = self._pending
        if pending and pending.generation == generation:
            return pending.cancel("cancelled")
        return False

    def _handle(self, conn: winpipe.PipeConnection) -> None:
        log.info("Mod connected to %s", self.pipe_name)
        self.client_connected = True
        with self._lock:
            # generations restart from 1 when the game (and the DLL) restarts
            self._resolved_generations.clear()
        try:
            while True:
                line = conn.read_line()
                if line is None:
                    break
                if not line:
                    continue
                log.info("<- %s", line)
                response = json.dumps(self._process(line))
                log.info("-> %s", response)
                if not conn.write_line(response):
                    break
        finally:
            self.client_connected = False
            log.info("Mod disconnected from %s", self.pipe_name)

    def _process(self, line: str) -> dict:
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            return {"error": "bad json"}

        if msg.get("action") == "click":
            try:
                self.on_click(str(msg.get("mode", "normal")))
            except Exception:
                log.exception("click handler failed")
            return {"ok": True}

        mode = msg.get("mode")
        if mode not in MODES:
            return {"error": "unknown mode"}

        pending = PendingRoll(mode, int(msg.get("generation", 0)))
        with self._lock:
            if pending.generation in self._resolved_generations:
                return {"error": "cancelled"}
            previous, self._pending = self._pending, pending
        if previous:
            previous.cancel("superseded")

        try:
            self.on_request(pending)
        except Exception:
            log.exception("request handler failed")
            pending.cancel("ui error")

        response = pending.wait(self.timeout)
        with self._lock:
            if self._pending is pending:
                self._pending = None
        return response


class EventsServer:
    """Receives fire-and-forget events from the DLL on EVENTS_PIPE."""

    def __init__(self, on_resolved: Callable[[int, int | None], None], pipe_name: str = EVENTS_PIPE):
        self.on_resolved = on_resolved
        self.pipe_name = pipe_name
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(
            target=winpipe.serve, args=(self.pipe_name, self._handle, self._stop),
            kwargs={"concurrent": True}, daemon=True, name="events-server",
        ).start()

    def stop(self) -> None:
        self._stop.set()
        winpipe.wake(self.pipe_name)

    def _handle(self, conn: winpipe.PipeConnection) -> None:
        while True:
            line = conn.read_line()
            if line is None:
                return
            if not line:
                continue
            log.info("<- event %s", line)
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("event") == "resolved":
                natural = msg.get("natural")
                self.on_resolved(int(msg.get("generation", 0)), int(natural) if natural is not None else None)
