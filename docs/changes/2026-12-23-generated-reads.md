# Generated read tools (T-725)

- Adds 40 spec-generated read tools (`cloudradial_v2_*`, `cloudradial_get_*`). All ship switched off:
  `_meta.requiresExplicitGrant: true`; without the request header `x-mspbots-explicit-tools: 1` they are neither listed nor
  callable (the answer is the same as for a tool that does not exist). All are marked `[not yet tested with a live account]`.
- Only plain reads are registered. Writes, deletes and the 120 reads that return secrets, personal data, free-form content or
  custom fields are `restricted_read` and not registered (`SERVED = ("read",)` in `tools/generated.py`; to open a class, add it there
  once the gateway allows it).
- Response keys for money, custom fields, links, e-mail/phone/user names, free-form content and secrets are dropped, and a
  `$filter`, `$orderby`, `$select`, `$expand`, `sort` or `include` that names such a field is refused (`server._query_guard`).
- Existing tools: names, parameters, descriptions and returns are unchanged. A write that gets HTTP 429 now says
  "Not executed ... send it again" and is marked retryable (before: vendor text, not retryable). Other write failures are as before:
  sent once, redirects not followed, unclear results say the change may already have been carried out.

## Review round 2
- Withheld keys now also cover automation/uri params, user principal names, html/message/comment bodies, command lines, script output, stdout/output, pwd, authorization and bearer; the query guard (`$filter`, `$orderby`, `$select`, `sort`, `include`) uses the same matching, including `E-mail` style names.
- `$expand` is no longer offered on registered reads.
- Page sizes (`$top`, `page[size]`) are capped at 50 and refused before any request; `page[size]`/`page[number]` are integers. Cut replies say how to continue (`$skip` with `$top`, or `page[size]`/`page[number]`); descriptions no longer mention `@odata.nextLink` or 200-row pages.
- Old tools unchanged. Report only: an empty 200 on an old write tool returns `null`, on trunk too.
