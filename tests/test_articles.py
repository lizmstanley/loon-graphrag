import pytest
from conftest import chunk_row, write_jsonl

from loon_graphrag.articles import ChunkText, group_articles, issue_files, read_chunks
from loon_graphrag.issue import Issue

ISSUE = Issue(2018, 4)


def chunk(n, heading, page=141, text="text"):
    return ChunkText(f"2018-4-p{n}-0", ISSUE, page, heading, text)


def test_a_new_heading_starts_an_article_that_runs_over_its_pages():
    chunks = [
        chunk(1, "Roseate Spoonbill in Bloomington", 141),
        chunk(2, "Roseate Spoonbill in Bloomington", 142),
        chunk(3, "Notes of Interest", 142),
        chunk(4, "Notes of Interest", 143),
    ]
    grouping = group_articles(chunks, {}, {})
    assert [(a.heading, a.first_page, a.last_page) for a in grouping.articles] == [
        ("Roseate Spoonbill in Bloomington", 141, 142),
        ("Notes of Interest", 142, 143),
    ]
    assert grouping.articles[1].article_id == "2018-4-p3-0"
    assert [c.chunk_id for c in grouping.articles[1].chunks] == ["2018-4-p3-0", "2018-4-p4-0"]


@pytest.mark.parametrize("part", ["Literature Cited", "METHODS", "Acknowledgments", "Results."])
def test_an_article_part_heading_stays_in_its_article(part):
    chunks = [chunk(1, "Loons on Lake Vermilion", 141), chunk(2, part, 144)]
    grouping = group_articles(chunks, {}, {})
    assert [(a.heading, a.last_page) for a in grouping.articles] == [
        ("Loons on Lake Vermilion", 144)
    ]


def test_a_title_whose_only_text_is_by_runs_on_under_the_author_heading():
    chunks = [
        chunk(1, "Sharp-tailed Grouse in Minnesota", 92, "by"),
        chunk(2, "An Author", 92, "The grouse danced."),
        chunk(3, "An Author", 94, "More grouse."),
        chunk(4, "Notes of Interest", 95, "by the lake"),
    ]
    grouping = group_articles(chunks, {}, {})
    assert [(a.heading, a.last_page, len(a.chunks)) for a in grouping.articles] == [
        ("Sharp-tailed Grouse in Minnesota", 94, 3),
        ("Notes of Interest", 95, 1),
    ]


def test_seasonal_report_index_and_unpaged_runs_are_left_out_and_counted():
    chunks = [
        chunk(1, "Front Cover", None),
        chunk(2, "The Fall Season", 150),
        chunk(3, "A Merlin Nest", 160),
        chunk(4, "Index to Volume 90", 200),
    ]
    grouping = group_articles(chunks, {}, {2018: (range(148, 159),)})
    assert [a.heading for a in grouping.articles] == ["A Merlin Nest"]
    assert (grouping.unpaged, grouping.seasonal, grouping.printed_index) == (1, 1, 1)


def test_an_article_keeps_its_text_on_a_seasonal_reports_first_page():
    chunks = [
        chunk(1, "Birding by Chance", 147),
        chunk(2, "Birding by Chance", 148, "The last paragraph."),
        chunk(3, "The Fall Season", 148),
        chunk(4, "Birding by Chance", 149, "Report text under a missed heading."),
    ]
    grouping = group_articles(chunks, {}, {2018: (range(148, 159),)})
    [article] = grouping.articles
    assert [c.chunk_id for c in article.chunks] == ["2018-4-p1-0", "2018-4-p2-0"]
    assert (article.last_page, grouping.seasonal) == (148, 2)


def test_a_note_after_a_seasonal_report_under_its_last_heading_is_kept():
    chunks = [chunk(1, "House Sparrow", 158), chunk(2, "House Sparrow", 159, "A Lazuli Bunting.")]
    grouping = group_articles(chunks, {}, {2018: (range(148, 159),)})
    [article] = grouping.articles
    assert (article.first_page, [c.chunk_id for c in article.chunks]) == (159, ["2018-4-p2-0"])
    assert grouping.seasonal == 1


def test_a_chunk_with_no_page_stays_in_its_article_and_pages_come_from_the_rest():
    chunks = [chunk(1, "A Merlin Nest", None), chunk(2, "A Merlin Nest", 160)]
    [article] = group_articles(chunks, {}, {}).articles
    assert (article.first_page, article.last_page, len(article.chunks)) == (160, 160, 2)


def test_candidates_are_the_tagged_species_most_tagged_first():
    chunks = [chunk(1, "A Merlin Nest"), chunk(2, "A Merlin Nest"), chunk(3, "A Merlin Nest")]
    tagged = {
        "2018-4-p1-0": ("Mallard", "Merlin"),
        "2018-4-p2-0": ("Merlin",),
        "2018-4-p3-0": ("Blue Jay", "Merlin"),
    }
    [article] = group_articles(chunks, tagged, {}).articles
    assert article.candidates == ("Merlin", "Blue Jay", "Mallard")


def test_an_article_in_a_year_file_ends_where_the_issue_changes(tmp_path):
    rows = [
        chunk_row("2018-p40-0", "Back cover.", issue=1, printed_page=36),
        chunk_row("2018-p41-0", "Front cover.", issue=None, printed_page=None),
        chunk_row("2018-p42-0", "Contents.", issue=2, printed_page=37),
    ]
    rows = [{**row, "heading": None} for row in rows]
    write_jsonl(tmp_path / "2018.jsonl", rows)
    grouping = group_articles(list(read_chunks(tmp_path / "2018.jsonl")), {}, {})
    assert [(a.issue, a.first_page, a.last_page) for a in grouping.articles] == [
        (Issue(2018, 1), 36, 36),
        (Issue(2018, 2), 37, 37),
    ]
    assert grouping.unpaged == 1


def test_issue_files_stops_before_any_work_when_a_tag_file_is_missing(tmp_path):
    chunks, tags = tmp_path / "chunks", tmp_path / "tags"
    chunks.mkdir()
    tags.mkdir()
    write_jsonl(chunks / "1957-3.jsonl", [])
    write_jsonl(chunks / "2018-4.jsonl", [])
    write_jsonl(tags / "1957-3.jsonl", [])
    with pytest.raises(FileNotFoundError, match="2018-4.jsonl"):
        issue_files(chunks, tags)
    write_jsonl(tags / "2018-4.jsonl", [])
    assert [issue for issue, _, _ in issue_files(chunks, tags)] == [Issue(1957, 3), ISSUE]


ADDRESS = "A. Writer, 1 Main Street, Elkton, MN 55000."


def test_a_note_title_after_an_author_address_starts_a_note_mid_chunk():
    chunks = [
        chunk(
            1, "Notes of Interest", 141, "MERLIN NEST - A Merlin nested.\n\nBlue Jays mobbed it."
        ),
        chunk(2, "Notes of Interest", 142, f"{ADDRESS}\n\nRUFF AT ELKTON - A Ruff fed.\n\nMore."),
        chunk(3, "Notes of Interest", 143, "It left."),
    ]
    tagged = {"2018-4-p1-0": ("Merlin",), "2018-4-p2-0": ("Merlin", "Ruff")}
    grouping = group_articles(chunks, tagged, {})
    assert [
        (a.article_id, a.heading, a.first_page, a.last_page, a.candidates)
        for a in grouping.articles
    ] == [
        ("2018-4-p1-0", "MERLIN NEST", 141, 142, ("Merlin", "Ruff")),
        ("2018-4-p2-0#1", "RUFF AT ELKTON", 142, 143, ("Merlin", "Ruff")),
    ]
    assert [c.text for c in grouping.articles[0].chunks] == [chunks[0].text, ADDRESS]
    assert [c.text for c in grouping.articles[1].chunks] == [
        "RUFF AT ELKTON - A Ruff fed.\n\nMore.",
        "It left.",
    ]


@pytest.mark.parametrize(
    ("before", "opening"),
    [
        ("* * *", "SNOWY OWL AT ELKTON- An owl sat."),
        ("*", "* * * SNOWY OWL AT ELKTONAn owl sat."),
        ("A. Writer, Box 9, Elkton, Minnesota.", "SNOWY OWL AT ELKTON -- An owl sat."),
        ("56000", "SNOWY OWL AT ELKTON — An owl sat."),
    ],
    ids=["separator", "dash-dropped", "state", "zip-alone"],
)
def test_a_note_title_after_a_note_end_starts_a_note(before, opening):
    chunks = [chunk(1, "Notes", 141, f"A Kestrel hunted.\n\n{before}\n\n{opening}")]
    grouping = group_articles(chunks, {}, {})
    assert [a.heading for a in grouping.articles] == ["Notes", "SNOWY OWL AT ELKTON"]


def test_a_short_title_inside_an_article_is_a_list_entry_but_a_long_one_starts_a_note():
    text = (
        "The county list follows.\n\nTREE SWALLOW - Common.\n\nBANK SWALLOW - Rare.\n\n"
        "TWO SNOWY OWLS SEEN AT ELKTON - Both owls sat."
    )
    grouping = group_articles([chunk(1, "Birds of a County", 141, text)], {}, {})
    assert [a.heading for a in grouping.articles] == [
        "Birds of a County",
        "TWO SNOWY OWLS SEEN AT ELKTON",
    ]


@pytest.mark.parametrize(
    "opening",
    ["A. B. - Not a title.", "OWL - One word.", "June 19 - 4 eggs", "EDITOR'S NOTE: Text."],
)
def test_a_line_without_a_title_of_two_capital_words_starts_no_note(opening):
    chunks = [chunk(1, "Notes", 141, f"Text.\n\n* * *\n\n{opening}")]
    assert [a.heading for a in group_articles(chunks, {}, {}).articles] == ["Notes"]


def test_a_run_that_opens_with_a_note_title_takes_it_as_its_heading():
    chunks = [chunk(1, "Notes of Interest", 186, "KING RAIL IN A COUNTY - A rail called.")]
    [article] = group_articles(chunks, {}, {}).articles
    assert (article.article_id, article.heading) == ("2018-4-p1-0", "KING RAIL IN A COUNTY")


def test_a_note_on_a_chunk_with_no_page_stays_in_the_note_before_under_the_run_heading():
    chunks = [
        chunk(1, "Notes", 126, "OWL AT ELKTON - An owl.\n\n* * *"),
        chunk(2, "Notes", None, "WREN AT ELKTON - A wren."),
    ]
    [article] = group_articles(chunks, {}, {}).articles
    assert (article.heading, len(article.chunks)) == ("Notes", 2)


def test_a_sentence_ending_in_a_state_name_is_no_address_that_ends_a_note():
    text = (
        "In 1956, as the old list says, the bird is common, abundant and widespread over "
        "the whole southern part of Minnesota.\n\nBLUE JAY AT HOME - Common."
    )
    grouping = group_articles([chunk(1, "Birds of a County", 141, text)], {}, {})
    assert [a.heading for a in grouping.articles] == ["Birds of a County"]


def test_a_note_title_after_text_with_no_page_names_that_note_and_splits_nothing():
    chunks = [
        chunk(1, "Notes", None, "Text with no page.\n\n* * *"),
        chunk(2, "Notes", 126, "OWL AT ELKTON - An owl."),
        chunk(3, "Notes", 127, f"{ADDRESS}\n\nWREN AT ELKTON - A wren."),
    ]
    grouping = group_articles(chunks, {}, {})
    assert [(a.heading, a.first_page, a.last_page) for a in grouping.articles] == [
        ("OWL AT ELKTON", 126, 127),
        ("WREN AT ELKTON", 127, 127),
    ]


@pytest.mark.parametrize(
    ("label", "articles"),
    [("Lincoln Sparrow:", 1), ("He also found:", 1), ("MOURNING DOVE THROUGH OWLS:", 2)],
)
def test_a_mixed_case_heading_ending_in_a_colon_is_a_label_in_the_article(label, articles):
    chunks = [
        chunk(1, "Nesting Records", 22, "Nests found."),
        chunk(2, label, 23, "June 2 - 4 eggs"),
    ]
    assert len(group_articles(chunks, {}, {}).articles) == articles
