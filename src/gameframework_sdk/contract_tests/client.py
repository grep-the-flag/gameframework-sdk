"""One lifecycle call as the framework makes it (sdk-contract-v1.md §4.6).

A 5xx, a timeout or a refused or dropped connection is transient: the identical call is repeated
with exponential backoff. Any 2xx, 3xx or 4xx is an answer and ends the call at once.
"""

import json
import time
from dataclasses import dataclass, replace
from http.client import HTTPConnection, HTTPException
from typing import cast
from urllib.parse import urlsplit

ATTEMPTS = 4
_BODY_LIMIT = 1 << 20


@dataclass(frozen=True)
class Response:
    status: int | None  # None: there was no HTTP answer
    body: bytes = b""
    failure: str = ""
    attempts: int = 1
    headers: tuple[tuple[str, str], ...] = ()  # names in lower case
    reason: str = ""

    @property
    def transient(self) -> bool:
        return self.status is None or self.status >= 500

    def json(self) -> object:
        try:
            return json.loads(self.body)
        except ValueError:
            return None

    def object(self) -> dict[str, object]:
        """The body as a JSON object, empty when it is anything else."""
        parsed = self.json()
        return cast("dict[str, object]", parsed) if isinstance(parsed, dict) else {}

    def text(self, key: str) -> str | None:
        value = self.object().get(key)
        return value if isinstance(value, str) else None

    def __str__(self) -> str:
        answer = f"no answer ({self.failure})" if self.status is None else str(self.status)
        return f"{answer} after {self.attempts} attempts" if self.attempts > 1 else answer


def origin(base_url: str) -> tuple[str, int]:
    """Host and port of a plain-HTTP origin; lifecycle endpoints have no TLS (§4.1)."""
    parts = urlsplit(base_url)
    if parts.scheme != "http" or not parts.hostname or parts.path not in ("", "/"):
        raise ValueError(f"not a plain http://host[:port] origin: {base_url!r}")
    return parts.hostname, parts.port or 80


class Client:
    def __init__(self, base_url: str, timeout: float, retry_delay: float) -> None:
        self.host, self.port = origin(base_url)
        self.timeout = timeout
        self.retry_delay = retry_delay

    def send(self, method: str, path: str, body: bytes | None, headers: dict[str, str]) -> Response:
        """One attempt."""
        connection = HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            if body is not None:
                headers = {"Content-Type": "application/json", **headers}
            connection.request(method, path, body=body, headers=headers)
            answer = connection.getresponse()
            received = tuple(sorted((name.lower(), value) for name, value in answer.getheaders()))
            body = answer.read(_BODY_LIMIT)
            return Response(answer.status, body, headers=received, reason=answer.reason)
        except (OSError, HTTPException) as error:
            return Response(None, failure=type(error).__name__)
        finally:
            connection.close()

    def call(self, method: str, path: str, body: bytes | None, headers: dict[str, str]) -> Response:
        """Up to `ATTEMPTS` attempts while the outcome is transient."""
        for attempt in range(1, ATTEMPTS):
            response = self.send(method, path, body, headers)
            if not response.transient:
                return replace(response, attempts=attempt)
            time.sleep(self.retry_delay * 2 ** (attempt - 1))
        return replace(self.send(method, path, body, headers), attempts=ATTEMPTS)
