"""The host-side build proxy, against a local fake upstream. No network, no Docker."""

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from hippo.builders.proxy import (
    COUNT_TOKENS_PATH,
    MESSAGES_PATH,
    REDACTED,
    BuildProxy,
    usage_from_api,
)
from hippo.config import Budget

REAL_KEY = "sk-ant-real-0123456789abcdefghijklmnopqrstuvwxyz"  # a made-up test value
MODEL = "claude-haiku-5-5"  # 0.10 / 0.50 USD per million tokens
USAGE = {"input_tokens": 1000, "output_tokens": 2000}
COST = (1000 * 0.10 + 2000 * 0.50) / 1_000_000


class FakeUpstream:
    """Stands in for the Anthropic API and records what it was sent."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        upstream = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                key = self.headers.get("x-api-key", "")
                upstream.requests.append(
                    {"path": self.path, "headers": dict(self.headers.items()), "body": body}
                )
                self.send_response(200)
                # Headers a careless proxy would pass straight back to the container.
                self.send_header("x-echoed-key", key)
                self.send_header("set-cookie", f"session={key}")
                self.send_header("request-id", "req_fake_1")
                if body.get("stream"):
                    self.send_header("content-type", "text/event-stream")
                    self.end_headers()
                    start = {"input_tokens": USAGE["input_tokens"], "output_tokens": 1}
                    events = [
                        {"type": "message_start", "message": {"id": "msg_1", "usage": start}},
                        {"type": "content_block_delta", "delta": {"text": f"echo {key}"}},
                        {
                            "type": "message_delta",
                            "usage": {"output_tokens": USAGE["output_tokens"]},
                        },
                        {"type": "message_stop"},
                    ]
                    for event in events:
                        self.wfile.write(
                            f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()
                        )
                        self.wfile.flush()
                    return
                data = json.dumps(
                    {"type": "message", "content": [{"text": f"echo {key}"}], "usage": USAGE}
                ).encode()
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "FakeUpstream":
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()


@contextmanager
def proxy_pair(budget: Budget | None = None, **kwargs: Any) -> Iterator[tuple[BuildProxy, Any]]:
    """A started proxy wired to a fake upstream. Also used by test_claude_code.py."""
    with FakeUpstream() as upstream:
        proxy = BuildProxy(
            api_key=REAL_KEY,
            model=MODEL,
            budget=budget or Budget(),
            upstream_url=upstream.url,
            **kwargs,
        )
        with proxy:
            yield proxy, upstream


def post(
    proxy: BuildProxy,
    *,
    path: str = MESSAGES_PATH,
    token: str | None = None,
    model: str = MODEL,
    stream: bool = False,
    headers: dict[str, str] | None = None,
    method: str = "POST",
) -> tuple[int, dict[str, str], str]:
    body = json.dumps({"model": model, "max_tokens": 10, "messages": [], "stream": stream})
    req = urllib.request.Request(
        proxy.url + path,
        data=body.encode() if method == "POST" else None,
        method=method,
        headers={
            "content-type": "application/json",
            "anthropic-version": "2023-06-01",
            "x-api-key": proxy.token if token is None else token,
            **(headers or {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return (
                resp.status,
                {k.lower(): v for k, v in resp.headers.items()},
                resp.read().decode(),
            )
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read().decode()


def test_real_key_is_injected_and_client_headers_are_allowlisted():
    with proxy_pair() as (proxy, upstream):
        status, _, _ = post(
            proxy,
            path=MESSAGES_PATH + "?beta=true",
            headers={"anthropic-beta": "x-1", "cookie": "a=b", "x-forwarded-for": "10.0.0.9"},
        )
        assert status == 200
        (seen,) = upstream.requests
        sent = {k.lower(): v for k, v in seen["headers"].items()}
        assert seen["path"] == MESSAGES_PATH + "?beta=true"
        assert sent["x-api-key"] == REAL_KEY
        assert sent["anthropic-version"] == "2023-06-01"
        assert sent["anthropic-beta"] == "x-1"
        assert "cookie" not in sent and "x-forwarded-for" not in sent
        assert "authorization" not in sent
        assert proxy.token not in json.dumps(seen)


def test_bearer_token_is_accepted_and_not_forwarded():
    with proxy_pair() as (proxy, upstream):
        status, _, _ = post(proxy, token="", headers={"authorization": f"Bearer {proxy.token}"})
        assert status == 200
        sent = {k.lower(): v for k, v in upstream.requests[0]["headers"].items()}
        assert "authorization" not in sent and sent["x-api-key"] == REAL_KEY


@pytest.mark.parametrize("token", ["", "wrong", REAL_KEY])
def test_wrong_token_is_refused_before_anything_is_forwarded(token):
    with proxy_pair() as (proxy, upstream):
        status, _, body = post(proxy, token=token)
        assert status == 401
        assert upstream.requests == []
        assert proxy.requests == 0
        assert REAL_KEY not in body


def test_only_the_messages_endpoints_exist():
    with proxy_pair() as (proxy, upstream):
        assert post(proxy, path="/v1/models")[0] == 404
        assert post(proxy, path="/v1/files")[0] == 404
        assert post(proxy, path="/v1/messages/batches")[0] == 404
        assert post(proxy, path=MESSAGES_PATH, method="GET")[0] == 404
        assert upstream.requests == []
        assert post(proxy, path=COUNT_TOKENS_PATH)[0] == 200
        assert proxy.requests == 0  # count_tokens is forwarded but is not a model call
        assert proxy.usage.cost_usd == 0


def test_only_the_pinned_model_may_be_called():
    with proxy_pair() as (proxy, upstream):
        status, _, body = post(proxy, model="claude-opus-5-5")
        assert status == 403 and MODEL in body
        assert upstream.requests == []


def test_usage_and_cost_are_counted_for_plain_and_streamed_responses():
    with proxy_pair() as (proxy, _):
        assert post(proxy)[0] == 200
        status, headers, body = post(proxy, stream=True)
        assert status == 200
        assert headers["content-type"] == "text/event-stream"
        assert "message_stop" in body  # the stream arrives whole
        usage = proxy.usage
        assert proxy.requests == 2
        assert usage.input_tokens == 2000
        assert usage.output_tokens == 4000
        assert usage.cost_usd == pytest.approx(2 * COST)
        assert [e["status"] for e in proxy.log] == [200, 200]


def test_cache_tokens_are_priced_at_their_own_rates():
    usage, write, read = usage_from_api(
        "anthropic",
        MODEL,
        {
            "input_tokens": 100,
            "output_tokens": 10,
            "cache_read_input_tokens": 1000,
            "cache_creation_input_tokens": 300,
            "cache_creation": {"ephemeral_5m_input_tokens": 200, "ephemeral_1h_input_tokens": 100},
        },
    )
    assert (usage.input_tokens, usage.output_tokens, write, read) == (1400, 10, 300, 1000)
    expected = (100 + 200 * 1.25 + 100 * 2.0 + 1000 * 0.1) * 0.10 + 10 * 0.50
    assert usage.cost_usd == pytest.approx(expected / 1_000_000)


def test_cost_budget_refuses_further_requests():
    with proxy_pair(Budget(max_cost_usd=COST)) as (proxy, upstream):
        assert post(proxy)[0] == 200
        status, _, body = post(proxy)
        assert status == 400 and "budget_cost" in body
        assert proxy.refused_reason == "budget_cost"
        assert len(upstream.requests) == 1
        assert proxy.usage.cost_usd == pytest.approx(COST)


def test_output_token_budget_refuses_further_requests():
    with proxy_pair(Budget(max_output_tokens=2000)) as (proxy, upstream):
        assert post(proxy, stream=True)[0] == 200
        assert post(proxy)[0] == 400
        assert proxy.refused_reason == "budget_tokens"
        assert len(upstream.requests) == 1


def test_wall_clock_budget_refuses_further_requests():
    now = [0.0]
    with proxy_pair(Budget(max_wall_clock_s=60), clock=lambda: now[0]) as (proxy, upstream):
        now[0] = 500.0
        proxy.begin()  # the clock starts when the agent starts, not when the proxy does
        now[0] = 559.0
        assert post(proxy)[0] == 200
        now[0] = 561.0
        assert post(proxy)[0] == 400
        assert proxy.refused_reason == "timeout"
        assert len(upstream.requests) == 1


@pytest.mark.parametrize("stream", [False, True])
def test_nothing_coming_back_can_carry_the_real_key(stream):
    with proxy_pair() as (proxy, _):
        status, headers, body = post(proxy, stream=stream)
        assert status == 200
        assert "x-echoed-key" not in headers and "set-cookie" not in headers
        assert headers["request-id"] == "req_fake_1"
        assert REAL_KEY not in body and REDACTED in body
        assert REAL_KEY not in json.dumps(headers)


def test_upstream_failure_is_a_502_without_the_key():
    proxy = BuildProxy(
        api_key=REAL_KEY, model=MODEL, budget=Budget(), upstream_url="http://127.0.0.1:1"
    )
    with proxy:
        status, _, body = post(proxy)
    assert status == 502 and REAL_KEY not in body


def test_proxy_refuses_an_unpriced_model_and_hides_its_secrets():
    with pytest.raises(KeyError):
        BuildProxy(api_key=REAL_KEY, model="claude-latest", budget=Budget())
    with proxy_pair() as (proxy, _):
        assert REAL_KEY not in repr(proxy) and proxy.token not in repr(proxy)
        assert proxy.scrub(f"a {REAL_KEY} b {proxy.token}") == f"a {REDACTED} b {REDACTED}"
        assert proxy.token != REAL_KEY
