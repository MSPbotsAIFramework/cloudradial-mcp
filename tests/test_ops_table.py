"""The OPS table against the official v2 spec: coverage, classes, wording, withheld fields. Offline."""
import json
import os
import re

import pytest

from cloudradial_mcp.tools import generated_notes as N
from cloudradial_mcp.tools import generated as GEN
from cloudradial_mcp.tools import generated_ops as G
from cloudradial_mcp.tools.generated_ops import OPS

SPEC_PATH = os.environ.get("CLOUDRADIAL_SPEC", "/work/in/allspecs/cloudradial-v2-patched.json")
pytestmark = pytest.mark.skipif(not os.path.exists(SPEC_PATH), reason="spec file not available")
SECRET_TOOLS = ("cloudradial_post_v2_action", "cloudradial_post_v2_action_id_rotate_secret")
METHODS = ("get", "post", "put", "patch", "delete")


@pytest.fixture(scope="module")
def spec():
    with open(SPEC_PATH) as f:
        return json.load(f)


def _spec_ops(spec):
    return {(m.upper(), p): d for p, v in spec["paths"].items() for m, d in v.items() if m in METHODS}


def _params(spec, p, d):
    out = {}
    for x in d.get("parameters", []) + spec["paths"][p].get("parameters", []):
        if "$ref" in x:
            x = spec["components"]["parameters"][x["$ref"].split("/")[-1]]
        out[(x["name"], x["in"])] = bool(x.get("required"))
    return out


def test_every_spec_operation_is_in_the_table_and_nothing_else(spec):
    sp, tb = _spec_ops(spec), {(o["method"], o["path"]): o for o in OPS}
    assert len(tb) == len(OPS), "duplicate method+path"
    # the only spec operations without a tool are the multipart uploads the client cannot send
    assert sorted(set(sp) - set(tb)) == sorted(N.UNSUPPORTED)
    assert all("multipart/form-data" in sp[k]["requestBody"]["content"] for k in N.UNSUPPORTED)
    assert sorted(set(tb) - set(sp)) == []
    assert len({o["name"] for o in OPS}) == len(OPS)


def test_params_and_body_match_the_spec(spec):
    sp = _spec_ops(spec)
    for o in OPS:
        d = sp[(o["method"], o["path"])]
        want = _params(spec, o["path"], d)
        got = {(p["wire"], p["loc"]): p["req"] for p in o["params"]}
        for k, req in want.items():
            if k == ("$expand", "query"):  # deliberately not offered (see generated_review)
                continue
            assert got.get(k) == req, (o["name"], k)
        assert set(got) <= set(want), (o["name"], set(got) - set(want))
        rb = d.get("requestBody")
        assert bool(rb) == bool(o["body"]), o["name"]
        if rb:
            ct = next(iter(rb["content"]))
            kind = "multipart" if ct.startswith("multipart/") else "json"
            assert o["body"]["kind"] == kind, o["name"]
            assert o["body"]["req"] == bool(rb.get("required")) or kind == "multipart", o["name"]


def test_classes(spec):
    assert {o["cls"] for o in OPS} <= {"read", "restricted_read", "write", "high_risk"}
    for o in OPS:
        if o["method"] == "DELETE":
            assert o["cls"] == "high_risk", o["name"]
        if o["cls"] in ("read", "restricted_read"):
            assert o["method"] == "GET", o["name"]
        if o["method"] in ("PUT", "PATCH", "POST", "DELETE"):
            assert o["cls"] in ("write", "high_risk"), o["name"]
        if o["method"] == "GET":
            assert o["cls"] in ("read", "restricted_read"), o["name"]
    # free-form content, personal data and secrets never sit in the plain read class
    plain = {o["path"] for o in OPS if o["cls"] == "read"}
    for frag in ("/user", "/audit", "/message", "/article", "/archiveitem", "/feedback", "/banner/", "/token", "/action"):
        assert not [p for p in plain if frag in p and not p.endswith("$count")], frag


def test_secret_tools():
    assert N.NEVER_SERVED == frozenset()
    assert not getattr(G, "NEVER_SERVED", ())
    by = {o["name"]: o for o in OPS}
    for n in SECRET_TOOLS:
        o = by[n]
        assert o["cls"] in ("restricted_read", "high_risk")
        assert GEN._summary(o).startswith("Returns a password / secret in plain text."), n
    # no other table entry claims to return one
    others = [o["name"] for o in OPS if o["name"] not in SECRET_TOOLS and "in plain text" in GEN._summary(o).split(". ")[0]]
    assert others == []
    assert set(N.SECRET_FIELDS) == set(SECRET_TOOLS) == set(GEN.SECRET_TOOLS)


def test_no_multipart_tool_is_registered():
    assert not [o["name"] for o in OPS if o["body"] and o["body"]["kind"] == "multipart"]


def test_no_confirm_anywhere():
    for o in OPS:
        blob = json.dumps([o["summary"], o["params"], o["body"], N.EFFECTS.get(o["name"], "")]).lower()
        assert "confirm" not in blob, o["name"]


def test_change_summaries_say_what_changes_and_deletes_say_recovery():
    for o in OPS:
        if o["cls"] in ("write", "high_risk"):
            assert len(o["summary"]) > 40, o["name"]
        if o["method"] == "DELETE":
            note = N.EFFECTS[o["name"]].lower()
            assert "undo" in note or "recover" in note, o["name"]


def test_restricted_reads_say_what_comes_back():
    for o in OPS:
        if o["cls"] == "restricted_read":
            note = N.EFFECTS[o["name"]]
            assert note.startswith(("Returns ", "Counts ")) and "Withheld" in note, o["name"]
            assert "sensitive business or personal data" not in note, f"no entity text for {o['path']}"


def test_list_tools_say_how_to_page():
    for o in OPS:
        ws = {p["wire"] for p in o["params"]}
        if o["method"] == "GET" and not o["path"].endswith("}") and not o["path"].endswith("$count"):
            note = N.EFFECTS.get(o["name"], "").lower()
            if ws & {"$top", "page[size]"}:
                continue  # wording fixed by generated_review
            assert "paging" in note or "not paged" in note, o["name"]


def test_untested_flag_stays_on():
    assert G.UNTESTED is True


WITHHELD = ["password", "adminPassword", "signingSecret", "hasSigningSecret", "viewToken", "apiKey", "privateKey", "updateKey",
            "articleUpdateKey", "inboundAddressKey", "supportPin", "support_pin", "email", "userEmail", "phone", "costPerUser",
            "unitPrice", "hourlyRate", "customFields", "customProperty", "portalLogoUrl", "slackWebhook", "flowPartnerWebhook",
            "traits", "traitsJson", "lastIp", "ipAddress", "macAddress", "screenConnectId", "responseExcerpt", "notes", "body", "html",
            "script", "output", "streetAddress"]
KEPT = ["name", "id", "companyId", "title", "status", "createdAt", "slackWebhookConfigured", "psaKey", "keywords", "value", "data",
        "description", "recipients", "pageSize"]


@pytest.mark.parametrize("name", WITHHELD)
def test_pattern_withholds(name):
    pat = re.compile(G.DROP_PATTERN, re.IGNORECASE)
    camel = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()
    assert any(pat.search(x) for x in (name, name.lower(), camel, camel.replace("_", ""))), name


@pytest.mark.parametrize("name", KEPT)
def test_pattern_keeps_plain_fields(name):
    assert not re.compile(G.DROP_PATTERN, re.IGNORECASE).search(name.lower()), name


def test_every_spec_property_with_a_secret_word_is_withheld(spec):
    """Any response/request property whose name says password, secret, token, credential or key is covered."""
    pat = re.compile(G.DROP_PATTERN, re.IGNORECASE)
    names = set()

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "properties" and isinstance(v, dict):
                    names.update(v)
                walk(v)
        elif isinstance(o, list):
            for x in o:
                walk(x)

    walk(spec["components"])
    word = re.compile(r"password|secret|token|credential|apikey|api_key|privatekey|signature|pin$", re.IGNORECASE)
    for n in names:
        if word.search(n):
            camel = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", n).lower()
            assert any(pat.search(x) for x in (n, n.lower(), camel, camel.replace("_", ""))), n
