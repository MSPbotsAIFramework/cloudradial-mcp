"""A change is sent to the vendor once, and an unclear outcome is reported as such (T-862)."""

import json

import httpx
import pytest

from cloudradial_mcp import api_client as api

WRITES = ["POST", "DELETE"]
SENT = [httpx.ReadTimeout, httpx.WriteTimeout, httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError]
NOT_SENT = [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout]


@pytest.fixture
def upstream(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr(api.asyncio, "sleep", no_sleep)
    seen = []

    def client(outcome):
        def handler(request):
            seen.append(request)
            if isinstance(outcome, int):
                return httpx.Response(outcome, json={"message": "vendor says no"}, headers={"Retry-After": "1", "Location": "https://y.test/moved"})
            raise outcome("boom", request=request)

        http = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)  # as in the module
        monkeypatch.setattr(api, "_get_http_client", lambda: http)
        return api.CloudRadialClient("pub", "priv", "https://cr.test")

    client.seen = seen
    return client


async def failure(client, write):
    with pytest.raises(api.CloudRadialError) as caught:
        await client.request(write, "/api/beta/x")
    return json.loads(caught.value.to_envelope())["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("outcome", [301, 302, 303, 307, 308, 500, 502, 503, 504, 408, *SENT])
async def test_unclear_write_is_sent_once_and_says_so(upstream, outcome, write):
    error = await failure(upstream(outcome), write)
    assert len(upstream.seen) == 1
    assert error["retryable"] is False
    assert "may already have been carried out" in error["message"] and "do not run it again" in error["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("outcome", [400, 401, 403, 404, 409, 422, *NOT_SENT])
async def test_refused_or_never_sent_is_not_called_unclear(upstream, outcome, write):
    error = await failure(upstream(outcome), write)
    assert len(upstream.seen) == 1
    assert error["retryable"] is False
    assert "may already" not in error["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [429, 503, httpx.ReadTimeout])
async def test_reads_are_still_retried(upstream, outcome):
    error = await failure(upstream(outcome), "GET")
    assert len(upstream.seen) == api._MAX_RETRIES + 1
    assert error["retryable"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("write", WRITES)
async def test_rate_limited_write_was_not_executed_and_can_be_retried(upstream, write):
    error = await failure(upstream(429), write)
    assert len(upstream.seen) == 1  # sent once; the caller decides to send again
    assert error["retryable"] is True
    assert error["message"].startswith("Not executed") and "send it again" in error["message"]
    assert "may already" not in error["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("write", WRITES)
async def test_other_4xx_on_a_write_shows_the_vendor_reason(upstream, write):
    error = await failure(upstream(422), write)
    assert "vendor says no" in error["message"] and error["retryable"] is False
