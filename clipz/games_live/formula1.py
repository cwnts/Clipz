"""The Formula 1 games send their telemetry to the player's own computer as UDP packets.

EA describes them in a document for every game. All that matters here is in the head of a packet and in packet 3, which
names an event with four letters, followed by the cars that it is about.
"""

from __future__ import annotations

import socket
import time
from typing import Any

from .base import Source

_PORT = 20777
_EVENT = 3


def _head(packet: bytes) -> tuple[int, int, int] | None:
    """(kind of packet, the player's car, length of the head). The head has grown in 2019, 2020 and 2023."""
    year = int.from_bytes(packet[:2], "little")
    if not 2018 <= year <= 2100:
        return None
    kind, car, size = {2018: (3, 20, 21), 2019: (5, 22, 23)}.get(year, (5, 22, 24) if year < 2023 else (6, 27, 29))
    return (packet[kind], packet[car], size) if len(packet) >= size else None


class Listener(Source):
    _PATIENCE = 300.0  # the game is silent in its menus

    def listen(self) -> None:
        started = time.monotonic()
        while not self.stopping.is_set():
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as line:
                    # Only this computer: on Windows, anything more would make the firewall ask in the middle of a race.
                    line.bind(("127.0.0.1", int(self.profile.options.get("port", _PORT))))
                    line.settimeout(1.0)
                    self.problem = ""
                    self._receive(line, started)
            except OSError as exc:
                self.problem = f"Another program already receives the telemetry of {self.profile.name}: {exc.strerror or exc}"
                self.stopping.wait(5.0)

    def _receive(self, line: socket.socket, started: float) -> None:
        while not self.stopping.is_set():
            try:
                packet = line.recv(4096)
            except TimeoutError:
                if not self.heard_at and time.monotonic() - started > self._PATIENCE:
                    self.problem = self.profile.setup
                continue
            head = _head(packet)
            if head is None:
                continue
            self.heard_at, self.problem = time.time(), ""
            kind, me, size = head
            if kind == _EVENT:
                self._hear(packet[size : size + 4].decode("ascii", "replace"), list(packet[size + 4 : size + 6]), me)

    def _hear(self, event: str, cars: list[Any], me: int) -> None:
        if me not in cars:
            return
        first = cars[0] == me
        if event == "OVTK" and first:
            self.play("overtake")
        elif event == "FTLP" and first:
            self.play("fastest_lap")
        elif event == "COLL":
            self.play("collision")
        elif event == "RCWN" and first:
            self.play("win", final=True)
