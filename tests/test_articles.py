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
