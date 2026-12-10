import pytest

from loon_graphrag.pages import PageSource
from loon_graphrag.search import SearchResult
from loon_graphrag.search_questions import Question, QuestionKind
from loon_graphrag.search_scores import (
    TOP,
    Metrics,
    RankedPage,
    RunExistsError,
    RunLabelError,
    RunMismatchError,
    check_comparable,
    metrics,
    outcome,
    ranked_pages,
    read_run,
    report,
    run_path,
    run_questions,
    save_run,
    score_run,
    source_counts,
)
from loon_graphrag.sections import Section

HEADER = PageSource.HEADER
INFERRED = PageSource.INFERRED


def hit(printed_page, *, year=2018, source=HEADER, pdf_page=1, issue=4, position=0):
    return SearchResult(
        id=f"{year}-{issue}-p{pdf_page}-{position}",
        journal="The Loon",
        year=year,
        volume=year - 1928,
        issue=issue,
        pdf_page=pdf_page,
        printed_page=printed_page,
        page_source=source if printed_page else PageSource.NONE,
        section=Section.ARTICLE,
        heading=None,
        passage="",
        score=0.0,
    )


def question(pages, *, kind=QuestionKind.SPECIES_YEAR, year=2018):
    return Question(kind, "Canada Jay 2018", year, tuple(pages), ())


def test_chunks_from_one_page_count_once():
    ranked = ranked_pages([hit(141), hit(141), hit(142, source=INFERRED)])
    assert ranked == (RankedPage(90, 141, HEADER), RankedPage(90, 142, INFERRED))


def test_chunks_with_no_printed_page_collapse_by_pdf_page_of_their_file():
    ranked = ranked_pages(
        [
            hit(None, pdf_page=5),
            hit(None, pdf_page=5, position=1),
            hit(None, pdf_page=6),
            hit(None, pdf_page=5, issue=3),
        ]
    )
    assert ranked == (RankedPage(90, None, PageSource.NONE),) * 3


def test_ranked_pages_stop_at_the_top_ten():
    assert len(ranked_pages([hit(page) for page in range(1, 30)])) == TOP


def test_outcome_ranks_relevant_pages_after_collapsing():
    result = outcome(question([142, 150, 151]), [hit(141), hit(141), hit(142), hit(150)])
    assert result.ranks == (2, 3)
    assert result.recall == pytest.approx(2 / 3)
    assert result.reciprocal_rank == pytest.approx(1 / 2)


def test_a_page_in_another_volume_is_not_relevant():
    result = outcome(question([141]), [hit(141, year=2017)])
    assert (result.ranks, result.reciprocal_rank) == ((), 0.0)


def test_a_chunk_with_no_printed_page_is_never_relevant():
    result = outcome(question([5]), [hit(None, pdf_page=5)])
    assert result.ranks == ()


def account(first_page, last_page, *, species="gull"):
    return SearchResult(
        id=f"account-2017-winter-{species}",
        journal="The Loon",
        year=2018,
        volume=90,
        issue=4,
        pdf_page=None,
        printed_page=first_page,
        page_source=PageSource.REPORT,
        section=Section.SEASONAL_REPORT,
        heading=species,
        passage="",
        score=0.0,
        report="Winter 2017",
        last_page=last_page,
    )


def taxa_of(name):
    return frozenset({"Canada Jay"}) if name in ("Canada Jay", "Gray Jay") else frozenset()


def species_question(pages):
    rows = ({"species": "Gray Jay", "year": 2018},)
    return Question(QuestionKind.SPECIES_SEASON, "Canada Jay Winter 2017", 2018, pages, rows)


def test_each_account_ranks_on_its_own_and_counts_when_its_report_holds_a_page():
    found = outcome(
        species_question((150,)),
        [
            account(140, 149, species="Gray Jay"),
            account(140, 160, species="Canada Jay"),
            hit(150),
            account(140, 160, species="Canada Jay"),
        ],
        taxa_of,
    )
    assert [(p.page, p.last_page, p.source) for p in found.ranked] == [
        (140, 149, PageSource.REPORT),
        (140, 160, PageSource.REPORT),
        (150, None, HEADER),
    ]
    assert found.ranks == (2, 3)


def test_an_account_of_another_species_does_not_count():
    found = outcome(species_question((150,)), [account(140, 160, species="Mallard")], taxa_of)
    assert found.ranks == ()


def test_recall_counts_each_relevant_page_once():
    jay = account(140, 160, species="Canada Jay")
    found = outcome(species_question((150, 151, 170)), [jay, hit(150)], taxa_of)
    assert found.ranks == (1, 2)
    assert found.recall == pytest.approx(2 / 3)


def test_metrics_average_over_questions():
    outcomes = [
        outcome(question([141]), [hit(141)]),
        outcome(question([141, 142]), [hit(100), hit(142)]),
        outcome(question([141]), [hit(100)]),
    ]
    assert metrics(outcomes) == Metrics(
        queries=3,
        hit_at_1=pytest.approx(1 / 3),
        hit_at_10=pytest.approx(2 / 3),
        recall_at_10=pytest.approx((1 + 0.5 + 0) / 3),
        mrr_at_10=pytest.approx((1 + 0.5 + 0) / 3),
    )


def test_scopes_split_years_journals_and_kinds():
    outcomes = [
        outcome(question([141], year=2018), [hit(141)]),
        outcome(question([20], kind=QuestionKind.ARTICLE, year=1957), [hit(30, year=1957)]),
    ]
    run = score_run(outcomes, "set", tune_years={1957}, label=None)
    hits = {scope: m.hit_at_1 for scope, m in run.metrics.items()}
    assert hits == {
        "all": 0.5,
        "held-out years": 1.0,
        "tuning years": 0.0,
        "The Flicker": 0.0,
        "The Loon": 1.0,
        "article": 0.0,
        "article / The Flicker": 0.0,
        "article / tuning years": 0.0,
        "species-year": 1.0,
        "species-year / The Loon": 1.0,
        "species-year / held-out years": 1.0,
    }


def test_source_counts_report_inferred_pages_on_their_own():
    outcomes = [
        outcome(question([141, 142]), [hit(141), hit(142, source=INFERRED), hit(143)]),
        outcome(question([150]), [hit(151, source=INFERRED), hit(None)]),
    ]
    counts = source_counts(outcomes)
    assert {s: (c.pages, c.relevant) for s, c in counts.items()} == {
        HEADER: (2, 1),
        INFERRED: (2, 1),
        PageSource.NONE: (1, 0),
        PageSource.REPORT: (0, 0),
    }


def test_run_questions_searches_each_query():
    asked = []

    def searcher(query):
        asked.append(query)
        return [hit(141)]

    questions = [question([141]), question([142])]
    outcomes = run_questions(questions, searcher)
    assert asked == ["Canada Jay 2018", "Canada Jay 2018"]
    assert [o.ranks for o in outcomes] == [(1,), ()]


def test_report_shows_the_change_since_an_earlier_run():
    earlier = score_run([outcome(question([141]), [hit(100)])], "set", set(), "before")
    now = score_run([outcome(question([141]), [hit(141)])], "set", set(), "after")
    lines = report(now, earlier)
    [all_line] = [line for line in lines if line.startswith("all ")]
    assert "1.000 (+1.000)" in all_line


@pytest.mark.parametrize("label", ["../escape", ".hidden", "a/b", ""])
def test_a_label_must_be_a_plain_file_name(tmp_path, label):
    with pytest.raises(RunLabelError):
        run_path(tmp_path, label)


def test_a_saved_run_reads_back_and_is_never_overwritten(tmp_path):
    outcomes = [outcome(question([141]), [hit(141, source=INFERRED)])]
    run = score_run(outcomes, "set-a", {1957, 1964}, "baseline")
    path = run_path(tmp_path / "runs", "baseline")
    save_run(path, run, outcomes, "loon-chunks")
    assert read_run(path) == run
    with pytest.raises(RunExistsError):
        save_run(path, run, outcomes, "loon-chunks")


@pytest.mark.parametrize(
    ("set_id", "tune_years", "difference"),
    [
        pytest.param("set-b", {1957}, "questions", id="other questions"),
        pytest.param("set-a", {1964}, "tuning years", id="other tuning years"),
    ],
)
def test_runs_that_differ_do_not_compare(set_id, tune_years, difference):
    earlier = score_run([outcome(question([141]), [hit(141)])], "set-a", {1957}, "baseline")
    check_comparable("set-a", {1957}, earlier)
    with pytest.raises(RunMismatchError) as raised:
        check_comparable(set_id, tune_years, earlier)
    assert raised.value.difference == difference


def test_an_account_of_any_species_counts_for_a_question_about_a_whole_report():
    rows = ({"year": 2017, "season": "Winter", "issue": 2018, "first": 140, "last": 160},)
    report = Question(
        QuestionKind.SEASONAL_REPORT, "Winter 2017 seasonal report", 2018, (150,), rows
    )
    found = outcome(report, [account(140, 160, species="Mallard")], taxa_of)
    assert found.ranks == (1,)


def test_without_species_names_any_account_counts():
    found = outcome(species_question((150,)), [account(140, 160, species="Mallard")])
    assert found.ranks == (1,)
