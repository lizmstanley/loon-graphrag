import json

import pytest
from conftest import FakeModelClient

from loon_graphrag.model_client import ModelRequest, Turn, Usage
from loon_graphrag.model_replies import (
    MAX_ATTEMPTS,
    CheckedModel,
    InvalidReplyError,
    NoValidReplyError,
)

REQUEST = ModelRequest("Answer in JSON.", (Turn("user", "Which bird?"),), {"type": "object"})


def parse_bird(text):
    if text is None or not text.startswith("{"):
        raise InvalidReplyError("not JSON")
    return json.loads(text)["bird"]


def test_the_cache_file_name_stays_the_hash_earlier_runs_wrote(tmp_path):
    CheckedModel(FakeModelClient('{"bird": "Merlin"}'), tmp_path).ask(REQUEST, parse_bird, "q")
    [path] = tmp_path.iterdir()
    assert path.name == "1e70e8f111e2ee49e005ab162c8e257e0e01c3639f829e013731c3172c5df705.json"


def test_a_cached_reply_is_parsed_again_and_calls_no_model(tmp_path):
    CheckedModel(FakeModelClient("nope", '{"bird": "Merlin"}'), tmp_path).ask(
        REQUEST, parse_bird, "q"
    )
    rerun = FakeModelClient()
    reply = CheckedModel(rerun, tmp_path).ask(REQUEST, parse_bird, "q")
    assert (reply.value, reply.usage, reply.is_cached) == ("Merlin", Usage(200, 20), True)
    assert rerun.requests == []


def test_the_error_names_the_request_after_the_last_attempt(tmp_path):
    client = FakeModelClient(*["nope"] * MAX_ATTEMPTS)
    with pytest.raises(NoValidReplyError, match="which-bird: 3 invalid replies") as raised:
        CheckedModel(client, tmp_path).ask(REQUEST, parse_bird, "which-bird")
    assert raised.value.label == "which-bird"
    assert len(client.requests) == MAX_ATTEMPTS
