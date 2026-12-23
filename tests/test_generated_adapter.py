"""Adapter/registration tests for the spec-generated CloudRadial tools (SpecClient, grant gate in create_mcp_server)."""
import json

import httpx
import pytest

from cloudradial_mcp import api_client
from cloudradial_mcp.api_client import CloudRadialClient, CloudRadialError, SpecClient
from cloudradial_mcp.config import Settings
from cloudradial_mcp.server import create_mcp_server
from cloudradial_mcp.tools import generated as G
from cloudradial_mcp.tools.generated_ops import EXCLUDED, OPS as _ALL_OPS

OPS = [o for o in _ALL_OPS if o["name"] not in EXCLUDED]


def _install(monkeypatch, handler):
    monkeypatch.setattr(api_client, "_http_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    async def nosleep(_):
        return None

    monkeypatch.setattr(api_client.asyncio, "sleep", nosleep)
    return SpecClient(CloudRadialClient("pub", "priv"))


@pytest.mark.asyncio
async def test_spec_client_basic_auth_json_body_and_patch_content_type(monkeypatch):
    seen = {}

    def handler(req):
        seen["req"] = req
        return httpx.Response(200, json={"ok": 1})

    sc = _install(monkeypatch, handler)
    await sc.request("PATCH", "/v2/courseenrollment/5", json_body=[{"op": "replace"}],
                     headers={"Content-Type": "application/json-patch+json", "Authorization": "evil"})
    r = seen["req"]
    assert r.method == "PATCH" and r.url.path == "/v2/courseenrollment/5"
    assert r.headers["Content-Type"] == "application/json-patch+json"
    assert r.headers["Authorization"].startswith("Basic ") and "evil" not in r.headers["Authorization"]
    assert json.loads(r.content) == [{"op": "replace"}]


@pytest.mark.asyncio
async def test_writes_sent_once_reads_retry_5xx(monkeypatch):
    calls = {"n": 0}

    def h500(req):
        calls["n"] += 1
        return httpx.Response(503, json={"message": "down"})

    sc = _install(monkeypatch, h500)
    with pytest.raises(CloudRadialError):
        await sc.request("POST", "/v2/company", json_body={})
    assert calls["n"] == 1
    calls["n"] = 0
    with pytest.raises(CloudRadialError):
        await sc.request("GET", "/v2/company/1")
    assert calls["n"] == 4  # 1 + 3 retries
    calls["n"] = 0
    with pytest.raises(CloudRadialError):  # GET typed side effect behaves as a write
        await sc.request("GET", "/v2/x", side_effect=True)
    assert calls["n"] == 1

    def h429(req):
        calls["n"] += 1
        return httpx.Response(429, headers={"Retry-After": "0"}, json={})

    calls["n"] = 0
    sc = _install(monkeypatch, h429)
    with pytest.raises(CloudRadialError):
        await sc.request("DELETE", "/v2/company/1")
    assert calls["n"] == 1  # a write is sent once; 429 is reported, not retried


@pytest.mark.asyncio
async def test_write_error_envelope_not_retryable(monkeypatch):

    op = next(o for o in OPS if o["method"] == "POST" and o["cls"] == "write")
    mcp_calls = []

    class Boom:
        async def request(self, *a, **k):
            raise CloudRadialError(503, "down")

    fn = G._build_fn(op, lambda: Boom(), lambda n: True)
    kw = {p["py"]: ("1" if p["type"] != "integer" else 1) for p in op["params"] if p["req"]}
    if op["body"] and op["body"]["req"]:
        kw["body"] = {}
    out = json.loads(await fn(**kw))
    assert out["error"]["retryable"] is False


@pytest.mark.asyncio
async def test_server_registers_generated_tools_only_behind_grant():
    s = Settings()
    names = {t.name for t in await create_mcp_server(s).list_tools()}
    assert not any(o["name"] in names for o in OPS)
    gated = {t.name: t for t in await create_mcp_server(s, check_grant=lambda n: True).list_tools()}
    served = [o for o in OPS if o["cls"] in G.SERVED]
    assert {o["cls"] for o in served} == {"read", "restricted_read", "write", "high_risk"}
    assert all(o["name"] in gated and gated[o["name"]].meta["requiresExplicitGrant"] is True for o in served)
    assert not any("confirm" in gated[o["name"]].inputSchema["properties"] for o in served)
    assert "cloudradial_get_companies" in names


@pytest.mark.asyncio
@pytest.mark.parametrize("exc", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), httpx.ConnectTimeout("t/o")])
async def test_network_error_read_retried_write_not(monkeypatch, exc):
    calls = {"n": 0}

    def boom(req):
        calls["n"] += 1
        raise exc

    sc = _install(monkeypatch, boom)
    with pytest.raises(CloudRadialError) as e:
        await sc.request("GET", "/v2/company/1")
    assert e.value.status_code == 0 and calls["n"] == 4  # 1 + 3 retries
    calls["n"] = 0
    with pytest.raises(CloudRadialError) as e:
        await sc.request("POST", "/v2/company", json_body={})
    assert e.value.status_code == 0 and calls["n"] == 1  # a write is never replayed after a network failure
    calls["n"] = 0
    with pytest.raises(CloudRadialError):
        await sc.request("GET", "/v2/x", side_effect=True)
    assert calls["n"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("exc", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")])
async def test_generated_tool_network_error_envelope(monkeypatch, exc):
    """End to end through a generated tool: a network failure/timeout returns an upstream_error envelope; only reads are retryable."""

    sc = _install(monkeypatch, lambda req: (_ for _ in ()).throw(exc))
    for cls_set, confirm in ((("read", "restricted_read"), False), (("write", "high_risk"), True)):
        op = next(o for o in OPS if o["method"] == ("GET" if not confirm else "POST") and o["cls"] in cls_set)
        fn = G._build_fn(op, lambda: sc, lambda n: True)
        kw = {p["py"]: ("1" if p["type"] != "integer" else 1) for p in op["params"] if p["req"]}
        if op["body"] and op["body"]["req"]:
            kw["body"] = {}
        out = json.loads(await fn(**kw) if confirm else await fn(**kw))
        assert out["error"]["code"] == "upstream_error"
        assert out["error"]["retryable"] is (not confirm)


@pytest.mark.asyncio
async def test_secret_tool_returns_whole_secret_and_other_tools_withhold_it():
    secret = "whsec_" + "A1b2" * 400  # far longer than the per-string cap
    reply = {"id": 7, "name": "hook", "signingSecret": secret}

    class Fake:
        async def request(self, *a, **k):
            return reply

    for name in G.SECRET_TOOLS:
        op = next(o for o in OPS if o["name"] == name)
        assert G._summary(op).startswith("Returns a password / secret in plain text.")
        kw = {p["py"]: 1 for p in op["params"] if p["req"]}
        if op["body"] and op["body"]["req"]:
            kw["body"] = {}
        assert json.loads(await G._build_fn(op, lambda: Fake(), lambda n: True)(**kw))["signingSecret"] == secret
    other = next(o for o in OPS if o["method"] == "PUT" and o["cls"] in ("write", "high_risk") and o["name"] not in G.SECRET_TOOLS)
    kw = {p["py"]: 1 for p in other["params"] if p["req"]}
    if other["body"] and other["body"]["req"]:
        kw["body"] = {}
    out = await G._build_fn(other, lambda: Fake(), lambda n: True)(**kw)
    assert secret not in out and "signingSecret" not in out
