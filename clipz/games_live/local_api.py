"""For games that answer questions of other programs on the same computer over HTTP."""

from __future__ import annotations

import http.client
import json
import ssl
from typing import Any


class LocalApi:
    """One connection to such a game, which is opened again whenever the game has closed it."""

    def __init__(self, port: int, *, encrypted: bool = False) -> None:
        self._port = port
        self._trust: ssl.SSLContext | None = None
        if encrypted:
            # The game signs its answers with a certificate of its own. They never leave this computer, so that is fine.
            self._trust = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            self._trust.check_hostname = False
            self._trust.verify_mode = ssl.CERT_NONE
        self._line: http.client.HTTPConnection | None = None

    def _connect(self) -> http.client.HTTPConnection:
        if self._trust:
            return http.client.HTTPSConnection("127.0.0.1", self._port, timeout=2.0, context=self._trust)
        return http.client.HTTPConnection("127.0.0.1", self._port, timeout=2.0)

    def ask(self, path: str) -> Any:
        """The answer, or None when there is none: no match is running, or the game is still starting."""
        line, self._line = self._line or self._connect(), None
        try:
            line.request("GET", path)
            answer = line.getresponse()
            contents = answer.read()
            found = json.loads(contents) if answer.status == 200 else None
        except (OSError, http.client.HTTPException, ValueError):
            line.close()
            return None
        self._line = line
        return found

    def close(self) -> None:
        if self._line:
            self._line.close()
            self._line = None
