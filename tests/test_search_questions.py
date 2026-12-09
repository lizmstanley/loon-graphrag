import json
from functools import partial

import pytest
from conftest import AOU_ROWS, chunk_row, write_jsonl

from loon_graphrag.search_questions import (
    Question,
    QuestionKind,
    QuestionSetFileError,
    build_set,
    extracted_issues,
    extracted_pages,
    load_or_build,
    read_set,
    sample,
)
from loon_graphrag.species_names import load_names
from loon_graphrag.synonyms import CLEMENTS


def index_row(species, headline, page1, page2="", vol=90):
    """`page2` is a string in `article_index`, blank for a one-page note."""
    return {"species": species, "headline": headline, "vol": vol, "page1": page1, "page2": page2}


def species_row(species, year, first, last=None):
    return {"species": species, "year": year, "first": first, "last": last or first}


def report_row(season, year, published, first, last):
    return {"season": season, "year": year, "issue": published, "first": first, "last": last}


@pytest.fixture
def reference_dir(tmp_path):
    folder = tmp_path / "reference"
    folder.mkdir()
    write_jsonl(folder / "aou.jsonl", AOU_ROWS)
    write_jsonl(folder / CLEMENTS, [{"bird_name": "Mallard", "alpha": "Mallard"}])
    write_jsonl(
        folder / "article_index.jsonl",
        [
            index_row("Common Loon", "Loons on Rafts", 45, "47"),
            index_row("Mallard", "Loons on Rafts", 45, "46"),
            index_row("Mallard", "A Late Mallard", 50, "49"),
            index_row("Merlin", "Notes of Interest", 60),
            index_row("Merlin", "Notes of Interest", 61),
            index_row("Common Loon", "Minnesota Ornithological Records Committee", 85, "86"),
        ],
    )
    write_jsonl(
        folder / "species_pages.jsonl",
        [
            species_row("Canada Jay", 2018, 85, 86),
            species_row("Gray Jay", 2018, 90),
            species_row("Canada Jay", 1990, 22),
            species_row("Redpoll", 2018, 95),
            species_row("Duck", 2018, 85),
            species_row("Mallard", 0, 85),
            species_row("Mallard", 2018, 130),
            species_row("Merlin", 2018, 30),
            species_row("Common Gallinule", 1990, 25),
            species_row("Alder Flycatcher", 1990, 26),
        ],
    )
    write_jsonl(
        folder / "seasonal_report_pages.jsonl",
        [
            report_row("Winter", 2017, 2018, 84, 100),
            report_row("", 2017, 2018, 101, 110),
            report_row("Fall", 2017, 2018, 0, 0),
        ],
    )
    return folder


def write_chunks(folder, name, year, pages, source="header"):
    folder.mkdir(exist_ok=True)
    rows = [
        {**chunk_row(f"{name}-p{n}-0", "text", year=year, printed_page=page), "page_source": source}
        for n, page in enumerate(pages, start=1)
    ]
    write_jsonl(folder / f"{name}.jsonl", rows)


@pytest.fixture
def every_issue(tmp_path):
    """Chunks citing every page of 1990 (1-30) and 2018 (1-120)."""
    folder = tmp_path / "chunks"
    write_chunks(folder, "1990", 1990, range(1, 31))
    write_chunks(folder, "2018", 2018, range(1, 121))
    return folder


def queries(question_set, kind):
    return {q.query: q.pages for q in question_set.questions if q.kind is kind}


def build(reference_dir, chunk_dir, per_stratum=100):
    return build_set(reference_dir, load_names(reference_dir), chunk_dir, per_stratum, seed=1)


def test_articles_are_headlines_one_article_holds(reference_dir, every_issue):
    question_set = build(reference_dir, every_issue)
    assert queries(question_set, QuestionKind.ARTICLE) == {
        "Loons on Rafts": (45, 46, 47),
        "A Late Mallard": (50,),
    }


def test_an_article_keeps_its_index_rows_as_sources(reference_dir, every_issue):
    question_set = build(reference_dir, every_issue)
    [rafts] = [q for q in question_set.questions if q.query == "Loons on Rafts"]
    assert [row["species"] for row in rafts.sources] == ["Common Loon", "Mallard"]
    assert (rafts.year, rafts.volume) == (2018, 90)


def test_species_year_resolves_index_names_and_skips_groups(reference_dir, every_issue):
    question_set = build(reference_dir, every_issue)
    assert queries(question_set, QuestionKind.SPECIES_YEAR) == {
        "Canada Jay 2018": (85, 86, 90),
        "Canada Jay 1990": (22,),
        "Redpoll 2018": (95,),
        "Merlin 2018": (30,),
        "Common Gallinule 1990": (25,),
        "Alder Flycatcher 1990": (26,),
    }


def test_historical_names_ask_for_years_before_the_change(reference_dir, every_issue):
    asked = queries(build(reference_dir, every_issue), QuestionKind.HISTORICAL_NAME)
    assert asked["Gray Jay 1990"] == (22,)
    assert "Gray Jay 2018" not in asked
    assert asked["Common Redpoll 2018"] == (95,)


def test_historical_names_are_renamed_or_lumped_names(reference_dir, every_issue):
    asked = queries(build(reference_dir, every_issue), QuestionKind.HISTORICAL_NAME)
    assert {query.rsplit(" ", 1)[0] for query in asked} == {
        "Gray Jay",
        "Common Redpoll",
        "Hoary Redpoll",
        "Florida Gallinule",
    }


def test_seasonal_reports_cite_the_publication_volume(reference_dir, every_issue):
    question_set = build(reference_dir, every_issue)
    [report] = [q for q in question_set.questions if q.kind is QuestionKind.SEASONAL_REPORT]
    assert (report.query, report.year, report.pages) == (
        "Winter 2017 seasonal report",
        2018,
        tuple(range(84, 101)),
    )


def test_species_season_keeps_the_species_pages_inside_the_report(reference_dir, every_issue):
    question_set = build(reference_dir, every_issue)
    assert queries(question_set, QuestionKind.SPECIES_SEASON) == {
        "Canada Jay Winter 2017": (85, 86, 90),
        "Redpoll Winter 2017": (95,),
    }


def test_questions_on_pages_no_chunk_cites_are_dropped_and_counted(reference_dir, tmp_path):
    write_chunks(tmp_path / "chunks", "2018-4", 2018, range(80, 121))
    question_set = build(reference_dir, tmp_path / "chunks")
    assert question_set.issues == ("2018-4",)
    assert set(queries(question_set, QuestionKind.ARTICLE)) == set()
    assert set(queries(question_set, QuestionKind.SPECIES_YEAR)) == {
        "Canada Jay 2018",
        "Redpoll 2018",
    }
    assert question_set.dropped == {
        QuestionKind.ARTICLE: 2,
        QuestionKind.SPECIES_YEAR: 5,
        QuestionKind.HISTORICAL_NAME: 2,
        QuestionKind.SEASONAL_REPORT: 0,
        QuestionKind.SPECIES_SEASON: 0,
    }


def test_extracted_pages_are_the_header_and_inferred_pages_chunks_cite(tmp_path):
    write_chunks(tmp_path, "2018-4", 2018, [141, 142])
    write_chunks(tmp_path, "2018-3", 2018, [120], source="inferred")
    write_chunks(tmp_path, "1957", 1957, [91], source="none")
    write_chunks(tmp_path, "1936-2", 1936, [None])
    assert extracted_pages(tmp_path) == {(2018, 141), (2018, 142), (2018, 120)}


def test_extracted_issues_come_from_chunk_file_names(tmp_path):
    for name in ("2018-4.jsonl", "1935.jsonl", "notes.txt"):
        (tmp_path / name).write_text("")
    assert extracted_issues(tmp_path) == ("1935", "2018-4")


def test_extracted_issues_needs_chunk_files(tmp_path):
    with pytest.raises(FileNotFoundError):
        extracted_issues(tmp_path)


def question(kind, year, n):
    return Question(kind, f"q{year}-{n}", year, (1,), ())


def test_sample_caps_each_kind_and_decade():
    questions = [question(QuestionKind.ARTICLE, year, n) for year in (1955, 1962) for n in range(5)]
    questions.append(question(QuestionKind.SPECIES_YEAR, 1955, 0))
    chosen = sample(questions, 2, seed=7)
    strata = [(q.kind, q.decade) for q in chosen]
    assert sorted(strata) == [
        (QuestionKind.ARTICLE, 1950),
        (QuestionKind.ARTICLE, 1950),
        (QuestionKind.ARTICLE, 1960),
        (QuestionKind.ARTICLE, 1960),
        (QuestionKind.SPECIES_YEAR, 1950),
    ]


def test_sample_is_the_same_for_the_same_seed():
    questions = [question(QuestionKind.ARTICLE, 1955, n) for n in range(50)]
    assert sample(questions, 5, seed=3) == sample(questions, 5, seed=3)
    assert sample(questions, 5, seed=3) != sample(questions, 5, seed=4)


def test_a_stored_set_is_reused_for_the_same_issues(reference_dir, tmp_path, every_issue):
    path = tmp_path / "eval" / "questions.json"
    names = partial(load_names, reference_dir)
    first, is_built = load_or_build(
        path, reference_dir, names, every_issue, 5, 1, is_regenerate=False
    )
    assert is_built

    def no_dictionary():
        raise AssertionError("a reused set needs no names")

    again, is_built = load_or_build(
        path, reference_dir, no_dictionary, every_issue, 5, 1, is_regenerate=False
    )
    assert (again, is_built) == (first, False)
    assert again.set_id == first.set_id


@pytest.mark.parametrize(
    ("is_new_file", "is_regenerate", "issues"),
    [
        pytest.param(True, False, ("1990", "2018"), id="chunk files changed"),
        pytest.param(False, True, ("1990",), id="asked to regenerate"),
    ],
)
def test_a_stored_set_is_rebuilt(reference_dir, tmp_path, is_new_file, is_regenerate, issues):
    path = tmp_path / "questions.json"
    names = partial(load_names, reference_dir)
    chunk_dir = tmp_path / "chunks"
    write_chunks(chunk_dir, "1990", 1990, range(1, 31))
    load_or_build(path, reference_dir, names, chunk_dir, 5, 1, is_regenerate=False)
    if is_new_file:
        write_chunks(chunk_dir, "2018", 2018, range(1, 121))
    rebuilt, is_built = load_or_build(
        path, reference_dir, names, chunk_dir, 5, 1, is_regenerate=is_regenerate
    )
    assert is_built
    assert read_set(path).issues == issues == rebuilt.issues


def test_a_file_that_is_not_a_question_set_is_refused(tmp_path):
    path = tmp_path / "questions.json"
    path.write_text(json.dumps({"issues": []}))
    with pytest.raises(QuestionSetFileError):
        read_set(path)
