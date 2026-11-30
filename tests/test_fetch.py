import httpx
import pytest

from metro_malin.collect.prim import PrimError, fetch_disruptions


def client_for(responses: list):
    """httpx client whose every request consumes the next response (or raises the next exception)."""
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        item = responses[len(calls) - 1]
        if isinstance(item, Exception):
            raise item
        return item

    return httpx.Client(transport=httpx.MockTransport(handler)), calls


def test_fetch_sends_key_header_and_returns_json():
    client, calls = client_for([httpx.Response(200, json={"disruptions": []})])
    assert fetch_disruptions("secret", client=client, sleep=lambda s: None) == {"disruptions": []}
    assert calls[0].headers["apikey"] == "secret"
    assert calls[0].url.path.endswith("/disruptions_bulk/disruptions/v2")


def test_fetch_retries_on_429_then_succeeds_honouring_retry_after():
    waits = []
    client, calls = client_for([
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(503),
        httpx.Response(200, json={"disruptions": []}),
    ])
    fetch_disruptions("k", client=client, sleep=waits.append, backoff_s=1.0)
    assert len(calls) == 3
    assert waits == [7.0, 2.0]


def test_fetch_retries_on_timeout_then_gives_up():
    timeout = httpx.ReadTimeout("too slow")
    client, calls = client_for([timeout, timeout, timeout])
    with pytest.raises(PrimError, match="3 attempts.*ReadTimeout"):
        fetch_disruptions("k", client=client, max_attempts=3, sleep=lambda s: None)
    assert len(calls) == 3


def test_fetch_does_not_retry_auth_errors_nor_leak_the_key():
    client, calls = client_for([httpx.Response(401, text="Invalid key")])
    with pytest.raises(PrimError) as excinfo:
        fetch_disruptions("super-secret-key", client=client, sleep=lambda s: None)
    assert len(calls) == 1
    assert "401" in str(excinfo.value)
    assert "super-secret-key" not in str(excinfo.value)
