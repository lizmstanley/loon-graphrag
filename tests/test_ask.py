import json

import pytest
from conftest import FakeModelClient, make_passage

from loon_graphrag.ask import (
    NOT_FOUND,
    Claim,
    answer,
    format_answer,
    parse_reply,
    render,
    schema,
)
from loon_graphrag.model_client import Usage
from loon_graphrag.model_replies import CORRECTION, CheckedModel, InvalidReplyError

GULL = make_passage(
    "1984-4-p55-0",
    "The first Lesser Black-backed Gull for Minnesota was seen at Duluth.",
    year=1984,
    issue=4,
    printed_page=240,
    heading="Lesser Black-backed Gull",
)
LATER = make_passage(
    "1998-1-p63-0",
    "A first-year Lesser Black-backed Gull in Isanti County.",
    year=1998,
    issue=1,
    printed_page=63,
)
IDS = frozenset({GULL.id, LATER.id})
QUESTION = "When was the first Lesser Black-backed Gull in Minnesota?"


def reply(*claims, answered=None):
    items = [{"statement": text, "passages": list(ids)} for text, ids in claims]
    return json.dumps({"answered": bool(claims) if answered is None else answered, "claims": items})


def test_parse_reply_reads_each_claim_and_its_passages():
    text = reply(("Seen at Duluth.", [GULL.id, GULL.id]), (" Later in Isanti. ", [LATER.id]))
    assert parse_reply(text, IDS) == (
        Claim("Seen at Duluth.", (GULL.id,)),
        Claim("Later in Isanti.", (LATER.id,)),
    )


def test_a_reply_that_the_passages_dont_answer_has_no_claims():
    assert parse_reply(reply(), IDS) == ()


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (None, "no reply text"),
        ("not json", "not JSON"),
        (json.dumps({"answered": True}), 'only "answered" and "claims"'),
        (json.dumps({"answered": "yes", "claims": []}), '"answered" is not true or false'),
        (reply(("Seen at Duluth.", ["1984-4-p99-0"])), "'1984-4-p99-0' is not the ID"),
        (reply(("Seen at Duluth.", [])), "cites no passage"),
        (reply(("  ", [GULL.id])), "no statement"),
        (reply(("Seen at Duluth.", [{"id": GULL.id}])), "ID that is not text"),
        (json.dumps({"answered": True, "claims": [{"statement": "x"}]}), "exactly statement"),
        (reply(answered=True), "answered is true but there are no claims"),
        (reply(("Seen at Duluth.", [GULL.id]), answered=False), "answered is false"),
    ],
    ids=[
        "none",
        "not-json",
        "missing-field",
        "answered-type",
        "unknown-id",
        "no-passage",
        "blank-statement",
        "id-not-text",
        "claim-fields",
        "answered-empty",
        "not-answered-with-claims",
    ],
)
def test_parse_reply_rejects_what_breaks_the_rules(text, reason):
    with pytest.raises(InvalidReplyError, match=reason):
        parse_reply(text, IDS)


def test_schema_limits_cited_ids_to_the_passages_sent():
    claim = schema([GULL, LATER])["properties"]["claims"]["items"]
    assert claim["properties"]["passages"]["items"]["enum"] == [GULL.id, LATER.id]
    assert claim["additionalProperties"] is False


def test_render_sends_each_passage_under_its_id_and_citation():
    text = render(QUESTION, [GULL, LATER])
    assert text.startswith(f"Question: {QUESTION}\n\nPassages:\n\n[ID 1984-4-p55-0] *The Loon*")
    assert "Heading: Lesser Black-backed Gull\nThe first Lesser" in text
    assert "[ID 1998-1-p63-0] *The Loon* Vol. 70, No. 1 (1998), p. 63\nA first-year" in text


def test_a_reply_citing_a_passage_not_sent_is_retried_with_the_reason(tmp_path):
    bad = reply(("Seen at Duluth.", ["1984-4-p99-0"]))
    client = FakeModelClient(bad, reply(("Seen at Duluth.", [GULL.id])))
    result = answer(CheckedModel(client, tmp_path), lambda q: [GULL, LATER], QUESTION)
    assert result.claims == (Claim("Seen at Duluth.", (GULL.id,)),)
    assert result.usage == Usage(200, 20)
    retry = client.requests[1].turns
    assert [turn.role for turn in retry] == ["user", "assistant", "user"]
    reason = "'1984-4-p99-0' is not the ID of a passage sent"
    assert retry[2].text == CORRECTION.format(reason=reason)


def test_no_passages_answers_not_found_without_asking_the_model(tmp_path):
    client = FakeModelClient()
    result = answer(CheckedModel(client, tmp_path), lambda q: [], QUESTION)
    assert client.requests == []
    assert format_answer(result) == NOT_FOUND


def test_the_answer_cites_volume_and_page_numbered_by_first_citation(tmp_path):
    text = reply(("Later in Isanti.", [LATER.id]), ("Seen at Duluth.", [GULL.id, LATER.id]))
    model = CheckedModel(FakeModelClient(text), tmp_path)
    result = answer(model, lambda q: [GULL, LATER], QUESTION)
    assert format_answer(result) == (
        "Later in Isanti. [1]\n"
        "Seen at Duluth. [2, 1]\n"
        "\n"
        "[1] *The Loon* Vol. 70, No. 1 (1998), p. 63\n"
        "[2] *The Loon* Vol. 56, No. 4 (1984), p. 240"
    )


def test_passages_that_dont_answer_print_not_found(tmp_path):
    model = CheckedModel(FakeModelClient(reply()), tmp_path)
    result = answer(model, lambda q: [GULL], QUESTION)
    assert not result.is_answered
    assert format_answer(result) == NOT_FOUND
