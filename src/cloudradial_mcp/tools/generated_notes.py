"""Per-tool wording and flags for the generated tools (hooks read by generated.py, see its header).

Everything is derived from the OPS table so a new operation gets a sensible note without a hand-written entry.
"""
import re

from .generated_ops import OPS

# Registered tools only; nothing is held back by name (tools that return a secret are restricted_read / high_risk).
NEVER_SERVED = frozenset()

# Spec operations that are not in OPS: multipart/form-data file uploads, which the shared client cannot send yet.
# (Kept apart so the registrar never lists a tool it cannot run; tests/test_ops_table.py checks them against the spec.)
UNSUPPORTED = [
    ('POST', '/v2/archiveitem/upload'),
    ('POST', '/v2/assessment/upload'),
    ('POST', '/v2/media/upload'),
    ('POST', '/v2/message/{id}/attachment'),
    ('POST', '/v2/quickstart/upload'),
    ('PUT', '/v2/quickstart/{quickstartId}/file'),
]
EXCLUDED = {}

# Tools that return a secret in plain text (high_risk, off by default like the rest): only they skip the withholding rules and the string cap.
SECRET_TOOLS = ("cloudradial_post_v2_action", "cloudradial_post_v2_action_id_rotate_secret")
SECRET_FIELDS = {n: ("signingSecret",) for n in SECRET_TOOLS}

# POSTs that change nothing / calls that rewrite a record although they are POSTs.
ADDITIVE = frozenset(("cloudradial_post_v2_signalmessage_estimate",))
OVERWRITES = frozenset(("cloudradial_post_v2_token", "cloudradial_post_v2_action_id_rotate_secret"))
# Delete the "first" match, so a second call can delete another record.
NOT_IDEMPOTENT = frozenset((
    "cloudradial_delete_v2_endpoint_serial_number",
    "cloudradial_delete_v2_endpoint_manufacturer_machine_name",
))

# What a restricted read hands back, by the first path segment after /v2 (or /v2/odata).
_SENSITIVE = {
    "archiveitem": "report subjects, bodies and attachment names (free-form text that may hold customer data)",
    "article": "article text and authorship",
    "articlefeedback": "user ratings and the people who gave them",
    "assessmentquestion": "assessment questions with the client's answers and notes",
    "assessment": "assessment questions with the client's answers, notes and scores",
    "audit": "who did what: user names, field-level old and new values, session details",
    "breach": "per-user breach results (people and the breaches they appear in)",
    "catalog": "service catalog content and PSA routing",
    "certificate": "certificate subjects, issuers and expiry",
    "company": "company records with account manager and PSA identifiers",
    "companygroupcompany": "which client companies belong to which groups",
    "courseenrollment": "which users are enrolled in which courses and their progress",
    "courselessonhistory": "which users finished which lessons, with scores",
    "courselesson": "training lesson content",
    "course": "training course content and enrollment counts",
    "dashboard": "dashboard widget settings",
    "domain": "company domains and registrar details",
    "endpointapplication": "applications installed on endpoints",
    "endpointcustomproperty": "partner-defined endpoint properties as name/value pairs (a value whose name looks like a password or secret is withheld)",
    "endpoint": "device inventory: hostnames, serial numbers, installed software, users, endpoint custom property values",
    "featureset": "feature set configuration and the companies using it",
    "feedback": "ticket ratings, free-form comments and the users who gave them",
    "flexibleassetfield": "flexible asset field definitions (including field kinds such as Password)",
    "flexibleassettype": "flexible asset type definitions",
    "flexibleasset": "flexible asset records (their custom trait values are withheld)",
    "flexible_assets": "flexible asset records (their custom trait values are withheld)",
    "flexible-asset": "flexible asset records (their custom trait values are withheld)",
    "license": "license names, vendors, SKUs and assigned users (prices are withheld)",
    "userlicense": "which users hold which licenses",
    "media": "media library file names and descriptions",
    "message": "portal message subjects and bodies and who they target",
    "m365": "Microsoft 365 tenant, group, admin role and Secure Score details",
    "policy": "policy settings, results and the failing items with free-form details",
    "product": "planner items with notes and PSA links",
    "quickstart": "quickstart titles and content",
    "roleassignment": "which users hold which roles in which scope",
    "role": "roles, their permissions and the users who hold them",
    "serviceinstall": "which services run on which endpoints",
    "signaldevice": "enrolled Signal devices and their installs",
    "signalmessage": "Signal message text, targets and recipient engagement",
    "token": "partner and company token (variable) values, which can hold free-form or automation content",
    "user": "personal data: names, contact details, PSA ids and role information (email, phone and PIN are withheld)",
    "applicationuser": "personal data: names, contact details, PSA ids and role information (email, phone and PIN are withheld)",
    "action": "webhook action settings and delivery run details, which may hold request and response content",
    "banner": "banner text (free-form HTML), placement and targeting",
}
_WITHHELD = " Withheld: secrets, keys, tokens, links, email addresses, costs and custom fields."


def _entity(path: str) -> str:
    segs = [s for s in path.split("/") if s and not s.startswith("{") and s not in ("v2", "odata", "compatibility")]
    return segs[0] if segs else ""


_SOFT = re.compile(r"soft-delete|marks? (?:an? |the |one )?[\w` -]{0,40}as deleted|archives? ", re.IGNORECASE)


def _delete_note(op) -> str:
    n = op["name"]
    if n == "cloudradial_delete_v2_policy_id":
        return "Delete: a subscribed policy is only marked deleted, any other is removed; neither can be undone through this tool."
    if _SOFT.search(op["summary"]):
        return ("Delete: the record is marked deleted, not erased, but there is no undelete call in this API, "
                "so it cannot be undone through this tool.")
    return "Delete: the record is removed and cannot be recovered through this tool."


def _paging(op) -> str:
    ws = {p["wire"] for p in op["params"]}
    if "page" in ws and "pageSize" in ws:
        return " Paging: only 50 rows are shown per reply, so use `pageSize` 50 or less and raise `page` (from 1) for the next page."
    if "skip" in ws and "take" in ws:
        return " Paging: use `take` 50 or less and `skip` for the next page."
    if (op["method"] == "GET" and not op["path"].endswith("}") and not op["path"].endswith("$count")
            and not ws & {"$top", "$skip", "page[size]"}):
        return " Not paged: the vendor sends the whole list and a reply shows the first 50 rows only; narrow it with the parameters offered."
    return ""


def _build() -> dict:
    out = {}
    for op in OPS:
        text = ""
        if op["name"] in SECRET_FIELDS:
            text = "The secret is shown only in this reply: no other tool returns it and it is never logged; store it now."
        elif op["cls"] == "restricted_read":
            what = _SENSITIVE.get(_entity(op["path"]), "sensitive business or personal data")
            text = ("Returns " + what + ". " if not op["path"].endswith("$count") else "Counts rows of " + what + ". ") + _WITHHELD.strip()
        elif op["method"] == "DELETE":
            text = _delete_note(op)
        elif op["method"] == "PUT" and op["cls"] in ("write", "high_risk"):
            text = "Overwrites the record with the body; check fields you leave out."
        elif op["method"] == "PATCH":
            text = "Changes only the fields named in the patch."
        text += _paging(op) if op["method"] == "GET" else ""
        if text:
            out[op["name"]] = text.strip()
    return out


EFFECTS = _build()
