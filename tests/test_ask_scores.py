import json

import pytest
from conftest import FakeModelClient, article_row, chunk_row, make_passage, write_jsonl

from loon_graphrag.ask_scores import (
    AskKind,
    AskQuestion,
    AskQuestionFileError,
    JudgedClaim,
    build_questions,
    headline_kind,
    load_or_build,
    main,
    parse_verdict,
    report,
    result_row,
    score,
    score_question,
)
from loon_graphrag.model_client import Usage
from loon_graphrag.model_replies import MAX_ATTEMPTS, CheckedModel, InvalidReplyError


@pytest.mark.parametrize(
    ("headline", "kind"),
    [
        ("Minnesota's First Cassin's Finch", AskKind.FIRST_STATE_RECORD),
        ("First State Record Neotropic Cormorant", AskKind.FIRST_STATE_RECORD),
        ("First blue Grosbeak Specimen for Minnesota", None),
        ("First Gray-headed Junco Record for Minnesota", AskKind.UNUSUAL),
        ("First Minnesota Nesting of the Philadelphia Vireo", AskKind.NESTING),
        ("Green-winged Teal Brood in Whitewater Park", AskKind.NESTING),
        ("First Winter Record of the Dunlin in Minnesota", AskKind.UNUSUAL),
        ("First Red Phalarope for Minnesota Point", None),
        ("First Recovery of Bald Eagle Banded in Minnesota", None),
        ("Minnesota's First Wintering Savannah Sparrow", AskKind.UNUSUAL),
        ("First Adult Laughing Gull for Minnesota", None),
        ("First July Arctic Tern for Minnesota", None),
        ("Late Date for American Redstart", AskKind.UNUSUAL),
        ("Proceedings of the Club", None),
    ],
)
def test_headline_kind_keeps_only_headlines_that_state_a_checkable_fact(headline, kind):
    assert headline_kind(headline) is kind


@pytest.fixture
def folders(tmp_path):
    reference, chunks = tmp_path / "reference", tmp_path / "chunks"
    reference.mkdir()
    chunks.mkdir()
    write_jsonl(
        reference / "article_index.jsonl",
        [
            {**article_row("Ruff", "First Ruff for Minnesota", 20), "vol": 91},
            article_row("Ruff", "Minnesota's First Ruff", 141, "142"),
            article_row("Merlin", "Merlin Brood at Ely", 145),
            article_row("Merlin", "Merlin Nest in Duluth", 143),
            article_row("Mallard", "Late Mallard and Wood Duck", 144),
            article_row("Wood Duck", "Late Mallard and Wood Duck", 144),
            article_row("Snowy Owl", "Unusual Snowy Owl", 160),
            article_row("Merlin", "Club News", 145),
            {**article_row("Merlin", "Early Merlin", 30), "vol": 89},
        ],
    )
    write_jsonl(
        chunks / "2018-4.jsonl",
        [chunk_row(f"2018-4-p{page}-0", "Text.", printed_page=page) for page in range(141, 146)],
    )
    write_jsonl(
        chunks / "2017-1.jsonl",
        [chunk_row("2017-1-p3-0", "Text.", year=2017, issue=1, printed_page=30)],
    )
    write_jsonl(
        chunks / "2019-1.jsonl",
        [chunk_row("2019-1-p3-0", "Text.", year=2019, issue=1, printed_page=20)],
    )
    return reference, chunks


def test_questions_come_from_held_out_one_species_articles_whose_pages_are_extracted(folders):
    """The 2019 Ruff article asks the same question as the earlier 2018 one, so only 2018's
    stays. The two 2018 Merlin nesting articles ask one question over both their pages."""
    reference, chunks = folders
    assert build_questions(reference, chunks, {2017}, per_kind=5, seed=1) == (
        AskQuestion(
            AskKind.FIRST_STATE_RECORD,
            "When and where was the first Ruff found in Minnesota?",
            2018,
            (141, 142),
            "Minnesota's First Ruff",
        ),
        AskQuestion(
            AskKind.NESTING,
            "What did The Loon report in 2018 about Merlin nesting in Minnesota?",
            2018,
            (143, 145),
            "Merlin Nest in Duluth",
        ),
    )


def test_the_saved_set_is_reused_until_the_seed_or_tuning_years_change(folders, tmp_path):
    reference, chunks = folders
    path = tmp_path / "eval" / "ask_questions.json"
    built, is_built = load_or_build(path, reference, chunks, {2017}, 5, 1, is_regenerate=False)
    assert is_built
    reused, is_built = load_or_build(path, reference, chunks, {2017}, 5, 1, is_regenerate=False)
    assert (reused, is_built) == (built, False)
    _, is_built = load_or_build(path, reference, chunks, {2018}, 5, 1, is_regenerate=False)
    assert is_built


def test_a_file_that_is_not_a_question_set_is_refused(folders, tmp_path):
    reference, chunks = folders
    path = tmp_path / "ask_questions.json"
    path.write_text(json.dumps({"questions": []}), encoding="utf-8")
    with pytest.raises(AskQuestionFileError):
        load_or_build(path, reference, chunks, {2017}, 5, 1, is_regenerate=False)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (None, "no reply text"),
        ("yes", "not JSON"),
        (json.dumps({"supported": True, "why": "x"}), 'only "supported"'),
        (json.dumps({"supported": "yes"}), "not true or false"),
    ],
    ids=["none", "not-json", "extra-field", "not-bool"],
)
def test_parse_verdict_rejects_what_breaks_the_schema(text, reason):
    with pytest.raises(InvalidReplyError, match=reason):
        parse_verdict(text)


QUESTION = AskQuestion(
    AskKind.FIRST_STATE_RECORD,
    "When and where was the first Ruff found in Minnesota?",
    2018,
    (141, 142),
    "Minnesota's First Ruff",
)
IN_ARTICLE = make_passage("2018-4-p5-0", "Ruff.", year=2018, issue=4, printed_page=142)
ELSEWHERE = make_passage("2019-1-p2-0", "Ruff.", year=2019, issue=1, printed_page=12)


def claims_reply(*claims):
    items = [{"statement": text, "passages": [p.id]} for text, p in claims]
    return json.dumps({"answered": bool(claims), "claims": items})


def verdict(is_supported):
    return json.dumps({"supported": is_supported})


def test_an_answer_citing_the_article_is_correct_and_each_claim_is_judged(tmp_path):
    client = FakeModelClient(
        claims_reply(("A Ruff was at Elkton.", IN_ARTICLE), ("It was 1990.", ELSEWHERE)),
        verdict(True),
        verdict(False),
    )
    outcome = score_question(
        CheckedModel(client, tmp_path), lambda q: [ELSEWHERE, IN_ARTICLE], QUESTION
    )
    assert (outcome.is_retrieved, outcome.is_correct) == (True, True)
    assert [judged.is_supported for judged in outcome.claims] == [True, False]
    assert "Statement: It was 1990." in client.requests[2].turns[0].text
    assert "[ID 2019-1-p2-0]" in client.requests[2].turns[0].text
    assert "[ID 2018-4-p5-0]" not in client.requests[2].turns[0].text
    assert outcome.spent == outcome.fresh == Usage(300, 30)

    rerun = score_question(
        CheckedModel(FakeModelClient(), tmp_path), lambda q: [ELSEWHERE, IN_ARTICLE], QUESTION
    )
    assert (rerun.spent, rerun.fresh) == (Usage(0, 0), Usage(300, 30))


def test_an_answer_found_but_not_cited_is_retrieved_and_not_correct(tmp_path):
    client = FakeModelClient(claims_reply(("A Ruff in 2019.", ELSEWHERE)), verdict(True))
    outcome = score_question(
        CheckedModel(client, tmp_path), lambda q: [ELSEWHERE, IN_ARTICLE], QUESTION
    )
    assert (outcome.is_retrieved, outcome.is_correct) == (True, False)


def test_the_score_counts_shares_over_questions_and_judged_claims(tmp_path):
    model = CheckedModel(
        FakeModelClient(
            claims_reply(("A Ruff.", IN_ARTICLE), ("In 1990.", IN_ARTICLE)),
            verdict(True),
            *["nope"] * MAX_ATTEMPTS,
            claims_reply(),
            *["nope"] * MAX_ATTEMPTS,
        ),
        tmp_path,
    )
    nesting = AskQuestion(AskKind.NESTING, "Did Ruffs nest?", 2018, (150,), "Ruff Nest")
    unusual = AskQuestion(AskKind.UNUSUAL, "What unusual Ruff?", 2018, (142,), "Late Ruff")
    outcomes = [
        score_question(model, lambda q: [IN_ARTICLE], QUESTION),
        score_question(model, lambda q: [IN_ARTICLE], nesting),
        score_question(model, lambda q: [IN_ARTICLE], unusual),
    ]
    assert outcomes[0].claims[1] == JudgedClaim(outcomes[0].answer.claims[1], None)
    s = score(outcomes)
    assert (s.questions, s.retrieved, s.correct, s.not_found, s.failed) == (3, 2, 1, 1, 1)
    assert (s.claims, s.unsupported, s.unjudged) == (2, 0, 1)
    assert s.unsupported_share == 0.0
    assert report(outcomes)[1].split() == ["all", "3", "0.667", "0.333", "1", "1", "2", "0.000"]
    assert result_row(outcomes[2])["status"] == "failed"
    assert result_row(outcomes[0])["claims"][0] == {
        "statement": "A Ruff.",
        "citations": [IN_ARTICLE.citation],
        "supported": True,
    }


def test_a_passage_count_out_of_range_stops_before_any_work(tmp_path, capsys):
    with pytest.raises(SystemExit):
        main(["--size", "0", "--eval-dir", str(tmp_path)])
    assert "result count must be 1 to 100, got 0" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []
