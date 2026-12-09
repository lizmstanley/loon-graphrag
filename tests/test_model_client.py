import json

import httpx
import pytest

from loon_graphrag import model_client
from loon_graphrag.model_client import (
    ModelRequest,
    ModelServiceError,
    OpenAICompatibleModelClient,
    Turn,
    Usage,
)
from loon_graphrag.model_replies import CheckedModel, InvalidReplyError

SCHEMA = {
    "type": "object",
    "properties": {"bird": {"type": "string"}},
    "required": ["bird"],
    "additionalProperties": False,
}
REQUEST = ModelRequest("Answer in JSON.", (Turn("user", "Which bird?"),), SCHEMA)


def completion(content, finish_reason="stop", refusal=None):
    return {
        "choices": [
            {
                "message": {"role": "assistant", "content": content, "refusal": refusal},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {"prompt_tokens": 120, "completion_tokens": 8},
    }


class FakeServer:
    """Answers each request with the next scripted response and records the request."""

    def __init__(self, *responses: httpx.Response) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.responses.pop(0)


def client(server, base_url="http://localhost:11434/v1/", api_key=None):
    return OpenAICompatibleModelClient(
        "llama3.1:8b", base_url, api_key, transport=httpx.MockTransport(server)
    )


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(model_client.time, "sleep", lambda seconds: None)


def test_the_request_sends_the_turns_and_the_schema_as_a_chat_completion():
    server = FakeServer(httpx.Response(200, json=completion('{"bird": "Merlin"}')))
    reply = client(server, api_key="sk-test").complete(REQUEST)
    [sent] = server.requests
    assert str(sent.url) == "http://localhost:11434/v1/chat/completions"
    assert sent.headers["authorization"] == "Bearer sk-test"
    assert json.loads(sent.content) == {
        "model": "llama3.1:8b",
        "messages": [
            {"role": "system", "content": "Answer in JSON."},
            {"role": "user", "content": "Which bird?"},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "reply", "strict": True, "schema": SCHEMA},
        },
    }
    assert (reply.text, reply.usage) == ('{"bird": "Merlin"}', Usage(120, 8))


def test_a_local_server_gets_no_authorization_header():
    server = FakeServer(httpx.Response(200, json=completion("{}")))
    client(server).complete(REQUEST)
    assert "authorization" not in server.requests[0].headers


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(completion('{"bird": "Mer', finish_reason="length"), id="cut-off"),
        pytest.param(completion(None, refusal="I can't help with that."), id="refused"),
    ],
)
def test_a_cut_off_or_refused_reply_has_no_text(body):
    reply = client(FakeServer(httpx.Response(200, json=body))).complete(REQUEST)
    assert (reply.text, reply.usage) == (None, Usage(120, 8))


def test_a_rate_limit_is_retried_then_answered():
    server = FakeServer(
        httpx.Response(429, text="slow down"),
        httpx.Response(503, text="busy"),
        httpx.Response(200, json=completion('{"bird": "Merlin"}')),
    )
    assert client(server).complete(REQUEST).text == '{"bird": "Merlin"}'
    assert len(server.requests) == 3


def test_a_refused_key_fails_at_once_with_the_status():
    server = FakeServer(httpx.Response(401, text="Incorrect API key provided: sk-secret"))
    with pytest.raises(ModelServiceError, match="401: the key was refused") as raised:
        client(server).complete(REQUEST)
    assert raised.value.status == 401
    assert "sk-secret" not in str(raised.value)
    assert len(server.requests) == 1


def test_a_server_that_keeps_failing_stops_after_the_last_attempt():
    server = FakeServer(*[httpx.Response(500, text="down")] * model_client.HTTP_ATTEMPTS)
    with pytest.raises(ModelServiceError, match="500"):
        client(server).complete(REQUEST)
    assert len(server.requests) == model_client.HTTP_ATTEMPTS


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(httpx.Response(200, text="<html>not found</html>"), id="html"),
        pytest.param(httpx.Response(200, json={"error": "no such route"}), id="other-json"),
    ],
)
def test_a_reply_that_is_not_a_chat_completion_raises(response):
    with pytest.raises(ModelServiceError):
        client(FakeServer(response)).complete(REQUEST)


def parse_bird(text):
    if text is None:
        raise InvalidReplyError("no text")
    return json.loads(text)["bird"]


def test_two_services_serving_one_model_name_never_share_cached_replies(tmp_path):
    for url, bird in [
        ("http://localhost:11434/v1", "Merlin"),
        ("http://localhost:1234/v1", "Sora"),
    ]:
        server = FakeServer(httpx.Response(200, json=completion(json.dumps({"bird": bird}))))
        reply = CheckedModel(client(server, url), tmp_path).ask(REQUEST, parse_bird, "q")
        assert (reply.value, reply.is_cached) == (bird, False)
    assert len(list(tmp_path.iterdir())) == 2


def test_a_claude_reply_cached_before_other_services_existed_is_still_read(tmp_path):
    pytest.importorskip("anthropic")
    from loon_graphrag.model_client import AnthropicModelClient

    request = ModelRequest("Answer in JSON.", (Turn("user", "Which bird?"),), {"type": "object"})
    known = "56bfbb01c3e1921b7d6a11e72e6c9ab638e5b72a8afd249c750521ce4e8baa07.json"
    body = {"text": '{"bird": "Merlin"}', "input_tokens": 5, "output_tokens": 2}
    (tmp_path / known).write_text(json.dumps(body), encoding="utf-8")
    claude = AnthropicModelClient("claude-haiku-5-5", api_key="unused")
    reply = CheckedModel(claude, tmp_path).ask(request, parse_bird, "q")
    assert (reply.value, reply.is_cached) == ("Merlin", True)
