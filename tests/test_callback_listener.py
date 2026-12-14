"""The callback listener's reading of HTTP/1.1 request framing."""

import socket
from urllib.parse import urlsplit

import pytest

from gameframework_sdk.contract_tests.framework import CallbackListener, Delivery

HEAD = b"POST /api/v1/callback/solved HTTP/1.1\r\nHost: callback.test\r\n"
CHUNKED = HEAD + b"Transfer-Encoding: chunked\r\n\r\n"


def received(request: bytes) -> tuple[bytes, list[Delivery]]:
    with CallbackListener("127.0.0.1", 0, "127.0.0.1") as listener:
        address = urlsplit(listener.url)
        with socket.create_connection(("127.0.0.1", address.port or 80), timeout=5) as client:
            client.sendall(request)
            answer = client.recv(1024)
        return answer, listener.received()


def test_chunk_extensions_and_trailers_are_not_part_of_the_body() -> None:
    answer, deliveries = received(CHUNKED + b"3;x=y\r\nabc\r\n2\r\nde\r\n0\r\nX-Sum: 1\r\n\r\n")
    assert b" 200 " in answer
    assert [d.body for d in deliveries] == [b"abcde"]


@pytest.mark.parametrize(
    "request_bytes",
    [
        CHUNKED + b"zz\r\n",
        CHUNKED + b"-5\r\n",
        CHUNKED + b"200000\r\n",
        HEAD + b"Content-Length: many\r\n\r\n",
    ],
    ids=["not-a-size", "negative", "over-the-limit", "bad-length"],
)
def test_a_request_with_broken_framing_is_recorded_without_a_body(request_bytes: bytes) -> None:
    answer, deliveries = received(request_bytes)
    assert b" 200 " in answer
    assert [(d.method, d.body) for d in deliveries] == [("POST", b"")]
