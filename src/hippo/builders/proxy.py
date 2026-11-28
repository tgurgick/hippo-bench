"""Host-side API proxy for the ``claude_code`` builder.

The build container never holds the real API key. It is given this proxy's address and
a random per-build token; the proxy checks the token, swaps in the real key, forwards
the request to the Anthropic Messages API and streams the answer back. Because every
model call of the build passes through here, this is also where the build's tokens and
cost are counted and where its cost, output-token and wall-clock budgets are enforced.

Stdlib only (``http.server`` + ``http.client``).
"""

from __future__ import annotations

import hmac
import http.client
import json
import secrets
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from hippo.config import Budget
from hippo.llm.base import Usage, cost_usd, price_for

DEFAULT_UPSTREAM = "https://api.anthropic.com"
MESSAGES_PATH = "/v1/messages"
COUNT_TOKENS_PATH = "/v1/messages/count_tokens"
ALLOWED_PATHS = (MESSAGES_PATH, COUNT_TOKENS_PATH)

# Allowlists, not blocklists: anything not named here is dropped in both directions.
FORWARD_REQUEST_HEADERS = ("content-type", "accept", "anthropic-version", "anthropic-beta")
RETURN_RESPONSE_HEADERS = ("content-type", "request-id", "retry-after")

MAX_BODY_BYTES = 64 * 1024 * 1024
UPSTREAM_TIMEOUT_S = 600
REDACTED = "[REDACTED]"

# Prompt-cache prices relative to the base input price (Anthropic first-party rates).
# `hippo.llm.base.PRICES` has no cache columns, so the multipliers live here.
CACHE_WRITE_5M_MULTIPLIER = 1.25
CACHE_WRITE_1H_MULTIPLIER = 2.0
CACHE_READ_MULTIPLIER = 0.1

REFUSAL_COST = "budget_cost"
REFUSAL_TOKENS = "budget_tokens"
REFUSAL_WALL = "timeout"


def usage_from_api(provider: str, model: str, u: dict[str, Any]) -> tuple[Usage, int, int]:
    """Turn one response's ``usage`` object into (Usage, cache-write tokens, cache-read tokens).

    ``Usage.input_tokens`` counts every input token the model read, cached or not; the
    cost prices each kind at its own rate.
    """

    def n(value: Any) -> int:
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    plain = n(u.get("input_tokens"))
    out = n(u.get("output_tokens"))
    read = n(u.get("cache_read_input_tokens"))
    write = n(u.get("cache_creation_input_tokens"))
    detail = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    write_1h = min(n(detail.get("ephemeral_1h_input_tokens")), write)
    write_5m = write - write_1h
    cost = (
        cost_usd(provider, model, plain, out)
        + CACHE_WRITE_5M_MULTIPLIER * cost_usd(provider, model, write_5m, 0)
        + CACHE_WRITE_1H_MULTIPLIER * cost_usd(provider, model, write_1h, 0)
        + CACHE_READ_MULTIPLIER * cost_usd(provider, model, read, 0)
    )
    return Usage(plain + write + read, out, cost), write, read


class _SseUsage:
    """Collects the usage numbers out of a Messages API event stream, line by line."""

    def __init__(self) -> None:
        self.usage: dict[str, Any] = {}

    def feed(self, line: bytes) -> None:
        if not line.startswith(b"data:"):
            return
        try:
            event = json.loads(line[5:])
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        if event.get("type") == "message_start":
            message = event.get("message")
            found = message.get("usage") if isinstance(message, dict) else None
        elif event.get("type") == "message_delta":
            found = event.get("usage")
        else:
            return
        if isinstance(found, dict):
            # message_delta repeats cumulative counts; later values replace earlier ones.
            self.usage.update({k: v for k, v in found.items() if v is not None})


class BuildProxy:
    """One proxy per build. Use as a context manager, or call ``start``/``stop``.

    ``bind_host`` must be reachable from the build's relay container: ``127.0.0.1`` works
    with Docker Desktop; on Linux bind the Docker bridge gateway address instead. The
    token, not the bind address, is what keeps other local processes out.
    """

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        budget: Budget,
        provider: str = "anthropic",
        upstream_url: str = DEFAULT_UPSTREAM,
        bind_host: str = "127.0.0.1",
        port: int = 0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not api_key:
            raise ValueError("the proxy needs the real API key (host environment)")
        price_for(provider, model)  # fail now, not mid-build, if the model has no price
        upstream = urlsplit(upstream_url)
        if upstream.scheme not in ("http", "https") or not upstream.hostname:
            raise ValueError(f"bad upstream URL {upstream_url!r}")
        self._api_key = api_key
        self._upstream = upstream
        self._clock = clock
        self._lock = threading.Lock()
        self._started_at = clock()
        self._usage = Usage()
        self.model = model
        self.provider = provider
        self.budget = budget
        self.token = "hippo-build-" + secrets.token_urlsafe(32)
        self.requests = 0
        self.cache_creation_tokens = 0
        self.cache_read_tokens = 0
        self.refused_reason: str | None = None
        self.log: list[dict[str, Any]] = []
        self._server = ThreadingHTTPServer((bind_host, port), _make_handler(self))
        self._server.daemon_threads = True
        self._thread: threading.Thread | None = None

    def __repr__(self) -> str:  # never show the key or the token
        return f"BuildProxy(model={self.model!r}, port={self.port})"

    # --- lifecycle -------------------------------------------------------------------
    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    @property
    def url(self) -> str:
        """The base URL as seen from the host (tests, the local sandbox)."""
        return f"http://{self._server.server_address[0]}:{self.port}"

    def start(self) -> BuildProxy:
        if self._thread is None:
            self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        if self._thread is not None:
            self._server.shutdown()
            self._thread.join(timeout=10)
            self._thread = None
        self._server.server_close()

    def __enter__(self) -> BuildProxy:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def begin(self) -> None:
        """Start the wall-clock budget now (the builder calls this as the agent starts)."""
        with self._lock:
            self._started_at = self._clock()

    # --- accounting ------------------------------------------------------------------
    @property
    def usage(self) -> Usage:
        with self._lock:
            return Usage(self._usage.input_tokens, self._usage.output_tokens, self._usage.cost_usd)

    def scrub(self, text: str) -> str:
        """Remove the real key and the build token from text bound for an artifact."""
        return text.replace(self._api_key, REDACTED).replace(self.token, REDACTED)

    def _scrub_bytes(self, data: bytes) -> bytes:
        return data.replace(self._api_key.encode(), REDACTED.encode())

    def _check_budget(self) -> str | None:
        """Return the reason to refuse the next request, or None. The first reason sticks."""
        with self._lock:
            reason: str | None = None
            if self._clock() - self._started_at > self.budget.max_wall_clock_s:
                reason = REFUSAL_WALL
            elif self._usage.output_tokens >= self.budget.max_output_tokens:
                reason = REFUSAL_TOKENS
            elif self._usage.cost_usd >= self.budget.max_cost_usd:
                reason = REFUSAL_COST
            if reason and self.refused_reason is None:
                self.refused_reason = reason
            return reason

    def _record(self, status: int, api_usage: dict[str, Any] | None) -> None:
        with self._lock:
            self.requests += 1
            entry: dict[str, Any] = {"status": status}
            if api_usage:
                usage, write, read = usage_from_api(self.provider, self.model, api_usage)
                self._usage.add(usage)
                self.cache_creation_tokens += write
                self.cache_read_tokens += read
                entry.update(
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    cost_usd=round(usage.cost_usd, 6),
                )
            self.log.append(entry)

    def _connect(self) -> http.client.HTTPConnection:
        host, port = self._upstream.hostname, self._upstream.port
        assert host is not None
        if self._upstream.scheme == "https":
            return http.client.HTTPSConnection(host, port, timeout=UPSTREAM_TIMEOUT_S)
        return http.client.HTTPConnection(host, port, timeout=UPSTREAM_TIMEOUT_S)


def _error_body(kind: str, message: str) -> bytes:
    return json.dumps({"type": "error", "error": {"type": kind, "message": message}}).encode()


def _make_handler(proxy: BuildProxy) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        # HTTP/1.0 responses: the connection closes after each one, which also delimits
        # a streamed body without chunked encoding.
        protocol_version = "HTTP/1.0"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # nothing from a request line or header ever reaches stderr

        def _refuse(self, status: int, kind: str, message: str) -> None:
            body = _error_body(kind, message)
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _not_allowed(self) -> None:
            self._refuse(404, "not_found_error", "this proxy serves only the messages endpoints")

        do_GET = do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _not_allowed  # noqa: N815

        def _client_token_ok(self) -> bool:
            offered = self.headers.get("x-api-key") or ""
            auth = self.headers.get("authorization") or ""
            if not offered and auth.lower().startswith("bearer "):
                offered = auth[7:].strip()
            return hmac.compare_digest(offered.encode(), proxy.token.encode())

        def do_POST(self) -> None:  # noqa: N802
            target = urlsplit(self.path)
            if target.path not in ALLOWED_PATHS:
                return self._not_allowed()
            if not self._client_token_ok():
                return self._refuse(401, "authentication_error", "unknown build token")
            try:
                length = int(self.headers.get("content-length") or "")
            except ValueError:
                return self._refuse(411, "invalid_request_error", "content-length required")
            if length < 0 or length > MAX_BODY_BYTES:
                return self._refuse(413, "request_too_large", "request body too large")
            body = self.rfile.read(length)
            try:
                payload = json.loads(body)
            except ValueError:
                payload = None
            if not isinstance(payload, dict):
                return self._refuse(400, "invalid_request_error", "body must be a JSON object")
            if payload.get("model") != proxy.model:
                # Only the pinned, priced model: anything else could not be costed.
                return self._refuse(
                    403, "permission_error", f"this build may only call {proxy.model}"
                )
            reason = proxy._check_budget()
            if reason:
                # 400 so the client treats it as final instead of retrying.
                return self._refuse(
                    400, "invalid_request_error", f"hippo build budget exhausted ({reason})"
                )
            self._forward(target.path, target.query, body, bool(payload.get("stream")))

        def _forward(self, path: str, query: str, body: bytes, streaming: bool) -> None:
            counted = path == MESSAGES_PATH
            headers = {
                name: value
                for name in FORWARD_REQUEST_HEADERS
                if (value := self.headers.get(name)) is not None
            }
            headers["x-api-key"] = proxy._api_key
            headers["accept-encoding"] = "identity"  # the usage counter reads plain bytes
            headers["content-length"] = str(len(body))
            conn = proxy._connect()
            try:
                try:
                    conn.request("POST", path + (f"?{query}" if query else ""), body, headers)
                    resp = conn.getresponse()
                except (OSError, http.client.HTTPException) as e:
                    if counted:
                        proxy._record(502, None)
                    return self._refuse(502, "api_error", f"upstream failed: {type(e).__name__}")
                kept = [
                    (name, value)
                    for name in RETURN_RESPONSE_HEADERS
                    if (value := resp.getheader(name)) is not None and proxy._api_key not in value
                ]
                is_sse = (resp.getheader("content-type") or "").startswith("text/event-stream")
                self.send_response(resp.status)
                for name, value in kept:
                    self.send_header(name, value)
                api_usage: dict[str, Any] | None = None
                if is_sse:
                    self.end_headers()
                    sse = _SseUsage()
                    try:
                        while line := resp.readline():
                            sse.feed(line)
                            self.wfile.write(proxy._scrub_bytes(line))
                            self.wfile.flush()
                    except OSError:
                        pass  # the client went away; count what was already produced
                    api_usage = sse.usage or None
                else:
                    data = proxy._scrub_bytes(resp.read())
                    self.send_header("content-length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    if resp.status == 200:
                        try:
                            found = json.loads(data).get("usage")
                        except (ValueError, AttributeError):
                            found = None
                        api_usage = found if isinstance(found, dict) else None
                if counted:
                    proxy._record(resp.status, api_usage)
            finally:
                conn.close()

    return Handler
