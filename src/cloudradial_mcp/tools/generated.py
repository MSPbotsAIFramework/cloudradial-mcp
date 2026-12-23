"""Registrar for spec-generated tools (see generated_ops.py). Common template: every vendor copy is identical.

Every generated tool, whatever its class (read, restricted_read, write, high_risk), is shipped switched off: it carries
_meta.requiresExplicitGrant=true and is listed and run only for requests that ask for it (explicit.py); for anyone else
it does not exist. Without a check_grant callable none is registered at all.
Tools in SECRET_TOOLS return a password, key or token in plain text: only they skip the withholding rules and the per-string length cap, and their description says so.
A change tool has no confirm parameter: it is sent once, never retried, redirects are not followed, and its outcome is
reported as it is known: not carried out (429), refused with the vendor's reason (other 4xx), or unknown (anything else).
Vendor specifics live behind hooks: guard, shape, EXTRA_PARAM and the optional names in generated_ops.py or
generated_notes.py (see _hook). Responses are trimmed.
"""
import inspect
import json
import re
from typing import Annotated, Any, Literal
from urllib.parse import quote, unquote

import httpx
from mcp.types import ToolAnnotations
from pydantic import Field

from . import explicit
from . import generated_ops as _gops
from .generated_ops import OPS

try:  # optional vendor module with per-tool wording and flags
    from . import generated_notes as _notes
except ImportError:
    _notes = None


def _hook(name: str, default: Any = None) -> Any:
    """Optional vendor setting: generated_ops.py first, then generated_notes.py."""
    if hasattr(_gops, name):
        return getattr(_gops, name)
    return getattr(_notes, name, default) if _notes is not None else default


# optional vendor-wide extra parameter on every tool, e.g. {"name": "organization_id", "kwarg": "organization_id", "desc": "..."};
# passed to client.request(<kwarg>=value) when set.
EXTRA_PARAM = _hook("EXTRA_PARAM")
# optional: response keys never returned (exact names, and a pattern that also covers the value of a {name, value} pair,
# the way custom fields come back), and the tools no live account has called yet (True for all, or a set of names)
DROP_FIELDS = frozenset(k.lower() for k in _hook("DROP_FIELDS", ()))
DROP_PATTERN = re.compile(_hook("DROP_PATTERN") or r"(?!)", re.IGNORECASE)
_PAIR_NAMES = ("name", "label", "fieldname", "field_name")
_PAIR_VALUES = frozenset(("value", "display", "old_value", "new_value"))
UNTESTED = _hook("UNTESTED", False)
# Classes whose tools carry the untested note even when UNTESTED is off (no live account has run a change or restricted read)
NOT_LIVE = tuple(_hook("NOT_LIVE", ("restricted_read", "write", "high_risk")))
# optional: kinds of JSON:API records never returned (singular, lower case), however the call brought them along
DROP_TYPES = frozenset(_hook("DROP_TYPES", ()))
# optional: DROP_FIELDS / DROP_PATTERN / DROP_TYPES apply only to restricted_read, write and high_risk tools (plain reads are left as the vendor sends them)
DROP_STRICT_ONLY = bool(_hook("DROP_STRICT_ONLY", False))
# optional: (flag, value) keys: a record with flag true keeps its value hidden, e.g. ("masked", "value")
MASKED = _hook("MASKED")
# optional: answers shaped {"columns": [...], "values"|"rows": [[...]]} lose withheld columns by position
COLUMNAR = bool(_hook("COLUMNAR", False))
# optional: keys whose long string value is a file body; restricted_read answers say it is not returned instead of cutting it
FILE_BODY_KEYS = frozenset(k.lower() for k in _hook("FILE_BODY_KEYS", ()))
FILE_BODY_NOTE = "[omitted: {n} characters of file content; this tool does not return file bodies]"
# optional: (size parameter, page parameter) pairs used to say how to get the rest of a cut answer
PAGING_PARAMS = tuple(_hook("PAGING_PARAMS", (("max", "page"), ("size", "page"), ("page_size", "page_number"), ("limit", "page"), ("limit", "offset"))))
# optional: tools that are never registered because the vendor does not support them (name -> reason)
EXCLUDED = dict(_hook("EXCLUDED", {}))
# optional: change tools whose success answer must carry the id of the record (under ACK_KEY)
ACK_ID = frozenset(_hook("ACK_ID", ()))
ACK_KEY = _hook("ACK_KEY", "itemId")
# optional: what a tool does and whether it can be undone, shown in its description (name -> text); NOTES is the older name
EFFECTS = {**dict(_hook("NOTES", {}) or {}), **dict(_hook("EFFECTS", {}) or {})}
# optional: annotation corrections for change tools (names): additive POSTs, PUT/PATCH-like overwrites, calls that are not idempotent
ADDITIVE = frozenset(_hook("ADDITIVE", ()))
OVERWRITES = frozenset(_hook("OVERWRITES", ()))
NOT_IDEMPOTENT = frozenset(_hook("NOT_IDEMPOTENT", ()))
# optional: extra keyword arguments for client.request() on change tools / on read tools that use POST
# (e.g. {"strict_write": True}, {"empty_200_unknown": True}, {"read_only": True}); only for clients that accept them
WRITE_KWARGS = dict(_hook("WRITE_KWARGS", {}))
READ_POST_KWARGS = dict(_hook("READ_POST_KWARGS", {}))
# optional: True when the client reports a real 204 as a non-empty answer, so an empty answer to a change confirms nothing
EMPTY_WRITE_UNKNOWN = bool(_hook("EMPTY_WRITE_UNKNOWN", True))
# optional callables: describe(op) replaces the summary of change tools; param_desc(op, p) replaces a parameter description there
_describe = _hook("describe")
_param_desc = _hook("param_desc")

# Classes that are registered at all. Each registered tool still needs the explicit-grant header (explicit.py).
SERVED = ("read", "restricted_read", "write", "high_risk")
CHANGING = ("write", "high_risk")
# Tools whose answer is a password, key or token in plain text (restricted_read or high_risk, off by default like the rest)
SECRET_TOOLS = frozenset(_hook("SECRET_TOOLS", ()))
SECRET_NOTE = "Returns a password / secret in plain text."
NEVER_SERVED = frozenset(getattr(_gops, "NEVER_SERVED", ())) | frozenset(getattr(_notes, "NEVER_SERVED", ()) if _notes is not None else ())

UNKNOWN = ("Result unknown: the change may already have been carried out. "
           "Check in the vendor system first; do not run it again before that.")
NOT_RUN = "Not carried out: the vendor is rate limiting (HTTP 429). Nothing was changed. Wait a moment, then it can be sent again."

MAX_CHARS = 24000
MAX_ITEMS = 50
MAX_STR = 600
_PY = {"string": str, "integer": int, "number": float, "boolean": bool, "object": dict[str, Any]}


def error_envelope(code: str, message: str, retryable: bool = False, status: int | None = None) -> str:
    err = {"code": code, "message": message[:400], "retryable": retryable}
    if status is not None:
        err["http_status"] = status
    return json.dumps({"error": err}, ensure_ascii=False)


_FREE_TEXT = re.compile(r"^(name|title|description|notes?|content|body|summary|subject|label|text|value|display)$|^(?!.*(type|kind|class|category|resource|asset|item)).*name$")
_COUNT = re.compile(r"count|total", re.IGNORECASE)
_KIND_KEYS = frozenset(("kind", "field_kind", "field_type", "fieldtype"))


def _norm(v: str) -> str:
    return re.sub(r"[\s_-]+", "", re.split(r"::|/", v.strip().rstrip("/"))[-1]).lower()


def _is_kind(v: Any) -> bool:
    """True when a value names a withheld kind: any case, singular or plural, spaces, hyphens or underscores."""
    n = _norm(v) if isinstance(v, str) else ""
    return bool(n) and n.removesuffix("s") in DROP_TYPES


def _held(o: Any, refs: frozenset = frozenset(), strict: bool = True) -> bool:
    """A record of a withheld kind (whatever key says so), or a link that names one."""
    if not strict or not DROP_TYPES or not isinstance(o, dict):
        return False
    attrs = o.get("attributes")
    if _norm(str(o.get("type") or "")).removesuffix("s") == "flexibleassetfield":  # a field definition, not an entry
        return False
    rels = o.get("relationships") if _norm(str(o.get("type") or "")).startswith("relateditem") else None
    for rel in rels.values() if isinstance(rels, dict) else ():
        t = rel.get("data") if isinstance(rel, dict) else None
        if isinstance(t, dict) and _is_kind(t.get("type")):
            return True
    if refs and "attributes" not in o and (str(o.get("type")).lower(), str(o.get("id"))) in refs:
        return True
    for d in (o, attrs):
        if isinstance(d, dict):
            for k, v in d.items():
                if _FREE_TEXT.match(re.sub(r"[\s-]+", "_", str(k)).lower()):
                    continue
                if _is_kind(v) or (isinstance(v, list) and any(_is_kind(x) for x in v)):
                    return True
                if isinstance(v, dict) and k != "attributes" and any(_is_kind(x) for x in v.values()):
                    return True
    return False


def _refs(o: Any, out: set) -> set:
    """(type, id) of every record of a withheld kind found anywhere, so references to it can go as well."""
    if isinstance(o, dict):
        if _held(o) and o.get("id") is not None and isinstance(o.get("type"), str):
            out.add((o["type"].lower(), str(o["id"])))
        for v in o.values():
            _refs(v, out)
    elif isinstance(o, list):
        for v in o:
            _refs(v, out)
    return out


# Custom asset fields come back as {name: value} without the field type, so a secret is recognised by its name.
_SECRET_WORDS = frozenset(("pw", "pwd", "pass", "passwd", "passcode", "passphrase", "pin", "psk", "secret", "secrets", "token",
                           "credential", "credentials", "cred", "creds", "otp", "totp", "mfa"))
_KEY_PREFIX = frozenset(("ssh", "access", "wifi", "wpa", "wep", "wlan", "api", "private", "secret", "auth", "vpn", "license", "licence",
                         "master", "shared", "signing", "recovery", "encryption", "security", "session", "activation", "product", "bitlocker"))
_NOT_SECRET_KEY = frozenset(("primary", "foreign", "sort", "hot", "short", "shortcut", "partition", "composite", "natural"))
_COMPACT = re.compile(r"(pw|pwd|passwd|psk)$|^(admin|user|device|sim|card|door|alarm|root)pin$|^(" + "|".join(sorted(_KEY_PREFIX)) + r")key$|snmpcommunity|passkey$|communitystring")


def _secret_name(key: str) -> bool:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key)
    words = [w for w in re.split(r"[^a-z0-9]+", spaced.lower()) if w]
    if any(w in _SECRET_WORDS and not (w == "pin" and words[-1] in ("location", "count", "locations")) for w in words):
        return True
    if "community" in words and ("snmp" in words or len(words) == 1):
        return True
    if any(a in _KEY_PREFIX and b in ("key", "keys") for a, b in zip(words, words[1:])):
        return True
    if words and words[-1] in ("key", "keys") and (len(words) == 1 or not set(words[:-1]) & _NOT_SECRET_KEY):
        return True
    if words and words[-1] in ("file", "pair") and "key" in words[:-1] or words[:1] in (["keyfile"], ["keypair"]):
        return True
    joined = "".join(words)
    if re.search(r"basewage|nationalid|passport|driver(s)?licen[sc]e", joined) or "wage" in words or "wages" in words:
        return True
    if "combination" in words or "bearer" in words or ("snmp" in words and any(w.startswith(("v3", "auth", "priv")) or w in ("auth", "priv") for w in words)):
        return True
    if words and words[-1] in ("code", "codes") and set(words[:-1]) & {"security", "door", "alarm", "lockbox", "safe", "gate", "entry", "access", "unlock"}:
        return True
    if words and words[-1] in ("code", "codes") and words[0] in ("recovery", "backup", "2fa", "pairing", "unlock", "puk"):
        return True
    if "puk" in words or "community" in words and words[-1] in ("string", "name"):
        return True
    return len(words) == 1 and bool(_COMPACT.search(words[0]))


def _more_hint(params: frozenset = frozenset()) -> str:
    """How to get the rest of a cut answer, naming only parameters the tool has."""
    for size, page in PAGING_PARAMS:
        if {size, page} <= params:
            return f"ask for {size}=50 or less and use {page} to read the next ones"
    return "narrow the query to see them; this tool has no paging parameter"


def _withheld_name(name: Any) -> bool:
    n = str(name.get("name") if isinstance(name, dict) else name).strip("`").lower()
    return n in DROP_FIELDS or n.rsplit(".", 1)[-1] in DROP_FIELDS


def _strip_columnar(o: dict) -> dict:
    cols = o.get("columns")
    if not COLUMNAR or not isinstance(cols, list):
        return o
    keep = [i for i, c in enumerate(cols) if not _withheld_name(c)]
    if len(keep) == len(cols):
        return o
    out = dict(o)
    out["columns"] = [cols[i] for i in keep]
    for k in ("values", "rows"):
        rows = o.get(k)
        if isinstance(rows, list):
            out[k] = [[r[i] for i in keep if i < len(r)] if isinstance(r, (list, tuple)) else r for r in rows]
    return out


def slim(o: Any, depth: int = 0, refs: frozenset = frozenset(), traits: bool = False, strict: bool = True, hint: str | None = None, cap: bool = True) -> Any:
    """Drop DROP_FIELDS and empty values, cap long strings and lists so responses stay small.

    cap=False (SECRET_TOOLS) keeps long strings whole; the total size limit in render() still applies and says so.
    strict=False (plain reads when DROP_STRICT_ONLY is set) skips the withholding rules and only trims.
    """
    if _held(o, refs, strict):
        return None
    if isinstance(o, dict):
        out = {}
        if strict:
            o = _strip_columnar(o)
        lost = strict and "data" in o and (_held(o["data"], refs) or (isinstance(o["data"], list) and any(_held(x, refs) for x in o["data"])))
        hide = strict and (any(str(k).lower() in _PAIR_NAMES and isinstance(v, str)
                               and (DROP_PATTERN.search(re.sub(r"[\s-]+", "_", v.strip())) or (traits and _secret_name(v)))
                               for k, v in o.items())
                           or any(str(k).lower().replace("-", "_") in _KIND_KEYS and _is_kind_password(v) for k, v in o.items()))
        masked = strict and bool(MASKED) and o.get(MASKED[0]) is True  # a masked variable keeps its value hidden
        for k, v in o.items():
            key = str(k).lower()
            if strict and (key in DROP_FIELDS or DROP_PATTERN.search(key) or (hide and key in _PAIR_VALUES) or (traits and _secret_name(str(k)))):
                continue
            if masked and key == MASKED[1]:
                continue
            if lost and key == "meta" and isinstance(v, dict):
                v = {m: n for m, n in v.items() if not _COUNT.search(str(m))}  # a count would still tell what was there
            v = slim(v, depth + 1, refs, traits or key == "traits", strict, hint, cap)
            if v is None or v == "" or v == [] or v == {}:
                continue
            out[k] = v
        return out
    if isinstance(o, list):
        o = [v for v in o if not _held(v, refs, strict)]
        items = [slim(v, depth + 1, refs, traits, strict, hint, cap) for v in o[:MAX_ITEMS]]
        if len(o) > MAX_ITEMS:
            items.append({"_truncated": f"{len(o) - MAX_ITEMS} more items omitted; {hint or _more_hint()}"})
        return items
    if cap and isinstance(o, str) and len(o) > MAX_STR:
        return o[:MAX_STR] + "…"
    return o


def _is_kind_password(v: Any) -> bool:
    return isinstance(v, str) and _norm(v).removesuffix("s") == "password"


def _deep(prefix: str, v: Any, out: dict) -> None:
    """deepObject style: {"page": {"number": 2}} -> page[number]=2 (nested dicts recurse, lists repeat as key[]=...)."""
    if isinstance(v, dict):
        for k, x in v.items():
            if x is not None:
                _deep(f"{prefix}[{k}]", x, out)
    elif isinstance(v, bool):
        out[prefix] = "true" if v else "false"
    elif isinstance(v, (list, tuple)):
        out[prefix + "[]"] = [str(x) for x in v]
    else:
        out[prefix] = v


def _no_file_bodies(o: Any) -> Any:
    """File records carry the file as base64; a cut copy is useless, so say it is not returned."""
    if isinstance(o, dict):
        return {k: (FILE_BODY_NOTE.format(n=len(v)) if str(k).lower() in FILE_BODY_KEYS and isinstance(v, str) and len(v) > MAX_STR else _no_file_bodies(v)) for k, v in o.items()}
    if isinstance(o, list):
        return [_no_file_bodies(v) for v in o]
    return o


def render(data: Any, params: frozenset = frozenset(), strict: bool = True, cap: bool = True) -> str:
    hint = _more_hint(params)
    refs = frozenset(_refs(data, set())) if strict else frozenset()
    text = json.dumps(slim(data, refs=refs, strict=strict, hint=hint, cap=cap), ensure_ascii=False, separators=(",", ":"))
    if len(text) > MAX_CHARS:
        text = json.dumps({"truncated": True, "partial": text[:MAX_CHARS], "note": f"Cut at the size limit; {hint}."}, ensure_ascii=False)
    return text


def _ann(op):
    cls, m, name = op["cls"], op["method"], op["name"]
    if cls not in CHANGING:  # read and restricted_read (a read may use POST for a query body)
        return ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
    destructive = (m == "DELETE" or cls == "high_risk"
                   or ((m in ("PUT", "PATCH") or name in OVERWRITES) and name not in ADDITIVE))
    return ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=destructive,
        idempotentHint=m in ("PUT", "DELETE") and name not in ADDITIVE and name not in NOT_IDEMPOTENT,
        openWorldHint=True,
    )


def _ptype(p):
    t = p["type"]
    if t == "array":
        if p.get("enum"):
            return list[Literal[tuple(p["enum"])]]
        return list[_PY.get(p["item"] or "string", str)]
    if p.get("enum") and t == "string":
        return Literal[tuple(p["enum"])]
    if p.get("enum") and t == "integer":
        return Literal[tuple(p["enum"])]
    return _PY.get(t, str)


def _once(envelope: str, status: int | None) -> str:
    """A change's error envelope as the client worded it, with the status added and retryable only for a 429."""
    try:
        env = json.loads(envelope)
        err = env["error"]
    except (ValueError, KeyError, TypeError):
        return envelope
    if status and "http_status" not in err:
        err["http_status"] = status
    err["retryable"] = bool(err.get("retryable")) and (status == 429 or err.get("code") == "rate_limited")
    return json.dumps(env, ensure_ascii=False)


def _summary(op) -> str:
    if op["name"] in SECRET_TOOLS:
        return SECRET_NOTE + " " + (op["summary"] or op["name"])
    if op["cls"] in CHANGING and callable(_describe):
        return _describe(op) or op["summary"] or op["name"]
    return op["summary"] or op["name"]


def _build_fn(op, client_factory, check_grant, guard=None, shape=None):
    gated = True  # every generated tool is off by default, whatever its class
    # a change (incl. a GET-typed one) is sent once and never marked retryable; a read may use POST (a query with a JSON body)
    is_write = op["cls"] in CHANGING
    sig = []
    for p in op["params"]:
        desc = (_param_desc(op, p) if is_write and callable(_param_desc) else None) or p["desc"] or p["wire"]
        if p.get("enum"):
            desc = f"{desc} (one of: {', '.join(map(str, p['enum']))})"
        ann = Annotated[_ptype(p), Field(description=f"[{p['loc']}] {desc}")]
        if p["req"]:
            sig.append(inspect.Parameter(p["py"], inspect.Parameter.KEYWORD_ONLY, annotation=ann))
        else:
            sig.append(inspect.Parameter(p["py"], inspect.Parameter.KEYWORD_ONLY, default=None, annotation=ann | None))
    if EXTRA_PARAM and EXTRA_PARAM["name"] not in {p["py"] for p in op["params"]}:
        sig.append(inspect.Parameter(
            EXTRA_PARAM["name"], inspect.Parameter.KEYWORD_ONLY, default=None,
            annotation=Annotated[str, Field(description=EXTRA_PARAM["desc"])] | None))
    b = op["body"]
    if b:
        bt = {"json": dict[str, Any] | list[Any], "form": dict[str, Any], "multipart": dict[str, Any], "text": str}[b["kind"]]
        ann = Annotated[bt, Field(description=b["desc"] or "Request body")]
        if b["req"]:
            sig.append(inspect.Parameter("body", inspect.Parameter.KEYWORD_ONLY, annotation=ann))
        else:
            sig.append(inspect.Parameter("body", inspect.Parameter.KEYWORD_ONLY, default=None, annotation=ann | None))
    sig.sort(key=lambda x: x.default is not inspect.Parameter.empty)

    async def fn(**kw):
        if gated and (check_grant is None or check_grant(op["name"]) is not True):
            return error_envelope("unauthorized", "Explicit grant required")
        if op["name"] in NEVER_SERVED or op["name"] in EXCLUDED:
            return error_envelope("not_found", f"Unknown tool: {op['name']}")
        client = client_factory()
        if client is None:
            return error_envelope("not_configured", "No credentials configured for this vendor.")
        if guard is not None:  # vendor guardrails (allow-lists, protected targets) run BEFORE any vendor call
            denial = await guard(op, dict(kw), client)
            if denial is not None:
                return denial
        path, query, hdrs = op["path"], {}, {}
        for p in op["params"]:
            v = kw.get(p["py"])
            if v is None or p.get("local"):  # local params steer the client/guard and are never sent on the wire
                continue
            if isinstance(v, float) and v.is_integer():  # "number" params arrive as 5.0; send 5, not 5.0
                v = int(v)
            if p["loc"] == "path":
                s = str(v)
                if p.get("ns"):  # "ID or URL-encoded path": 'group/project' and pre-encoded 'group%2Fproject' are both sent encoded exactly once
                    s = unquote(s) if "%" in s else s
                    if any(seg in ("", ".", "..") for seg in s.split("/")):
                        return error_envelope("invalid_argument", f"Invalid value for {p['wire']}")
                    path = path.replace("{" + p["wire"] + "}", quote(s, safe=""))
                    continue
                if s in ("", ".", "..") or ("/" in s and not p.get("slash")) or (p.get("slash") and any(seg in (".", "..") for seg in s.split("/"))):
                    return error_envelope("invalid_argument", f"Invalid value for {p['wire']}")
                path = path.replace("{" + p["wire"] + "}", quote(s, safe="/" if p.get("slash") else ""))
            elif p["loc"] == "header":
                hdrs[p["wire"]] = str(v)
            else:
                if isinstance(v, bool):
                    v = "true" if v else "false"
                elif isinstance(v, list):
                    v = ["true" if x is True else "false" if x is False else x for x in v]  # array of boolean -> true/false, not True/False
                    if p.get("csv"):
                        v = ",".join(str(x) for x in v)
                if isinstance(v, dict):
                    _deep(p["wire"], v, query)
                    continue
                query[p["wire"]] = v
        body = kw.get("body")
        kwargs: dict[str, Any] = {"params": query or None}
        if hdrs:
            kwargs["headers"] = hdrs
        if EXTRA_PARAM and kw.get(EXTRA_PARAM["name"]) is not None and EXTRA_PARAM["name"] not in {p["py"] for p in op["params"]}:
            kwargs[EXTRA_PARAM["kwarg"]] = kw[EXTRA_PARAM["name"]]
        if op.get("scopes"):
            kwargs["scopes"] = op["scopes"]
        if is_write and op["method"] == "GET":  # GET-typed operation that changes state: client must not retry it
            kwargs["side_effect"] = True
        if is_write:
            kwargs.update(WRITE_KWARGS)
        elif op["method"] != "GET":  # a read sent as POST: safe to repeat like a GET
            kwargs.update(READ_POST_KWARGS)
        if guard is not None and op.get("g"):
            kwargs["op"] = op
            kwargs["args"] = dict(kw)
        if b and body is not None:
            if b["kind"] == "json":
                kwargs["json_body"] = body
                if b.get("ct") and b["ct"] != "application/json" and not b["ct"].startswith("text/json"):
                    kwargs["headers"] = {**kwargs.get("headers", {}), "Content-Type": b["ct"]}  # e.g. application/json-patch+json
            elif b["kind"] == "form":
                kwargs["form_body"] = body
            elif b["kind"] == "multipart":
                kwargs["multipart_body"] = body
            else:
                kwargs.update(content=body, content_type=b["ct"])
        try:
            data = await client.request(op["method"], path, **kwargs)
        except httpx.HTTPError:
            if is_write:
                return error_envelope("upstream_error", UNKNOWN, False)
            return error_envelope("upstream_error", "Network error calling the vendor API.", True)
        except Exception as exc:  # vendor client errors carry status_code
            st = getattr(exc, "status_code", None)
            if getattr(exc, "_code", None) and callable(getattr(exc, "to_envelope", None)):
                return _once(exc.to_envelope(), st) if is_write else exc.to_envelope()  # vendor error with an explicit, actionable code
            if st is None:  # network error / timeout / any client failure without an HTTP status: envelope, never a bare ToolError
                if is_write:
                    return error_envelope("upstream_error", UNKNOWN, False)
                return error_envelope("upstream_error", "Network error calling the vendor API.", True)
            if is_write and getattr(exc, "write", False) and callable(getattr(exc, "to_envelope", None)):
                return _once(exc.to_envelope(), st)  # the client already worded it: refused (real reason), not sent, rate limited, or unknown
            code = {400: "invalid_argument", 401: "unauthorized", 403: "unauthorized", 404: "not_found",
                    409: "conflict", 422: "invalid_argument", 429: "rate_limited"}.get(st, "upstream_error")
            msg = str(exc)
            if is_write:
                # 429: not carried out, may be sent again. Other 4xx: the vendor refused, so its reason is shown.
                # Anything else (timeout, 3xx, 5xx, no status): the outcome is unknown and the call is never retryable.
                if st == 429:
                    return error_envelope(code, NOT_RUN, True, st)
                refused = getattr(exc, "refused", None)  # the client may know better than the status
                refused = refused if isinstance(refused, bool) else 400 <= st < 500 and st != 408
                if getattr(getattr(exc, "err", None), "code", None) == "invalid_argument":
                    code, refused = "invalid_argument", True  # the vendor refused it, even if it sent the refusal as a 500
                if not refused:
                    return error_envelope("upstream_error", UNKNOWN, False, st)
                return error_envelope(code, msg, False, st)
            again = getattr(exc, "retryable", None)  # the client knows a refusal sent as a 500 from an outage
            again = again if isinstance(again, bool) else st in (0, 429) or st >= 500
            return error_envelope(code, msg, st == 429 or again, st)
        if is_write and op["name"] in ACK_ID and not (isinstance(data, dict) and data.get(ACK_KEY) not in (None, "")):
            return error_envelope("upstream_error", "The vendor answered without the id of the record. " + UNKNOWN, False)
        if is_write and isinstance(data, dict) and set(data) == {"raw_response"}:  # a 200 that is not JSON confirms nothing
            return error_envelope("upstream_error", "The vendor answered with something that is not JSON. " + UNKNOWN, False)
        if is_write and data == {"no_content": True}:  # contract: the client returns this marker only for a real 204
            return json.dumps({"ok": True})
        if data is None:
            if is_write:  # None = an empty 200/201/202 (a real 204 comes back as the marker): the change may have run
                if EMPTY_WRITE_UNKNOWN:  # an empty answer is no confirmation for this vendor
                    return error_envelope("upstream_error", UNKNOWN, False)
                return json.dumps({"ok": True})
            return json.dumps({"empty": True, "note": "The vendor answered without any content."})
        if op["cls"] == "restricted_read" and FILE_BODY_KEYS:
            data = _no_file_bodies(data)
        text = shape(op, kw, data) if shape is not None else None  # vendor-specific paging
        return render(data, frozenset(p["py"] for p in op["params"]), strict=not (DROP_STRICT_ONLY and op["cls"] == "read") and op["name"] not in SECRET_TOOLS,
                      cap=op["name"] not in SECRET_TOOLS) if text is None else text

    fn.__signature__ = inspect.Signature(sig, return_annotation=str)
    fn.__annotations__ = {q.name: q.annotation for q in sig} | {"return": str}  # fastmcp>=2 reads annotations, not __signature__
    fn.__name__ = op["name"]
    fn.__doc__ = _summary(op)
    return fn


def _add_tool(mcp, fn, **kw):
    """mcp<2 FastMCP.add_tool(fn, **kw); standalone fastmcp>=2 needs a Tool object."""
    if "name" in inspect.signature(mcp.add_tool).parameters:  # mcp.server.fastmcp; fastmcp 2.x also has _tool_manager but takes a Tool
        mcp.add_tool(fn, **kw)
    else:
        from fastmcp.tools import Tool
        mcp.add_tool(Tool.from_function(fn, **kw))


def _listed(op, existing) -> bool:
    return op["name"] not in existing and op["cls"] in SERVED and op["name"] not in NEVER_SERVED and op["name"] not in EXCLUDED


def register(mcp, client_factory, *, check_grant=None, existing=(), guard=None, shape=None, served=SERVED):
    served = tuple(c for c in served if c in SERVED)
    for op in OPS:
        if op["name"] in existing:
            continue
        if op["cls"] not in served or op["name"] in NEVER_SERVED or op["name"] in EXCLUDED:
            continue
        if check_grant is None:
            continue  # all generated tools are only registered behind the grant gate
        if op.get("g") and guard is None:
            continue  # guarded ops are never exposed without their guardrail hook (fail closed)
        gated = True
        meta = {"category": "generated", "tags": ["generated", op["cls"]], "requiresExplicitGrant": gated}
        note = {"read": "", "restricted_read": " [sensitive data: may return personal, account or security-related details; secrets are withheld]",
                "write": " [write: changes data]",
                "high_risk": " [high risk: may delete or irreversibly change data]"}[op["cls"]]
        if EFFECTS.get(op["name"]):
            note += " " + EFFECTS[op["name"]]
        if UNTESTED is True or op["cls"] in NOT_LIVE or (UNTESTED and op["name"] in UNTESTED):
            note += " [not yet tested with a live account]"
        _add_tool(
            mcp,
            _build_fn(op, client_factory, check_grant, guard, shape),
            name=op["name"],
            description=_summary(op) + f" ({op['method']} {op['path']})" + note,
            annotations=_ann(op),
            meta=meta,
        )
    if check_grant is not None:
        explicit.install(mcp, [op["name"] for op in OPS if _listed(op, existing) and op["cls"] in served])
