"""Review of the spec-generated reads: what is registered, what is withheld, and how the shipped list looks."""
import json
import re

import httpx
import pytest
from starlette.testclient import TestClient

from cloudradial_mcp.__main__ import _build_http_app
from cloudradial_mcp.config import Settings
from cloudradial_mcp.server import create_mcp_server
from cloudradial_mcp.tools import explicit, generated as G
from cloudradial_mcp.tools.generated_ops import EXCLUDED, OPS as _ALL_OPS

OPS = [o for o in _ALL_OPS if o["name"] not in EXCLUDED]

OPEN = {explicit.HEADER: "1"}
CREDS = {"X-CloudRadial-Public-Key": "pub", "X-CloudRadial-Private-Key": "priv"}
BY = {o["name"]: o for o in OPS}
READS = [o for o in OPS if o["cls"] == "read"]
SERVED = [o for o in OPS if o["cls"] in G.SERVED]


@pytest.fixture
def rpc(monkeypatch):
    sent, reply = [], {"json": {"data": []}}

    async def send(client, request, **kw):
        sent.append(request)
        return httpx.Response(200, json=reply["json"], request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    settings = Settings()
    app = _build_http_app(create_mcp_server(settings, check_grant=explicit.opened), settings)
    with TestClient(app) as client:

        def call(method, params=None, headers=None):
            r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                            headers={"Accept": "application/json, text/event-stream", **CREDS, **(headers or {})})
            assert r.status_code == 200, r.text
            if r.headers["content-type"].startswith("text/event-stream"):
                data = [x[6:] for x in r.text.splitlines() if x.startswith("data: ")]
                return json.loads(data[-1])["result"]
            return r.json()["result"]

        call.sent, call.reply = sent, reply
        yield call


def _text(result):
    return result["content"][0]["text"]


def test_only_plain_reads_are_listed_and_counted():
    assert READS
    names = {o["name"] for o in READS}
    for gone in ("cloudradial_get_v2_archiveitem_archive_id_item_id", "cloudradial_get_v2_assessment_id",
                 "cloudradial_v2_odata_assessment_question", "cloudradial_get_v2_dashboard_id",
                 "cloudradial_v2_odata_feedback", "cloudradial_get_v2_feedback_id", "cloudradial_v2_odata_articlefeedback",
                 "cloudradial_v2_odata_company_count", "cloudradial_v2_odata_endpoint_count", "cloudradial_v2_odata_product_count"):
        assert gone not in names or BY[gone]["cls"] != "read"


def test_listed_tools_with_the_header_are_exactly_the_served_classes(rpc):
    listed = {t["name"]: t for t in rpc("tools/list", headers=OPEN)["tools"]}
    plain = {t["name"] for t in rpc("tools/list")["tools"]}
    new = set(listed) - plain
    assert new == {o["name"] for o in SERVED}
    assert {BY[n]["cls"] for n in new} == {"read", "restricted_read", "write", "high_risk"}
    assert all(listed[n]["_meta"][explicit.MARK] is True for n in new)


def test_no_header_answers_like_an_unknown_tool(rpc):
    for name in ("cloudradial_v2_odata_banner", "cloudradial_v2_odata_feedback", "cloudradial_delete_everything"):
        out = rpc("tools/call", {"name": name, "arguments": {}})
        assert out["isError"] and _text(out) == f"Unknown tool: {name}"
    assert not rpc.sent


def test_header_value_must_be_exactly_one(rpc):
    out = rpc("tools/call", {"name": "cloudradial_v2_odata_banner", "arguments": {}}, {explicit.HEADER: "true"})
    assert out["isError"] and "Unknown tool" in _text(out)
    assert explicit.HEADER not in {"authorization"} and not rpc.sent


def test_every_shipped_tool_is_marked_untested_and_off(rpc):
    listed = rpc("tools/list", headers=OPEN)["tools"]
    new = [t for t in listed if t["name"] in BY]
    assert new
    for t in new:
        assert "[not yet tested with a live account]" in t["description"]
        assert t["_meta"]["requiresExplicitGrant"] is True


def test_shipped_list_with_header_is_under_1_mb(rpc):
    raw = json.dumps(rpc("tools/list", headers=OPEN), ensure_ascii=False).encode()
    assert len(raw) < 1_000_000, len(raw)


@pytest.mark.parametrize("key", [
    "portalLogoUrl", "downloadLink", "inboundEmailAddress", "emailAddress", "phoneNumber", "userName", "customFieldName",
    "unitCost", "pricing", "hourlyRate", "budget", "Body", "html", "comment", "token", "password", "externalLink",
])
def test_withheld_keys_never_come_back(key):
    out = json.loads(G.render({"data": {"id": 1, key: "x", "nested": [{key: "y", "name": "n"}]}}))
    assert out == {"data": {"id": 1, "nested": [{"name": "n"}]}}


@pytest.mark.parametrize("key", ["companyId", "name", "title", "contentType", "cost_centre", "exchange_rate", "isMessageDigestEnabled", "dateUploaded"])
def test_ordinary_keys_stay(key):
    assert key in json.loads(G.render({key: 1}))


def test_name_value_pair_of_a_custom_field_is_hidden():
    out = json.loads(G.render({"items": [{"name": "Custom Field 1", "value": "secret"}, {"name": "Region", "value": "EU"}]}))
    assert out == {"items": [{"name": "Custom Field 1"}, {"name": "Region", "value": "EU"}]}  # the value is never returned


QUERY_TOOL = "cloudradial_v2_odata_banner"


@pytest.mark.parametrize("param,value", [
    ("filter", "contains(customFieldName, 'x')"), ("filter", "unitCost gt 5"), ("filter", "pricing eq null"),
    ("orderby", "Comment desc"), ("select", "id,downloadLink"), ("filter", "inbound_email_address eq 'a'"),
])
def test_filter_sort_select_expand_cannot_name_a_withheld_field(rpc, param, value):
    out = rpc("tools/call", {"name": QUERY_TOOL, "arguments": {param: value}}, OPEN)
    assert "not available" in _text(out) and "invalid_argument" in _text(out)
    assert not rpc.sent


@pytest.mark.parametrize("value", [
    "userPrincipalName eq 'a'", "contains(upn, 'a')", "pwd eq 'x'", "E-mail eq 'a'", "e_mail eq 'a'", "bodyHtml ne null",
    "commandLine eq 'x'", "scriptOutput eq 'x'", "stdout eq 'x'", "authorization eq 'x'", "uriParams eq 'x'",
])
def test_guard_uses_the_same_normalisation_as_the_response_filter(rpc, value):
    out = rpc("tools/call", {"name": QUERY_TOOL, "arguments": {"filter": value}}, OPEN)
    assert "not available" in _text(out)
    assert not rpc.sent


def test_expand_is_not_offered_on_registered_reads(rpc):
    for o in OPS:
        assert all(p["wire"] != "$expand" for p in o["params"])
    tool = next(t for t in rpc("tools/list", headers=OPEN)["tools"] if t["name"] == QUERY_TOOL)
    assert "expand" not in tool["inputSchema"]["properties"]
    out = rpc("tools/call", {"name": QUERY_TOOL, "arguments": {"expand": "archiveItems"}}, OPEN)
    assert all("expand" not in str(r.url).lower() for r in rpc.sent)  # an unknown argument is never forwarded


@pytest.mark.parametrize("key", [
    "automationParams", "uriParams", "userPrincipalName", "upn", "htmlContent", "messageBody", "bodyHtml", "commentText",
    "commandLine", "scriptOutput", "stdout", "output", "pwd", "authorization", "bearer", "user_principal_name",
    "automation_params", "html_content", "command_line", "Authorization",
])
def test_more_withheld_keys_every_shape(key):
    data = {"id": 1, key: "x", "n": [{key: "y", "name": "k"}], "pair": [{"name": key, "value": "v", "id": 2}]}
    out = json.loads(G.render(data))
    assert out == {"id": 1, "n": [{"name": "k"}], "pair": [{"name": key, "id": 2}]}


@pytest.mark.parametrize("key", ["groupName", "input", "title", "cost_centre", "currency", "taxRate", "exchange_rate", "userId", "companyId"])
def test_keep_list(key):
    assert key in json.loads(G.render({key: 1}))


@pytest.mark.parametrize("name", [QUERY_TOOL, "cloudradial_get_compatibility_flexible_asset_types"])
def test_page_size_above_50_is_refused_before_any_request(rpc, name):
    wire = "top" if name == QUERY_TOOL else "page_size"
    for bad in (51, 200, 0, -1):
        out = rpc("tools/call", {"name": name, "arguments": {wire: bad}}, OPEN)
        assert "invalid_argument" in _text(out) and "50" in _text(out)
    assert not rpc.sent
    out = rpc("tools/call", {"name": name, "arguments": {wire: 50}}, OPEN)
    assert len(rpc.sent) == 1


def test_page_size_is_a_capped_integer_in_the_schema(rpc):
    tools = {t["name"]: t for t in rpc("tools/list", headers=OPEN)["tools"]}
    props = tools["cloudradial_get_compatibility_flexible_asset_types"]["inputSchema"]["properties"]
    assert props["page_size"]["anyOf"][0]["type"] == "integer"
    assert "50" in json.dumps(props["page_size"])
    for t in tools.values():
        assert "nextLink" not in t["description"] and "at most 200" not in t["description"] and "200 per page" not in t["description"]


def test_cut_by_item_count_says_how_to_continue(rpc):
    rpc.reply["json"] = {"value": [{"id": i} for i in range(80)]}
    out = json.loads(_text(rpc("tools/call", {"name": QUERY_TOOL, "arguments": {"skip": 100}}, OPEN)))
    assert out["truncated"] is True and len(out["value"]) == 50
    assert "$skip=150" in out["next"] and "$top" in out["next"]


def test_cut_by_size_says_how_to_continue(rpc):
    rpc.reply["json"] = {"value": [{"id": i, "title": "x" * 590, "a": "y" * 590, "b": "z" * 590} for i in range(50)]}
    out = json.loads(_text(rpc("tools/call", {"name": QUERY_TOOL, "arguments": {"top": 50}}, OPEN)))
    n = len(out["value"])
    assert 0 < n < 50 and out["truncated"] is True
    assert f"$skip={n}" in out["next"]


def test_page_number_style_hint(rpc):
    rpc.reply["json"] = {"data": [{"id": i, "attributes": {"name": "x" * 590, "a": "y" * 590, "b": "z" * 590}} for i in range(50)]}
    out = json.loads(_text(rpc("tools/call", {"name": "cloudradial_get_compatibility_flexible_asset_types",
                                              "arguments": {"page_size": 50, "page_number": 2}}, OPEN)))
    assert out["truncated"] is True and "page[size]=" in out["next"] and "page[number]=" in out["next"]


def test_a_literal_may_contain_any_text_and_ordinary_fields_pass(rpc):
    out = rpc("tools/call", {"name": QUERY_TOOL, "arguments": {"filter": "contains(title, 'password reset') and showOnLogin eq true", "orderby": "title desc"}}, OPEN)
    assert not out.get("isError"), out
    assert len(rpc.sent) == 1


def test_count_tools_obey_the_same_guard(rpc):
    counts = [o["name"] for o in READS if o["path"].endswith("/$count")]
    assert counts
    for name in counts:
        out = rpc("tools/call", {"name": name, "arguments": {"filter": "unitCost gt 1"}}, OPEN)
        assert "not available" in _text(out)
    assert not rpc.sent


def test_response_is_trimmed_through_the_tool(rpc):
    rpc.reply["json"] = {"value": [{"id": 1, "title": "t", "link": "http://x", "bannerText": "hi", "customFieldName": "z"}]}
    out = rpc("tools/call", {"name": QUERY_TOOL, "arguments": {}}, OPEN)
    assert json.loads(_text(out)) == {"value": [{"id": 1, "title": "t", "bannerText": "hi"}]}


def test_restricted_reads_and_changes_need_the_header_and_have_no_confirm(rpc):
    names = [o["name"] for o in OPS if o["cls"] in ("restricted_read", "write", "high_risk")]
    assert names
    plain = {t["name"] for t in rpc("tools/list")["tools"]}
    listed = {t["name"]: t for t in rpc("tools/list", headers=OPEN)["tools"]}
    assert not set(names) & plain and set(names) <= set(listed)
    assert all("confirm" not in listed[n]["inputSchema"].get("properties", {}) for n in names)
    for name in names[:10]:
        out = rpc("tools/call", {"name": name, "arguments": {}})
        assert out["isError"] and _text(out) == f"Unknown tool: {name}"
    assert not rpc.sent


def test_change_tools_say_nothing_about_paging_and_keep_their_params():
    for o in OPS:
        if o["cls"] in ("write", "high_risk"):
            assert "nextLink" not in o["summary"] and "at most 50 rows" not in o["summary"]
            assert all(p["wire"] != "$expand" for p in o["params"])


@pytest.mark.parametrize("key", [
    "e-mail", "user-name", "api-key", "private-key", "custom-fields", "custom-field-1", "message-body", "html-content",
    "command-line", "automation-params", "uri-params", "user-principal-name", "request-body", "connection-string",
    "published-id", "report-access", "hourly-rate", "billing-rate", "logged-on-user", "body-html", "comment-text",
    "text-value", "accessKey", "licenseKey", "sasKey", "encryptionKey", "scriptText", "scriptBody", "cmdLine",
    "connString", "bodyText", "logonUser", "internalNote", "adminNote", "memo", "remarks",
])
def test_hyphen_and_camel_forms_never_come_back(key):
    out = json.loads(G.render({"data": {"id": 1, key: "x", "nested": [{key: "y", "name": "n"}]}}))
    assert out == {"data": {"id": 1, "nested": [{"name": "n"}]}}


@pytest.mark.parametrize("key", ["cost-centre", "cost_centre", "exchange-rate", "exchange_rate", "tax-rate", "tax-rates", "taxRate", "currency"])
def test_hyphen_keep_list(key):
    assert key in json.loads(G.render({key: 1}))


def test_select_star_is_refused(rpc):
    out = rpc("tools/call", {"name": QUERY_TOOL, "arguments": {"select": "*"}}, OPEN)
    assert "invalid_argument" in _text(out)
    assert not rpc.sent


def test_count_tools_do_not_claim_paging():
    for o in READS:
        if o["path"].endswith("/$count"):
            assert "Supports" not in o["summary"] and "nextLink" not in o["summary"]


# ---- round 2: key styles, top-level keys of cut lists, name/value pairs, empty writes ----

TERMS = [
    "external link id", "external link", "custom field", "hourly rate", "user name", "request body", "command line",
    "message body", "billing rate", "internal notes", "connection string", "published id", "report access", "uri params",
    "automation params", "private key", "api key", "text value", "custom data", "custom column", "custom properties",
    "user principal name", "logs", "login name", "logon name", "overtime rate", "unit rate", "rate card", "markup",
    "stack trace", "request headers", "cookie",
]


def _styles(term):
    words = term.split()
    camel = words[0] + "".join(w.title() for w in words[1:])
    return {
        "snake": "_".join(words), "hyphen": "-".join(words), "space": term, "dot": ".".join(words), "camel": camel,
        "pascal": "".join(w.title() for w in words), "upper": "_".join(words).upper(), "title": term.title(),
    }


STYLE_CASES = [(t, s, k) for t in TERMS for s, k in _styles(t).items()]


@pytest.mark.parametrize("term,style,key", STYLE_CASES)
def test_every_style_is_withheld_top_level_nested_and_in_lists(term, style, key):
    out = json.loads(G.render({"id": 1, key: "x", "n": {key: "y", "ok": 1}, "l": [{key: "z", "name": "k"}]}))
    assert out == {"id": 1, "n": {"ok": 1}, "l": [{"name": "k"}]}


@pytest.mark.parametrize("term,style,key", STYLE_CASES)
def test_every_style_is_dropped_from_the_top_level_of_a_cut_list_reply(rpc, term, style, key):
    for shape in ({"value": [{"id": i} for i in range(80)]}, {"data": [{"id": i} for i in range(80)]}):
        rpc.reply["json"] = {**shape, key: "leak", "ok": 1}
        out = json.loads(_text(rpc("tools/call", {"name": QUERY_TOOL, "arguments": {}}, OPEN)))
        assert out["truncated"] is True and key not in out and out["ok"] == 1
        assert "leak" not in json.dumps(out)


def test_top_level_keys_of_a_cut_list_reply_are_filtered(rpc):
    rpc.reply["json"] = {
        "@odata.context": "https://x/$metadata", "@odata.nextLink": "https://x/next?skip=50", "email": "a@b.c", "apiKey": "k",
        "Phone": "1", "customFields": [1], "links": {"next": "https://x"}, "count": 80,
        "value": [{"id": i} for i in range(80)],
    }
    out = json.loads(_text(rpc("tools/call", {"name": QUERY_TOOL, "arguments": {}}, OPEN)))
    assert set(out) == {"count", "value", "truncated", "next"}
    rpc.reply["json"] = {"links": {"self": "https://x"}, "meta": {"total": 80}, "data": [{"id": i} for i in range(80)]}
    out = json.loads(_text(rpc("tools/call", {"name": QUERY_TOOL, "arguments": {}}, OPEN)))
    assert set(out) == {"meta", "data", "truncated", "next"}


@pytest.mark.parametrize("term,style,key", [c for c in STYLE_CASES if c[1] in ("snake", "space", "camel", "pascal")])
def test_pair_naming_a_withheld_term_loses_its_other_fields(term, style, key):
    pair = {"name": key, "value": "s", "displayValue": "s", "data": {"v": "s"}, "description": "s", "id": 7, "ownerId": 8}
    for data in ({"p": pair}, {"items": [pair, {"name": "Region", "value": "EU"}]}, {"value": [pair, {"name": "Region", "value": "EU"}]}):
        text = shape_text(data)
        assert '"s"' not in text and "displayValue" not in text
        assert f'"name":"{key}"' in text and '"id":7' in text and '"ownerId":8' in text
        if "Region" in text:
            assert '"value":"EU"' in text


def shape_text(data):
    from cloudradial_mcp.tools.generated_review import shape

    op = BY[QUERY_TOOL]
    return shape(op, {}, data)


@pytest.mark.parametrize("namekey", ["label", "key", "property", "propertyName", "title", "displayName", "type", "field", "setting", "parameter", "attribute", "fieldName"])
def test_pair_rule_covers_other_name_like_keys(namekey):
    text = shape_text({"items": [{namekey: "Hourly Rate", "val": "5", "text": "5", "id": 3}]})
    assert "5" not in text.replace('"id":3', "") and f'"{namekey}":"Hourly Rate"' in text


def test_ordinary_pairs_stay():
    text = shape_text({"items": [{"name": "Region", "value": "EU", "id": 1}, {"name": "Cost Centre", "value": "C1"}]})
    assert json.loads(text) == {"items": [{"name": "Region", "value": "EU", "id": 1}, {"name": "Cost Centre", "value": "C1"}]}


@pytest.mark.parametrize("key", ["Cost Centre", "cost centre", "costCentre", "Exchange Rate", "exchange-rate", "tax rate", "taxRate", "Currency", "name", "catalog", "Company Name", "login_count"])
def test_keep_list_every_style(key):
    assert key in json.loads(G.render({key: 1}))


@pytest.mark.parametrize("value", [
    "externalLinkId eq 1", "External Link Id eq 1", "external_link_id ne null", "Custom Field eq 'a'", "hourly rate gt 1",
    "loginName eq 'a'", "overtime_rate gt 1", "cookie ne null",
])
def test_guard_refuses_the_new_terms_and_spaced_forms(rpc, value):
    out = rpc("tools/call", {"name": QUERY_TOOL, "arguments": {"filter": value}}, OPEN)
    assert "not available" in _text(out)
    assert not rpc.sent


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH"])
@pytest.mark.parametrize("status", [200])
def test_empty_200_on_a_write_may_have_executed(monkeypatch, method, status):
    from cloudradial_mcp import api_client as api

    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(status)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(api, "_get_http_client", lambda: http)
    import asyncio

    client = api.CloudRadialClient("p", "q", "https://cr.test")
    with pytest.raises(api.CloudRadialError) as e:
        asyncio.run(client.request(method, "/api/beta/x"))
    err = json.loads(e.value.to_envelope())["error"]
    assert len(seen) == 1 and err["retryable"] is False and "may already" in err["message"] and "Check" in err["message"]


def test_empty_delete_204_and_filled_writes_stay_ok(monkeypatch):
    from cloudradial_mcp import api_client as api
    import asyncio

    replies = iter([httpx.Response(204), httpx.Response(200, json={"id": 1}), httpx.Response(204)])
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: next(replies)))
    monkeypatch.setattr(api, "_get_http_client", lambda: http)
    client = api.CloudRadialClient("p", "q", "https://cr.test")
    assert asyncio.run(client.request("DELETE", "/x")) is None
    assert asyncio.run(client.request("POST", "/x")) == {"id": 1}


@pytest.mark.parametrize("key", ["urls", "urlPath", "logoURL2", "ExternalUrls", "uris", "uri_list", "profileLinks", "linkType", "ssoKey", "sso_key", "SSO-Key"])
def test_link_variants_and_sso_key_never_come_back(key):
    from cloudradial_mcp.tools import generated_review as R

    out = json.loads(R.shape({"params": []}, {}, {"id": 1, key: "x", "nested": [{key: "y", "name": "n"}]}))
    assert out == {"id": 1, "nested": [{"name": "n"}]}


@pytest.mark.parametrize("key", ["curly", "urinary", "linked", "security", "currency"])
def test_words_that_only_contain_a_link_stem_stay(key):
    assert key in json.loads(G.render({key: 1}))


@pytest.mark.parametrize("key", ["costcenterPassword", "cost_centre_token", "exchangeRateSecret", "taxRateEmail", "costCenterUnitCost"])
def test_keep_list_applies_to_exact_names_only(key):
    assert key not in json.loads(G.render({key: 1}))


@pytest.mark.parametrize("value", ["ssoKey eq 'a'", "sso_key ne null", "urlPath eq 'a'", "logoURL2 eq 'a'", "costcenterPassword eq 'a'"])
def test_guard_refuses_the_new_names(rpc, value):
    out = rpc("tools/call", {"name": QUERY_TOOL, "arguments": {"filter": value}}, OPEN)
    assert "not available" in _text(out)
    assert not rpc.sent


@pytest.mark.parametrize("value", ["pass​word eq 'a'", "pass‌word eq 'a'", "﻿password eq 'a'", "to‍ken eq 'a'"])
def test_guard_ignores_zero_width_characters(rpc, value):
    out = rpc("tools/call", {"name": QUERY_TOOL, "arguments": {"filter": value}}, OPEN)
    assert "not available" in _text(out)
    assert not rpc.sent


def test_zero_width_characters_do_not_hide_a_key_in_a_reply():
    from cloudradial_mcp.tools import generated_review as R

    op = {"params": []}
    data = {"data": [{"id": 1, "pass​word": "x", "api﻿Key": "y", "name": "n", "n": [{"to‍ken": "z", "ok": 1}]}], "to​ken": "t"}
    out = json.loads(R.shape(op, {}, data))
    assert out == {"data": [{"id": 1, "name": "n", "n": [{"ok": 1}]}]}


def test_page_number_hint_points_past_the_rows_already_shown():
    from cloudradial_mcp.tools import generated_review as R

    op = {"params": [{"wire": "page[size]", "py": "page_size"}, {"wire": "page[number]", "py": "page_number"}]}
    hint = R._hint(op, {"page_size": 50, "page_number": 1}, 25, 50, None)
    assert "page[size]=25" in hint and "page[number]=2" in hint
    hint = R._hint(op, {"page_size": 50, "page_number": 3}, 25, 50, None)
    assert "page[size]=25" in hint and "page[number]=6" in hint


def _op(name):
    from cloudradial_mcp.tools.generated_ops import OPS
    return next(o for o in OPS if o["name"] == name)


@pytest.mark.asyncio
async def test_secret_tool_keeps_secret_through_shape_and_guard():
    from cloudradial_mcp.server import _query_guard
    from cloudradial_mcp.tools import generated as G
    from cloudradial_mcp.tools.generated_review import shape

    secret = "whsec_" + "Z9" * 500

    class Fake:
        async def request(self, *a, **k):
            return {"id": 7, "signingSecret": secret}

    for name in G.SECRET_TOOLS:
        op = _op(name)
        kw = {p["py"]: 1 for p in op["params"] if p["req"]}
        if op["body"] and op["body"]["req"]:
            kw["body"] = {}
        out = await G._build_fn(op, lambda: Fake(), lambda n: True, _query_guard, shape)(**kw)
        assert json.loads(out)["signingSecret"] == secret


@pytest.mark.asyncio
@pytest.mark.parametrize("name,param", [
    ("cloudradial_get_v2_audit_event", "identity"),
    ("cloudradial_get_v2_audit_session", "identity"),
    ("cloudradial_get_v2_signalmessage_signal_message_id_recipient", "search"),
    ("cloudradial_get_v2_signalmessage_signal_message_id_recipient", "order"),
])
async def test_value_matching_params_cannot_reach_withheld_fields(name, param):
    from cloudradial_mcp.server import _query_guard

    op = _op(name)
    py = next(p["py"] for p in op["params"] if p["wire"] == param)
    out = await _query_guard(op, {py: "email"}, None)
    assert out and "invalid_argument" in out


@pytest.mark.parametrize("name,kw,expect", [
    ("cloudradial_get_v2_audit_event", {}, "page="),
    ("cloudradial_get_v2_signalmessage_signal_message_id_recipient", {}, "skip="),
])
def test_truncation_hint_matches_the_paging_style(name, kw, expect):
    from cloudradial_mcp.tools.generated_review import shape

    op = _op(name)
    out = shape(op, kw, [{"id": i} for i in range(120)])
    assert expect in json.loads(out)["next"]


def test_endpoint_tools_with_the_os_product_key_are_not_registered(rpc):
    gone = {"cloudradial_v2_odata_endpoint", "cloudradial_get_v2_endpoint_serial_number",
            "cloudradial_get_v2_endpoint_machine_name_manufacturer", "cloudradial_get_v2_endpoint_id_endpoint_id"}
    assert gone <= set(G.EXCLUDED)
    assert not gone & {t["name"] for t in rpc("tools/list", headers=OPEN)["tools"]}
    out = rpc("tools/call", {"name": "cloudradial_v2_odata_endpoint", "arguments": {}}, headers=OPEN)
    assert out["isError"] and not rpc.sent


def test_product_key_is_withheld_and_cannot_be_filtered_on():
    assert G.DROP_PATTERN.search("productKey") and G.DROP_PATTERN.search("product_key")
    assert not G.DROP_PATTERN.search("productVersion")
