"""The one door every cloud AI request goes through.

Building the headers here, and only here, is what makes two promises
checkable: the user's key travels in a header (never a URL, which would put it
in error messages), and a provider's own headers (OpenRouter's attribution)
are on every request it gets, retries included.

Failures come back as LLMError with a message a creator can act on. A busy or
rate-limited provider is retried a few times, honouring Retry-After; nothing
is ever retried against a different provider.
"""

import time

import requests

from core.scrub import redact_secrets
from llm.providers.base import LLMError, ProviderSpec

TIMEOUT = 120
ATTEMPTS = 3
MAX_WAIT = 60
RETRYABLE = {408, 429, 500, 502, 503, 504, 529}

# Replaced in tests, so no test ever touches the network or waits.
transport = requests.request
sleep = time.sleep

_NO_CREDIT_CODES = {
    "insufficient_quota", "credit_balance_exhausted", "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded", "organization_usage_limit_exceeded",
    "payment_required", "billing_error", "insufficient_credits",
}


def auth_headers(spec: ProviderSpec, key: str) -> dict:
    if spec.auth == "x-api-key":
        return {"x-api-key": key}
    if spec.auth == "x-goog-api-key":
        return {"x-goog-api-key": key}
    return {"Authorization": f"Bearer {key}"}


def send(
    spec: ProviderSpec,
    key: str,
    method: str,
    path: str,
    *,
    json_body: dict | None = None,
    params: dict | None = None,
    files: dict | None = None,
    data: dict | None = None,
    timeout: float = TIMEOUT,
) -> dict:
    """Make one request (with bounded retries) and return the JSON body."""
    if spec.local:
        return _send_local(spec, key, method, path, json_body=json_body, params=params)
    url = spec.base_url.rstrip("/") + path
    headers = {**auth_headers(spec, key), **spec.extra_headers()}
    error: LLMError | None = None
    for attempt in range(1, ATTEMPTS + 1):
        wait = 2.0 * attempt
        try:
            response = transport(
                method, url, headers=headers, json=json_body, params=params,
                files=files, data=data, timeout=timeout,
            )
        except requests.Timeout:
            error = LLMError("provider_down", f"{spec.label} took too long to answer. Try again in a few minutes.")
        except requests.RequestException:
            # The exception text is not used: it names the URL, and keeping
            # every provider message ours is simpler than auditing theirs.
            error = LLMError("network", f"Couldn't reach {spec.label}. Check your internet connection.")
        else:
            body = _body(response)
            status = response.status_code
            if status < 300 and not _error_in(body):
                return body if isinstance(body, dict) else {"data": body}
            if status < 300:
                # OpenRouter can answer 200 with only an error object once a
                # request is under way. That is a failure, not an empty reply.
                status = _int(_error_in(body).get("code")) or 502
            error = error_from(spec, status, body)
            wait = _retry_after(response) or wait
            if status not in RETRYABLE or error.kind == "no_credits":
                raise error
        if attempt < ATTEMPTS:
            sleep(min(wait, MAX_WAIT))
    raise error or LLMError("network", f"Couldn't reach {spec.label}. Check your internet connection.")


def error_from(spec: ProviderSpec, status: int, body) -> LLMError:
    """A provider's error, in the app's words, with their detail scrubbed."""
    err = _error_in(body) or (body if isinstance(body, dict) else {})
    code = str(err.get("code") or err.get("type") or err.get("status") or "").lower()
    detail = redact_secrets(str(err.get("message") or "")).strip()[:240]
    label = spec.label
    if code in _NO_CREDIT_CODES or status == 402:
        return LLMError("no_credits", f"Your {label} account is out of credit or over its spending limit. "
                                      f"Top it up on {label}, then try again.")
    if status == 401 or "authentication" in code or code == "invalid_api_key":
        return LLMError("invalid_key", f"{label} didn't accept the API key. "
                                       "Check it, or paste a new one in Settings → AI.")
    if status == 429:
        # OpenRouter names the company that actually turned it away. Measured:
        # Gemma 3 4B's only provider (DeepInfra) answered 429 to every request
        # while the key was fine, and "rate limiting your key" sent the user
        # looking at the key.
        upstream = str((err.get("metadata") or {}).get("provider_name") or "").strip()[:60] \
            if isinstance(err.get("metadata"), dict) else ""
        if upstream:
            return LLMError("rate_limited", f"{upstream}, which runs this model for {label}, is busy and "
                                            "turned the request away (your key is fine). Wait a minute and "
                                            "try again, or choose a model more providers run, such as the "
                                            "preferred one.")
        return LLMError("rate_limited", f"{label} is rate limiting your key. Wait a minute and try again.")
    if status == 404 and ("tool use" in detail.lower() or "requested parameters" in detail.lower()):
        # OpenRouter: "No endpoints found that support tool use", or, with
        # provider.require_parameters (sent only with tools), "No endpoints
        # found that can handle the requested parameters". The model is
        # listed, but nobody who runs it for OpenRouter accepts tools.
        return LLMError("model_unavailable", f"None of the companies that run this model for {label} let it use "
                                    "tools, and the AI Chat box needs them. Choose a model marked "
                                    "\"Uses tools\" in the box's model list.")
    if status == 404:
        return LLMError("model_unavailable", f"{label} doesn't offer that model to your key. "
                                             "Pick another one in Settings → AI." + _said(detail))
    if status in (408, 504) or status >= 500:
        return LLMError("provider_down", f"{label} isn't answering right now. Try again in a few minutes.")
    return LLMError("rejected", f"{label} refused the request." + _said(detail))


def _said(detail: str) -> str:
    return f" It said: {detail}" if detail else ""


def _error_in(body) -> dict:
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            return err
        if isinstance(err, str) and err:
            return {"message": err}
    return {}


def _body(response):
    try:
        return response.json()
    except ValueError:
        return {"error": {"message": (response.text or "")[:240]}} if response.status_code >= 300 else {}


def _retry_after(response) -> float:
    try:
        return float(response.headers.get("Retry-After") or 0)
    except (TypeError, ValueError):
        return 0.0


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


# ---- a server on this PC or the person's own network ----------------------
#
# llm/providers/local_server.py checks the address and builds the spec with
# the checked IP in base_url (never the typed text), so this only has to keep
# the request there: no proxy (a proxy would carry a home-network request
# somewhere else), no redirects, a cap on what is read back. A server that is
# not running is said at once: three attempts with sleeps would only delay
# the same answer.

LOCAL_MAX_BYTES = 8 * 1024 * 1024
LOCAL_CONNECT_SECONDS = 5

NOT_RUNNING = ("Couldn't reach a local server at {where}. Open LM Studio (or your server app), start its "
               "server, then press Test again.")
TOO_SLOW = ("Your local server took too long to answer. The model may be too big for this computer; "
            "try a smaller one.")
REDIRECTED = "The server sent the request somewhere else, so it was stopped."
TOO_BIG = "Your local server sent back more than Clips Kitty reads, so the answer was stopped."
KEY_REFUSED = ("Your local server asked for a key and didn't accept this one. Check the key in your "
               "server's settings.")
MODEL_NOT_FOUND = ("Your local server doesn't have this model. Pick a model from the list in Settings > "
                   "Advanced settings.")
NOT_OPENAI = ("Something answered at {where}, but not like an OpenAI-compatible server. Check the address "
              "and port in Settings > Advanced settings.")
CONTEXT_TOO_SMALL = ("The model is loaded with too short a context length for Clips Kitty. Raise it to 8192 "
                     "or more in your server's settings, then press Test again.")
SERVER_ERROR = "Your local server had a problem answering ({status}). Check its window or log, then try again."
REFUSED = "Your local server refused the request."


class LocalAnswer:
    """What local_transport hands back: the status, the headers and the body
    as bytes, already read (within the cap)."""

    def __init__(self, status_code: int, headers: dict, content: bytes):
        self.status_code = status_code
        self.headers = headers
        self.content = content

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self):
        import json as _json

        return _json.loads(self.content.decode("utf-8"))


class TooBig(Exception):
    pass


_local_session = None


def _session():
    global _local_session
    if _local_session is None:
        session = requests.Session()
        session.trust_env = False  # no system or environment proxy, no .netrc
        _local_session = session
    return _local_session


def _local_request(method, url, *, headers, json=None, params=None, timeout=TIMEOUT) -> LocalAnswer:
    # allow_redirects is a per-request argument in requests: set on the
    # Session it would do nothing.
    with _session().request(method, url, headers=headers, json=json, params=params, timeout=timeout,
                            allow_redirects=False, stream=True) as response:
        chunks, size = [], 0
        for chunk in response.iter_content(64 * 1024):
            size += len(chunk)
            if size > LOCAL_MAX_BYTES:
                raise TooBig()
            chunks.append(chunk)
        return LocalAnswer(response.status_code, dict(response.headers), b"".join(chunks))


# Replaced in tests, as `transport` is.
local_transport = _local_request


def _send_local(spec: ProviderSpec, key: str, method: str, path: str, *,
                json_body: dict | None = None, params: dict | None = None) -> dict:
    url = spec.base_url.rstrip("/") + path
    headers = {**({"Authorization": f"Bearer {key}"} if key else {}), **spec.extra_headers()}
    read_seconds = spec.timeout or TIMEOUT
    where = spec.where or spec.label
    error: LLMError | None = None
    for attempt in range(1, ATTEMPTS + 1):
        try:
            response = local_transport(method, url, headers=headers, json=json_body, params=params,
                                       timeout=(LOCAL_CONNECT_SECONDS, read_seconds))
        except requests.exceptions.ConnectTimeout:
            raise LLMError("network", NOT_RUNNING.format(where=where)) from None
        except requests.Timeout:
            raise LLMError("provider_down", TOO_SLOW) from None
        except TooBig:
            raise LLMError("bad_response", TOO_BIG) from None
        except requests.RequestException:
            raise LLMError("network", NOT_RUNNING.format(where=where)) from None
        status = response.status_code
        if 300 <= status < 400:
            raise LLMError("rejected", REDIRECTED)
        body = _body(response)
        if status < 300 and not _error_in(body):
            return body if isinstance(body, dict) else {"data": body}
        if status < 300:
            status = _int(_error_in(body).get("code")) or 502
        error = local_error_from(spec, status, body, path)
        if status < 500:
            raise error
        if attempt < ATTEMPTS:
            sleep(min(2.0 * attempt, MAX_WAIT))
    raise error or LLMError("network", NOT_RUNNING.format(where=where))


def local_error_from(spec: ProviderSpec, status: int, body, path: str = "") -> LLMError:
    """A local server's error in the app's words: no "internet", no "credit",
    no "Settings -> AI" (none of those is what's wrong)."""
    err = _error_in(body) or (body if isinstance(body, dict) else {})
    detail = redact_secrets(str(err.get("message") or err.get("detail") or "")).strip()[:240]
    low = detail.lower()
    where = spec.where or spec.label
    if status in (401, 403):
        return LLMError("invalid_key", KEY_REFUSED)
    if "max_tokens" in low or "max_completion_tokens" in low or "max tokens" in low:
        # The output limit itself (AI Chat and generate ask again lower).
        return LLMError("rejected", REFUSED + _said(detail))
    if "context length" in low or "n_ctx" in low or "maximum context" in low or "context window" in low \
            or "context size" in low:
        return LLMError("bad_response", CONTEXT_TOO_SMALL)
    if status == 404:
        if path == spec.models_path:
            return LLMError("model_unavailable", NOT_OPENAI.format(where=where))
        if "tool" in low:
            return LLMError("rejected", REFUSED + _said(detail))
        return LLMError("model_unavailable", MODEL_NOT_FOUND + _said(detail))
    if status >= 500:
        return LLMError("provider_down", SERVER_ERROR.format(status=status))
    return LLMError("rejected", REFUSED + _said(detail))
