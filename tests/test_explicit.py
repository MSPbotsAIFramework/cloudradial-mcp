# Copyright 2026 MSPbots.ai
# SPDX-License-Identifier: Apache-2.0
"""Generated tools ship switched off: listed and run only for requests that carry the explicit header.

Everything is offline: httpx.AsyncClient.send is replaced, nothing reaches the vendor.
"""
import asyncio
import json

import httpx
import pytest
from starlette.testclient import TestClient

from cloudradial_mcp import __main__ as entry
from cloudradial_mcp.__main__ import _build_http_app
from cloudradial_mcp.config import Settings
from cloudradial_mcp.server import create_mcp_server
from cloudradial_mcp.tools import explicit
from cloudradial_mcp.tools.generated_ops import EXCLUDED, OPS as _ALL_OPS

OPS = [o for o in _ALL_OPS if o["name"] not in EXCLUDED]

OPEN = {explicit.HEADER: "1"}
CREDS = {"X-CloudRadial-Public-Key": "pub", "X-CloudRadial-Private-Key": "priv"}


def _result(response):
    if response.headers["content-type"].startswith("text/event-stream"):
        data = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
        return json.loads(data[-1])["result"]
    return response.json()["result"]


@pytest.fixture
def rpc(monkeypatch):
    sent = []

    async def send(client, request, **kw):
        sent.append(request)
        return httpx.Response(200, json=[], request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    settings = Settings()
    app = _build_http_app(create_mcp_server(settings, check_grant=explicit.opened), settings)
    with TestClient(app) as client:

        def call(method, params=None, headers=None):
            r = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                headers={"Accept": "application/json, text/event-stream", **CREDS, **(headers or {})},
            )
            assert r.status_code == 200, r.text
            return _result(r)

        call.sent = sent
        yield call


def tools(result):
    return {t["name"]: t for t in result["tools"]}


ALL = ("read", "restricted_read", "write", "high_risk")


def _served(*classes):
    return [op["name"] for op in OPS if op["cls"] in (classes or ALL)]


def test_listed_only_with_the_header(rpc):
    plain = tools(rpc("tools/list"))
    opened = tools(rpc("tools/list", headers=OPEN))
    original = {t.name for t in asyncio.run(create_mcp_server(Settings()).list_tools())}
    assert set(plain) == original  # without the header: exactly the tools there were before
    new = set(opened) - set(plain)
    assert new == set(_served()) and new
    assert {o["cls"] for o in OPS if o["name"] in new} == set(ALL)
    assert not any("confirm" in opened[n]["inputSchema"].get("properties", {}) for n in new)
    assert all(opened[n]["_meta"][explicit.MARK] is True for n in new)
    assert {n: opened[n] for n in plain} == plain
    assert set(tools(rpc("tools/list"))) == set(plain)


def test_a_new_tool_is_refused_without_the_header(rpc):
    op = next(o for o in OPS if o["cls"] == "read" and not any(p["req"] for p in o["params"]))
    refused = rpc("tools/call", {"name": op["name"], "arguments": {}})
    assert refused["isError"] and "Unknown tool" in refused["content"][0]["text"]
    assert not rpc.sent  # nothing went to the vendor


def test_a_new_tool_runs_with_the_header(rpc):
    op = next(o for o in OPS if o["cls"] == "read" and not any(p["req"] for p in o["params"]))
    result = rpc("tools/call", {"name": op["name"], "arguments": {}}, OPEN)
    assert not result.get("isError"), result
    assert len(rpc.sent) == 1


@pytest.mark.parametrize("cls", ["read", "restricted_read", "write", "high_risk"])
def test_every_class_is_refused_without_the_header_and_runs_with_it(rpc, cls):
    names = _served(cls)
    assert names
    plain = set(tools(rpc("tools/list")))
    assert not set(names) & plain
    assert set(names) <= set(tools(rpc("tools/list", headers=OPEN)))
    for name in names[:15]:
        refused = rpc("tools/call", {"name": name, "arguments": {}})
        assert refused["isError"] and "Unknown tool" in refused["content"][0]["text"]
    assert not rpc.sent  # nothing went to the vendor


def test_a_change_tool_runs_with_the_header_alone(rpc):
    op = next(o for o in OPS if o["cls"] in ("write", "high_risk") and o["method"] == "DELETE"
              and all(p["loc"] == "path" for p in o["params"] if p["req"]) and not (o["body"] and o["body"]["req"]))
    args = {p["py"]: 1 for p in op["params"] if p["req"]}
    result = rpc("tools/call", {"name": op["name"], "arguments": args}, OPEN)
    assert len(rpc.sent) == 1 and rpc.sent[0].method == "DELETE", result


def test_production_entry_passes_the_gate(monkeypatch):
    seen = {}

    def fake(settings, **k):
        seen.update(k)
        raise SystemExit

    monkeypatch.setattr(entry, "create_mcp_server", fake)
    with pytest.raises(SystemExit):
        entry.main()
    assert seen["check_grant"] is explicit.opened
