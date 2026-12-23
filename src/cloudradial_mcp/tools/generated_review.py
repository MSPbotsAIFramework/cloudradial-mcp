"""Review decisions applied on top of the generated operation table (see generated_ops.py).

All registered classes: no `$expand` (it can pull entities that are withheld).
Reads and restricted reads: page sizes capped at 50 and checked before any request, and truncated replies say how to get
the rest with `$top` / `$skip` (or `page[size]` / `page[number]`). Writes and deletes have no paging text.
"""
import json
import re

MAX_PAGE = 50
_SIZE = {"$top", "page[size]"}
_START = {"$skip"}
_DROP_WIRE = frozenset(("$expand",))


def _fix_text(text: str) -> str:
    """The upstream text promises a next link and 200-row pages; this tool gives neither."""
    text = text or ""
    new = "a page of at most 50 rows: use `$top` up to 50 and `$skip` for the next page, there is no next link"
    text = re.sub(r"the standard v2 paging limit\s*\([^)]*(?:@odata\.nextLink[^)]*(?:\)|…|$)|\))", new, text)
    text = re.sub(r"[^.\n]{0,60}@odata\.nextLink[^.\n]*?(?:\)|…|\.|$)", " " + new, text)
    return text


def apply(ops):
    for op in ops:
        paged = op["cls"] in ("read", "restricted_read")
        if paged:
            op["summary"] = _fix_text(op["summary"])
        if paged and op["path"].endswith("/$count"):
            first = op["summary"].split(". ")[0].rstrip(".")
            op["summary"] = f"{first}. Returns only the number of matching rows; takes `$filter` and no paging."
        params = []
        for p in op["params"]:
            if p["wire"] in _DROP_WIRE:
                continue
            if not paged:
                params.append(p)
                continue
            if p["wire"] == "$top":
                p["desc"] = "Max rows per page, 1 to 50 (larger values are refused). Page with $skip."
            elif p["wire"] == "$skip":
                p["desc"] = "Rows to skip; use it with $top to get the next page (there is no next link)."
            elif p["wire"] == "page[size]":
                p["type"] = "integer"
                p["desc"] = "Resources per page, 1 to 50 (larger values are refused). Defaults to 50."
            elif p["wire"] == "page[number]":
                p["type"] = "integer"
                p["desc"] = "The page to return, from 1. Defaults to 1; raise it to get the next page."
            params.append(p)
        op["params"] = params


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def check_paging(op, kw):
    """An error message for a page size or offset out of range, else None."""
    for p in op["params"]:
        v = kw.get(p["py"])
        if v is None:
            continue
        if p["wire"] in _SIZE:
            n = _int(v)
            if n is None or not 1 <= n <= MAX_PAGE:
                return f"{p['wire']} must be between 1 and {MAX_PAGE}; nothing was requested."
        elif p["wire"] in _START or p["wire"] == "page[number]":
            n = _int(v)
            if n is None or n < (1 if p["wire"] == "page[number]" else 0):
                return f"{p['wire']} is out of range; nothing was requested."
    return None


def _nested_cut(o):
    if isinstance(o, dict):
        return "_truncated" in o or any(_nested_cut(v) for v in o.values())
    return isinstance(o, list) and any(_nested_cut(v) for v in o)


def _dump(o):
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"))


def _hint(op, kw, shown, total, size):
    """How to get the rows after the first `shown` of this reply."""
    wires = {p["wire"]: p["py"] for p in op["params"]}
    if "$skip" in wires:
        skip = _int(kw.get(wires["$skip"])) or 0
        return (f"Showing {shown} of {total} rows of this page. Call again with $skip={skip + shown} and $top (1-50) "
                f"for the rest; there is no next link.")
    if "page[size]" in wires:
        size = _int(kw.get(wires["page[size]"])) or MAX_PAGE
        number = _int(kw.get(wires.get("page[number]", ""))) or 1
        d = max((x for x in range(1, min(shown, size) + 1) if size % x == 0), default=1)
        return (f"Showing {shown} of {total} rows of this page. For the rest repeat with page[size]={d} and "
                f"page[number]={(number - 1) * size // d + shown // d + 1}, then raise page[number].")
    if "skip" in wires and "take" in wires:
        skip = _int(kw.get(wires["skip"])) or 0
        return f"Showing {shown} of {total} rows of this page. Call again with skip={skip + shown} and take (1-50) for the rest."
    if "page" in wires and "pageSize" in wires:
        size = _int(kw.get(wires["pageSize"])) or MAX_PAGE
        number = _int(kw.get(wires["page"])) or 1
        d = max((x for x in range(1, min(shown, size) + 1) if size % x == 0), default=1)
        return (f"Showing {shown} of {total} rows of this page. For the rest repeat with pageSize={d} and "
                f"page={(number - 1) * size // d + shown // d + 1}, then raise page.")
    return f"Showing {shown} of {total} rows; this tool has no paging parameters, narrow the request."


_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NAME_KEYS = frozenset((
    "name", "label", "key", "property", "propertyname", "propertykey", "title", "displayname", "type", "field",
    "fieldname", "fieldkey", "setting", "settingname", "parameter", "parametername", "attribute", "attributename",
    "id", "keyname", "columnname", "column",
))


_ZERO_WIDTH = re.compile("[\u200b-\u200d\ufeff]")


def clean(text):
    """Drop zero-width characters, which are invisible but split or hide a name."""
    return _ZERO_WIDTH.sub("", text)


def _withheld(text):
    """Whether a name (any case or separator style) is one the response filter withholds."""
    from . import generated as g

    t = clean(text).strip()
    flat = re.sub(r"[\s.-]+", "_", t)
    snake = _CAMEL.sub("_", flat).lower()
    return any(g.DROP_PATTERN.search(x) for x in (t, t.lower(), flat, snake, snake.replace("_", ""), snake.replace("_", " ")))


def _key_ok(k):
    from . import generated as g

    key = clean(str(k)).lower()
    return not (key in g.DROP_FIELDS or key.startswith("@odata.") or _withheld(str(k)))


def _pairs(o):
    """A record whose name-like field names a withheld term keeps only that name and its numeric ids."""
    if isinstance(o, list):
        return [_pairs(v) for v in o]
    if not isinstance(o, dict):
        return o
    hide = any(re.sub(r"[_\s.-]", "", clean(str(k)).lower()) in _NAME_KEYS and isinstance(v, str) and len(v) <= 200 and _withheld(v)
               for k, v in o.items())
    out = {}
    for k, v in o.items():
        if isinstance(k, str):
            k = clean(k)
        if hide:
            norm = re.sub(r"[_\s.-]", "", str(k).lower())
            if norm in _NAME_KEYS or (norm.endswith("id") and isinstance(v, int) and not isinstance(v, bool)):
                out[k] = v
            continue
        if isinstance(k, str) and _withheld(k):
            continue
        out[k] = _pairs(v)
    return out


def shape(op, kw, data):
    """Cut a list reply to what fits and say how to get the rest; None leaves the reply to the default renderer."""
    from . import generated as g

    if op.get("name") in g.SECRET_TOOLS:  # plaintext tools: the default renderer keeps the secret whole
        return None
    data = _pairs(data)
    text = _shape(op, kw, data, g)
    return g.render(data) if text is None else text


def _shape(op, kw, data, g):

    if isinstance(data, list):
        holder, key, rows = None, None, data
    elif isinstance(data, dict):
        lists = {k: v for k, v in data.items() if isinstance(v, list) and k in ("value", "data", "items", "results", "rows")}
        key = next((k for k in ("value", "data", "items", "results", "rows") if k in lists), None)
        holder, rows = data, lists.get(key, [])
    else:
        return None
    if key is not None or holder is None:
        n = min(len(rows), g.MAX_ITEMS)
        while True:
            if holder is None:
                out = {"items": g.slim(rows[:n])}
            else:
                out = {k: g.slim(v) for k, v in holder.items() if k != key and _key_ok(k)}
                out = {k: v for k, v in out.items() if v is not None}
                out[key] = g.slim(rows[:n])
            text = _dump(out)
            if len(text) <= g.MAX_CHARS or n <= 1:
                break
            n = max(n // 2, 1)
        if n < len(rows):
            out["truncated"] = True
            out["next"] = _hint(op, kw, n, len(rows), None)
            return _dump(out)
        if _nested_cut(out):
            out["truncated"] = True
            out["next"] = "Some nested lists were cut to 50 items and cannot be paged; narrow the request."
            return _dump(out)
        return None
    slimmed = g.slim(data)
    text = _dump(slimmed)
    if len(text) > g.MAX_CHARS:
        return json.dumps({"truncated": True, "next": "The reply is too large and cannot be paged; narrow the request.",
                           "partial": text[:g.MAX_CHARS]}, ensure_ascii=False)
    if _nested_cut(slimmed):
        return _dump({"truncated": True, "next": "Some nested lists were cut to 50 items; narrow the request.", "data": slimmed})
    return None
