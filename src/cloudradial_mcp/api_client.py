import asyncio
from typing import Any

import httpx

from ._json import error_envelope

DEFAULT_BASE_URL = "https://api.us.cloudradial.com"

_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=10.0, pool=5.0)
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_MAX_RETRIES = 3
_MAX_BACKOFF_SECONDS = 20.0

# One shared connection pool for the process lifetime. No credentials are
# ever stored on it — the Basic Auth pair is passed per-instance/per-request
# (see CloudRadialClient.__init__), so this is safe to share across
# tenants/requests (see server.py's contextvar-based credential isolation,
# which is what actually keeps tenants apart).
_http_client: httpx.AsyncClient | None = None


def _get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None:
        _http_client = httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=True)
    return _http_client


# status_code -> (error code, retryable). status_code 0 means a network/
# connection-level failure (no response at all).
_STATUS_TO_CODE: dict[int, tuple[str, bool]] = {
    0: ("upstream_error", True),
    400: ("invalid_argument", False),
    401: ("unauthorized", False),
    403: ("unauthorized", False),
    404: ("not_found", False),
    422: ("invalid_argument", False),
    429: ("rate_limited", True),
}


def _classify(status_code: int) -> tuple[str, bool]:
    if status_code in _STATUS_TO_CODE:
        return _STATUS_TO_CODE[status_code]
    if status_code >= 500:
        return "upstream_error", True
    return "invalid_argument", False


# A write that failed this way never reached the vendor; any other failure without an answer may have.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class CloudRadialError(Exception):
    """``write`` marks a failed change: it is never reported as retryable."""

    def __init__(self, status_code: int, message: str, *, write: bool = False):
        self.status_code = status_code
        self.message = message
        self.write = write
        super().__init__(f"CloudRadial API error {status_code}: {message}")

    @property
    def _code(self) -> str | None:
        """For a failed change, tells tools/generated.py to return to_envelope() as is (wording and retryable kept)."""
        return _classify(self.status_code)[0] if self.write else None

    def to_envelope(self) -> str:
        code, retryable = _classify(self.status_code)
        if self.status_code == 429:  # rate limited: the change was not carried out, so it can be sent again
            return error_envelope(code, self.message, True)
        return error_envelope(code, self.message, retryable and not self.write)


def _write_error(status_code: int, *, sent: bool = True, detail: str = "") -> CloudRadialError:
    """The error for a change that got no clear answer. It is sent once and never again (T-862)."""
    if not sent:
        return CloudRadialError(0, "Could not connect to CloudRadial. The request was not sent.", write=True)
    what = f"CloudRadial answered HTTP {status_code}" if status_code else "CloudRadial did not answer"
    if detail:
        what += f" ({detail[:300]})"
    return CloudRadialError(
        status_code if status_code >= 500 else 0,  # never filed as a bad argument
        f"Result unknown: {what}. The change may already have been carried out. "
        "Check in CloudRadial first; do not run it again before that.",
        write=True,
    )


class CloudRadialClient:
    """Async httpx client wrapping the CloudRadial REST API.

    Auth is HTTP Basic: the Public Key is the username and the Private Key
    is the password (per CloudRadial's "Getting Started" docs — both are
    generated under Partner > Settings > Integrations > API). This server
    receives both per request via headers and never persists them.

    Reuses the module-level connection pool (see _get_http_client) across
    every call made through this instance, rather than opening a new
    connection per request. Requests get limited retry + backoff on
    429/5xx (see _request_with_retry).
    """

    def __init__(self, public_key: str, private_key: str, base_url: str = DEFAULT_BASE_URL):
        self._auth = httpx.BasicAuth(public_key, private_key)
        self._base_url = base_url.rstrip("/")

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _clean_params(self, params: dict | None) -> dict:
        if not params:
            return {}
        return {k: v for k, v in params.items() if v is not None}

    def _retry_delay(self, resp: httpx.Response, attempt: int) -> float:
        retry_after = resp.headers.get("Retry-After")
        if retry_after:
            try:
                return min(float(retry_after), _MAX_BACKOFF_SECONDS)
            except ValueError:
                pass
        return min(2**attempt, _MAX_BACKOFF_SECONDS)

    def _parse_body(self, resp: httpx.Response) -> Any:
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError:
            return {"raw_response": resp.text}

    def _raise_for_status(self, resp: httpx.Response) -> None:
        if resp.status_code >= 400:
            try:
                detail = resp.json()
                if isinstance(detail, dict):
                    msg = detail.get("message") or detail.get("error") or str(detail)
                else:
                    msg = str(detail)
            except ValueError:
                msg = resp.text
            raise CloudRadialError(resp.status_code, str(msg)[:500])

    async def request(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        json_body: Any = None,
        extra_headers: dict[str, str] | None = None,
        retry_5xx: bool = True,
    ) -> Any:
        client = _get_http_client()
        target = f"{self._base_url}{path}"
        headers = self._headers()
        for k, v in (extra_headers or {}).items():  # spec-declared headers / body content type; never auth
            if k.lower() not in ("authorization", "accept", "content-length", "host"):
                headers[k] = v
        params = self._clean_params(params)

        # A change is sent once. After a timeout or a 5xx CloudRadial may already have done it.
        write = method != "GET" or not retry_5xx  # retry_5xx=False marks a state-changing call (incl. side-effect GETs)
        retries = 0 if write else _MAX_RETRIES

        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            try:
                resp = await client.request(
                    method,
                    target,
                    headers=headers,
                    params=params,
                    json=json_body,
                    auth=self._auth,
                    follow_redirects=not write,  # following one would send the change again
                )
            except httpx.RequestError as e:
                last_exc = e
                if attempt < retries:
                    await asyncio.sleep(min(2**attempt, _MAX_BACKOFF_SECONDS))
                    continue
                if write:
                    raise _write_error(0, sent=not isinstance(e, _NOT_SENT)) from e
                raise CloudRadialError(0, f"Could not reach {target!r}: {e or type(e).__name__}") from e

            if resp.status_code in _RETRYABLE_STATUS and attempt < retries:
                await asyncio.sleep(self._retry_delay(resp, attempt))
                continue

            if write and 300 <= resp.status_code < 400:  # an unfollowed redirect is no confirmation
                raise _write_error(resp.status_code)
            try:
                self._raise_for_status(resp)
            except CloudRadialError as e:
                if write and (resp.status_code >= 500 or resp.status_code == 408):
                    raise _write_error(resp.status_code, detail=str(e.message)) from e
                if write and resp.status_code == 429:
                    raise CloudRadialError(
                        429,
                        "Not executed: CloudRadial rate-limited the request (HTTP 429), so nothing was changed. "
                        "Wait a moment, then send it again.",
                        write=True,
                    ) from e
                e.write = write
                raise
            if write and resp.status_code in (200, 201, 202):  # only a 204 is a bare success
                if not resp.content:
                    raise _write_error(resp.status_code, detail="empty reply")
                try:
                    body = resp.json()
                except ValueError:  # not JSON (would surface as raw_response): not a confirmation either
                    raise _write_error(resp.status_code, detail="reply was not JSON") from None
                if body is None:
                    raise _write_error(resp.status_code, detail="empty reply")
            return self._parse_body(resp)

        # Unreachable in practice (loop always returns or raises above), but
        # keeps type checkers happy and guards against future edits.
        if last_exc:
            raise CloudRadialError(0, f"{last_exc}") from last_exc
        raise CloudRadialError(0, "request failed with no response")

    async def get(self, path: str, params: dict | None = None) -> Any:
        return await self.request("GET", path, params=params)

    async def post(self, path: str, params: dict | None = None, json_body: Any = None) -> Any:
        return await self.request("POST", path, params=params, json_body=json_body)

    async def patch(self, path: str, params: dict | None = None, json_body: Any = None) -> Any:
        return await self.request("PATCH", path, params=params, json_body=json_body)

    async def delete(self, path: str, params: dict | None = None, json_body: Any = None) -> Any:
        return await self.request("DELETE", path, params=params, json_body=json_body)


class SpecClient:
    """Adapter the spec-generated tools (tools/generated.py) call: ``request(method, path, params=, json_body=, headers=)``.

    Reads retry on 429/5xx as before; anything that can change state (non-GET, or a GET flagged
    side_effect) retries on 429 only. Credentials stay in CloudRadialClient.
    """

    def __init__(self, client: CloudRadialClient):
        self._client = client

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        side_effect: bool = False,
    ) -> Any:
        write = method.upper() != "GET" or side_effect
        return await self._client.request(
            method, path, params=params, json_body=json_body, extra_headers=headers, retry_5xx=not write
        )
