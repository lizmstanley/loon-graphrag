import json
from collections import deque

import pytest
from conftest import chunk_row, write_jsonl

from loon_graphrag.articles import Article, ChunkText, group_articles
from loon_graphrag.issue import Issue
from loon_graphrag.model_client import ModelReply, ModelRequest, Usage, cost
from loon_graphrag.subjects import (
    CORRECTION,
    MAX_ATTEMPTS,
    HeldOutExampleError,
    InvalidReplyError,
    NoValidReplyError,
    RecordKind,
    Subject,
    SubjectFinder,
    find_subjects,
    load_examples,
    parse_reply,
    render,
    request,
    schema,
)

ISSUE = Issue(2018, 4)


class FakeModelClient:
    """Returns scripted replies in order and records each request."""

    def __init__(self, *texts, model="fake-model"):
        self.replies = deque(texts)
        self.requests: list[ModelRequest] = []
        self._model = model

    @property
    def model(self):
        return self._model

    def complete(self, request):
        self.requests.append(request)
        return ModelReply(self.replies.popleft(), Usage(100, 10))


def article(candidates=("Merlin", "Mallard"), heading="A Merlin Nest"):
    chunks = (
        ChunkText("2018-4-p5-0", ISSUE, 141, heading, "A Merlin nested in a spruce."),
        ChunkText("2018-4-p5-1", ISSUE, 141, heading, "Mallards swam nearby."),
        ChunkText("2018-4-p6-0", ISSUE, 142, heading, "Three young fledged."),
    )
    return Article("2018-4-p5-0", ISSUE, heading, 141, 142, chunks, tuple(candidates))


def reply(*subjects):
    return json.dumps({"subjects": list(subjects)})


def subject(species, kinds=("nesting",), counties=("Hennepin",), page=141):
    return {
        "species": species,
        "page": page,
        "record_kinds": list(kinds),
        "counties": list(counties),
    }


MERLIN = reply(subject("Merlin"))


def test_parse_reply_reads_subjects():
    text = reply(subject("Merlin", ("nesting", "behavior"), (" Cook ", ""), page=142))
    assert parse_reply(text, article()) == (
        Subject("Merlin", 142, (RecordKind.NESTING, RecordKind.BEHAVIOR), ("Cook",)),
    )
    assert parse_reply(reply(), article()) == ()


def test_a_species_can_be_the_subject_of_notes_on_two_pages():
    text = reply(subject("Merlin", page=141), subject("Merlin", page=142))
    assert [(s.species, s.page) for s in parse_reply(text, article())] == [
        ("Merlin", 141),
        ("Merlin", 142),
    ]


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (None, "no reply text"),
        ("not json", "not JSON"),
        (json.dumps({"subjects": [], "notes": "x"}), 'only "subjects"'),
        (json.dumps({"subjects": {}}), "not a list"),
        (reply(subject("Blue Jay")), "'Blue Jay' is not a candidate"),
        (reply(subject("Merlin", ("first_county_record",))), "unknown record kind"),
        (reply(subject("Merlin", counties=(3,))), "counties is not a list of strings"),
        (reply(subject(["Merlin"])), r"\['Merlin'\] is not a candidate"),
        (reply(subject("Merlin", page=143)), "143 is not a page of the article"),
        (reply(subject("Merlin", page="141")), "'141' is not a page"),
        (reply({"species": "Merlin"}), "exactly species"),
        (reply(subject("Merlin"), subject("Merlin")), "named twice on one page"),
    ],
    ids=[
        "none",
        "not-json",
        "extra-field",
        "not-list",
        "not-candidate",
        "kind",
        "counties",
        "species-list",
        "page-outside",
        "page-string",
        "missing",
        "twice",
    ],
)
def test_parse_reply_rejects_what_breaks_the_schema(text, reason):
    with pytest.raises(InvalidReplyError, match=reason):
        parse_reply(text, article())


def test_schema_limits_species_to_the_candidates_and_pages_to_the_article():
    items = schema(article())["properties"]["subjects"]["items"]
    assert items["properties"]["species"]["enum"] == ["Merlin", "Mallard"]
    assert items["properties"]["page"]["enum"] == [141, 142]
    assert items["additionalProperties"] is False
    assert "first_state_record" in items["properties"]["record_kinds"]["items"]["enum"]


def test_render_cites_the_article_and_marks_each_page():
    text = render(article())
    assert text.splitlines()[:4] == [
        "Journal: The Loon, volume 90, issue 4 (2018)",
        "Pages: 141-142",
        "Heading: A Merlin Nest",
        "Candidate species: Merlin; Mallard",
    ]
    assert text.count("[p. 141]") == 1
    assert text.index("[p. 142]") > text.index("Mallards swam") > text.index("[p. 141]")


def test_a_split_note_is_sent_under_its_title_with_subjects_tied_to_the_heading():
    chunks = [
        ChunkText("2018-4-p5-0", ISSUE, 141, "Notes", "* * *\n\nRUFF AT ELKTON - A Ruff fed."),
        ChunkText("2018-4-p5-1", ISSUE, 141, "Notes", "* * *\n\nMERLIN AT ELKTON - A Merlin."),
    ]
    tagged = {"2018-4-p5-0": ("Ruff",), "2018-4-p5-1": ("Merlin",)}
    notes = group_articles(chunks, tagged, {}).articles
    sent = request(notes[1], ())
    assert "Heading: MERLIN AT ELKTON" in sent.turns[-1].text
    assert "A Ruff fed" not in sent.turns[-1].text
    assert "the heading names it or the article is mainly about it" in sent.system
    assert "the birds of a trip or a day's list" in sent.system


def test_render_leaves_out_an_unknown_issue():
    unknown = Article("2018-p5-0", Issue(2018), "A Merlin Nest", 141, 141, (), ("Merlin",))
    assert render(unknown).splitlines()[0] == "Journal: The Loon, volume 90 (2018)"


def test_an_invalid_reply_is_retried_with_the_reason(tmp_path):
    client = FakeModelClient(reply(subject("Blue Jay")), MERLIN)
    answer = SubjectFinder(client, tmp_path).answer(article())
    assert [s.species for s in answer.subjects] == ["Merlin"]
    assert answer.usage == Usage(200, 20)
    retry = client.requests[1].turns
    assert [turn.role for turn in retry] == ["user", "assistant", "user"]
    assert retry[1].text == reply(subject("Blue Jay"))
    assert retry[2].text == CORRECTION.format(reason="'Blue Jay' is not a candidate species")


def test_a_reply_with_no_text_sends_the_first_request_again(tmp_path):
    client = FakeModelClient(None, MERLIN)
    SubjectFinder(client, tmp_path).answer(article())
    assert client.requests[1] == client.requests[0]


def test_no_valid_reply_after_every_attempt_raises_with_the_tokens_spent(tmp_path):
    client = FakeModelClient(*["nope"] * MAX_ATTEMPTS)
    with pytest.raises(NoValidReplyError) as raised:
        SubjectFinder(client, tmp_path).answer(article())
    assert raised.value.usage == Usage(100 * MAX_ATTEMPTS, 10 * MAX_ATTEMPTS)
    assert raised.value.reason == "not JSON"
    assert list(tmp_path.iterdir()) == []


def test_a_valid_reply_is_cached_so_a_rerun_calls_no_model(tmp_path):
    SubjectFinder(FakeModelClient("nope", MERLIN), tmp_path).answer(article())
    rerun = FakeModelClient()
    answer = SubjectFinder(rerun, tmp_path).answer(article())
    assert rerun.requests == []
    assert answer.is_cached
    assert answer.usage == Usage(200, 20)
    assert [s.species for s in answer.subjects] == ["Merlin"]


def test_the_cache_key_changes_with_the_model_and_the_text(tmp_path):
    SubjectFinder(FakeModelClient(MERLIN), tmp_path).answer(article())
    other_model = FakeModelClient(MERLIN, model="other")
    SubjectFinder(other_model, tmp_path).answer(article())
    other_text = FakeModelClient(MERLIN)
    SubjectFinder(other_text, tmp_path).answer(article(heading="A Merlin Nest in Duluth"))
    assert (len(other_model.requests), len(other_text.requests)) == (1, 1)
    assert len(list(tmp_path.glob("*.json"))) == 3


def example_row(year, answer=None):
    return {
        "year": year,
        "issue": 2,
        "heading": "A Loon Note",
        "first_page": 30,
        "last_page": 30,
        "candidates": ["Common Loon"],
        "text": "A loon nested.",
        "answer": answer or {"subjects": [subject("Common Loon", page=30)]},
    }


def test_examples_come_before_the_article(tmp_path):
    path = write_jsonl(tmp_path / "examples.jsonl", [example_row(1957)])
    examples = load_examples(path, {1957})
    turns = request(article(), examples).turns
    assert [turn.role for turn in turns] == ["user", "assistant", "user"]
    assert turns[0].text.startswith("Journal: The Flicker, volume 29, issue 2 (1957)")
    assert json.loads(turns[1].text) == {"subjects": [subject("Common Loon", page=30)]}
    assert turns[2].text == render(article())


def test_an_example_from_a_held_out_year_is_refused(tmp_path):
    path = write_jsonl(tmp_path / "examples.jsonl", [example_row(1957), example_row(1958)])
    with pytest.raises(HeldOutExampleError) as raised:
        load_examples(path, {1957})
    assert (raised.value.line, raised.value.year) == (2, 1958)


def test_an_example_answer_must_follow_its_schema(tmp_path):
    bad = example_row(1957, {"subjects": [subject("Merlin", page=30)]})
    path = write_jsonl(tmp_path / "examples.jsonl", [bad])
    with pytest.raises(InvalidReplyError, match="not a candidate"):
        load_examples(path, {1957})


def tag_row(chunk_id, *species):
    return {"chunk_id": chunk_id, "species": [{"species": name} for name in species]}


def test_find_subjects_writes_a_record_per_article(tmp_path):
    chunks, tags, out = tmp_path / "chunks", tmp_path / "tags", tmp_path / "out"
    chunks.mkdir()
    tags.mkdir()
    rows = [
        chunk_row("2018-4-p5-0", "A Merlin nested.", printed_page=141),
        chunk_row("2018-4-p6-0", "Club news.", printed_page=142),
        chunk_row("2018-4-p7-0", "A Mallard.", printed_page=143),
    ]
    rows[1]["heading"] = "Club News"
    rows[2]["heading"] = "A Mallard"
    write_jsonl(chunks / "2018-4.jsonl", rows)
    write_jsonl(
        tags / "2018-4.jsonl",
        [
            tag_row("2018-4-p5-0", "Merlin"),
            tag_row("2018-4-p6-0"),
            tag_row("2018-4-p7-0", "Mallard"),
        ],
    )
    client = FakeModelClient(MERLIN, *["nope"] * MAX_ATTEMPTS)
    finder = SubjectFinder(client, tmp_path / "cache")
    [run] = find_subjects(chunks, tags, out, {}, finder, client.model)
    records = [json.loads(line) for line in (out / "2018-4.jsonl").read_text().splitlines()]
    assert [(r["heading"], r["status"]) for r in records] == [
        ("Field Notes", "answered"),
        ("Club News", "no_candidates"),
        ("A Mallard", "failed"),
    ]
    assert records[0]["subjects"] == [subject("Merlin")]
    assert (records[0]["volume"], records[0]["first_page"], records[0]["cached"]) == (
        90,
        141,
        False,
    )
    assert records[2]["error"] == "not JSON"
    assert (run.articles, run.sent, run.failed) == (3, 2, 1)
    assert run.spent == run.fresh == Usage(100 * (1 + MAX_ATTEMPTS), 10 * (1 + MAX_ATTEMPTS))

    rerun_client = FakeModelClient("nope", reply(subject("Mallard", page=143)))
    rerun = SubjectFinder(rerun_client, tmp_path / "cache")
    [again] = find_subjects(chunks, tags, out, {}, rerun, rerun_client.model)
    assert len(rerun_client.requests) == 2
    assert again.failed == 0
    assert again.spent == Usage(200, 20)
    assert again.fresh == Usage(300, 30)


def test_cost_is_known_only_for_priced_models():
    assert cost("claude-haiku-5-5", Usage(1_000_000, 1_000_000)) == pytest.approx(0.60)
    assert cost("fake-model", Usage(1, 1)) is None
