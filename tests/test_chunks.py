import pytest

from loon_graphrag.chunks import (
    MAX_CHUNK_CHARS,
    Block,
    BlockKind,
    ChunkKind,
    Page,
    PageItem,
    chunk_pdf,
    read_pages,
    split_table,
    table_markdown,
)
from loon_graphrag.issue import Issue, IssueSource, PageIssue, Publication
from loon_graphrag.pages import PageSource

HEADING = BlockKind.HEADING
TEXT = BlockKind.TEXT
TABLE = BlockKind.TABLE
PDF = Issue(year=1957, issue=3)


def text(value: str) -> Block:
    return Block(TEXT, value)


def heading(value: str) -> Block:
    return Block(HEADING, value)


def sentence(n: int) -> str:
    return f"Sentence {n} about a Sharp-tailed Grouse lek near the county line."


def chunk(pages, pdf=PDF):
    return chunk_pdf(pdf, pages, [PageIssue(pdf.issue, IssueSource.FILE_NAME, 0)] * len(pages))


def read_page(pdf_page, items):
    [page] = read_pages([(pdf_page, items)])
    return page


def test_read_page_drops_running_header_and_footer_and_reads_number():
    page = read_page(
        5,
        [
            PageItem(TEXT, "September, 1957", is_furniture=True),
            PageItem(HEADING, "Grouse Leks of the Prairie"),
            PageItem(TEXT, "Body paragraph."),
            PageItem(TEXT, "91", is_furniture=True),
            PageItem(TEXT, "THE FLICKER", is_furniture=True),
        ],
    )
    assert page == Page(5, 91, (heading("Grouse Leks of the Prairie"), text("Body paragraph.")))


def test_read_page_keeps_furniture_that_is_not_a_running_line():
    page = read_page(9, [PageItem(TEXT, "--- Minneapolis, Minnesota", is_furniture=True)])
    assert page == Page(9, None, (text("--- Minneapolis, Minnesota"),))


@pytest.mark.parametrize("sign_off", ["--- Loon Lake, Minnesota", "Decorah, Iowa"])
def test_read_page_keeps_short_sign_off_marked_as_furniture(sign_off):
    page = read_page(9, [PageItem(TEXT, sign_off, is_furniture=True)])
    assert page.blocks == (text(sign_off),)


def test_read_page_keeps_long_furniture_that_names_a_date():
    note = "(PART 3 - Continued from March 1950 Issue)"
    assert read_page(14, [PageItem(TEXT, note, is_furniture=True)]).blocks == (text(note),)


def test_read_page_keeps_body_text_that_looks_like_a_header():
    page = read_page(3, [PageItem(TEXT, "92 THE FLICKER")])
    assert page == Page(3, None, (text("92 THE FLICKER"),))


def test_read_page_drops_blank_items():
    assert read_page(1, [PageItem(TEXT, "  ")]).blocks == ()


def test_read_pages_drops_furniture_text_repeated_on_other_pages():
    title = "Wintering Sparrows Along a Synthetic River Valley"
    pages = read_pages(
        [
            (8, [PageItem(TEXT, title, is_furniture=True), PageItem(TEXT, "Eight.")]),
            (9, [PageItem(TEXT, f" {title.upper()}", is_furniture=True), PageItem(TEXT, "Nine.")]),
            (10, [PageItem(TEXT, title), PageItem(TEXT, "A Heron at Dusk", is_furniture=True)]),
        ]
    )
    assert [page.blocks for page in pages] == [
        (text("Eight."),),
        (text("Nine."),),
        (text(title), text("A Heron at Dusk")),
    ]


def test_chunk_carries_issue_and_page_citation():
    pages = [Page(1, None, ()), Page(2, 90, (text("A"),)), Page(3, None, (text("B"),))]
    pages.append(Page(4, 92, (text("C"),)))
    chunks = chunk(pages)
    cited = [(c.id, c.pdf_page, c.printed_page, c.page_source) for c in chunks]
    assert cited == [
        ("1957-3-p2-0", 2, 90, PageSource.HEADER),
        ("1957-3-p3-0", 3, 91, PageSource.INFERRED),
        ("1957-3-p4-0", 4, 92, PageSource.HEADER),
    ]
    assert {(c.journal, c.year, c.volume, c.issue, c.issue_source) for c in chunks} == {
        ("The Flicker", 1957, 29, 3, IssueSource.FILE_NAME)
    }


def test_year_pdf_chunk_takes_its_page_issue_or_none():
    pages = [Page(1, 1, (text("A"),)), Page(2, None, (text("B"),))]
    issues = [PageIssue(1, IssueSource.FRONT_MATTER, 0), PageIssue(None, IssueSource.NONE, None)]
    chunks = chunk_pdf(Issue(year=2018), pages, issues)
    assert [(c.id, c.issue, c.issue_source) for c in chunks] == [
        ("2018-p1-0", 1, IssueSource.FRONT_MATTER),
        ("2018-p2-0", None, IssueSource.NONE),
    ]


def test_newsletter_chunk_is_cited_by_title_and_month_with_no_volume():
    pdf = Issue(2022, 11, Publication.NEWSLETTER)
    [found] = chunk([Page(4, 4, (text("A Snowy Owl."),))], pdf)
    assert (
        found.id,
        found.publication,
        found.journal,
        found.year,
        found.volume,
        found.issue,
    ) == (
        "minnesota-birding-2022-11-p4-0",
        Publication.NEWSLETTER,
        "Minnesota Birding",
        2022,
        None,
        11,
    )


def test_year_and_issue_pdf_chunk_ids_differ_for_the_same_page():
    pages = [Page(1, 1, (text("A"),))]
    year_chunks = chunk_pdf(Issue(year=1957), pages, [PageIssue(3, IssueSource.BOUNDARY, 0)])
    assert [c.id for c in year_chunks] == ["1957-p1-0"]
    assert [c.id for c in chunk(pages)] == ["1957-3-p1-0"]


def test_chunk_ids_are_stable_across_runs():
    pages = [Page(1, 1, (heading("H"), text("A"), heading("I"), text("B")))]
    assert [c.id for c in chunk(pages)] == [c.id for c in chunk(pages)]
    assert [c.id for c in chunk(pages)] == ["1957-3-p1-0", "1957-3-p1-1"]


def test_chunks_split_at_headings_and_join_adjacent_headings():
    page = Page(
        1,
        1,
        (
            text("Masthead."),
            heading("FIELD NOTES"),
            heading("by A. Birder"),
            text("First."),
            text("Second."),
            heading("EDITOR'S NOTE"),
            text("Third."),
        ),
    )
    chunks = chunk([page])
    assert [(c.heading, c.text) for c in chunks] == [
        (None, "Masthead."),
        ("FIELD NOTES by A. Birder", "First.\n\nSecond."),
        ("EDITOR'S NOTE", "Third."),
    ]


def test_heading_carries_to_next_page_but_chunk_does_not():
    pages = [
        Page(1, 1, (heading("Seasonal Report"), text("Spring."))),
        Page(2, 2, (text("Fall."),)),
    ]
    chunks = chunk(pages)
    assert [(c.pdf_page, c.heading, c.text) for c in chunks] == [
        (1, "Seasonal Report", "Spring."),
        (2, "Seasonal Report", "Fall."),
    ]


def test_heading_does_not_carry_into_the_next_issue():
    pages = [Page(1, 1, (heading("Notes of Interest"), text("A."))), Page(2, 2, (text("B."),))]
    issues = [PageIssue(None, IssueSource.NONE, 0), PageIssue(None, IssueSource.NONE, 1)]
    chunks = chunk_pdf(Issue(year=1957), pages, issues)
    assert [c.heading for c in chunks] == ["Notes of Interest", None]


def test_heading_at_page_end_applies_to_next_page():
    pages = [Page(1, 1, (text("End."), heading("Next Article"))), Page(2, 2, (text("Start."),))]
    assert [c.heading for c in chunk(pages)] == [None, "Next Article"]


def test_paragraphs_pack_up_to_size_limit():
    paragraph = " ".join(sentence(n) for n in range(10))
    page = Page(1, 1, tuple(text(paragraph) for _ in range(6)))
    chunks = chunk([page])
    assert len(paragraph) * 2 < MAX_CHUNK_CHARS < len(paragraph) * 3
    assert [c.text.count("\n\n") for c in chunks] == [1, 1, 1]
    assert all(len(c.text) <= MAX_CHUNK_CHARS for c in chunks)


def test_long_paragraph_splits_at_sentences():
    sentences = [sentence(n) for n in range(60)]
    chunks = chunk([Page(1, 1, (text(" ".join(sentences)),))])
    assert len(chunks) > 1
    assert all(len(c.text) <= MAX_CHUNK_CHARS for c in chunks)
    assert all(c.text.endswith(".") for c in chunks)
    assert " ".join(c.text for c in chunks) == " ".join(sentences)


def test_long_text_without_sentences_splits_at_words():
    species = " ".join(["Black-capped Chickadee"] * 200)
    chunks = chunk([Page(1, 1, (text(species),))])
    assert len(chunks) > 1
    assert all(len(c.text) <= MAX_CHUNK_CHARS for c in chunks)
    assert " ".join(c.text for c in chunks) == species


def test_text_whitespace_is_collapsed():
    chunks = chunk([Page(1, 1, (text("Common\n  Loon"),))])
    assert chunks[0].text == "Common Loon"


def test_table_is_its_own_chunk_between_text():
    table = "| Winter | Count |\n|---|---|\n| 1950 | 12 |"
    page = Page(1, 1, (text("Before."), Block(TABLE, table), text("After.")))
    chunks = chunk([page])
    assert [(c.kind, c.text) for c in chunks] == [
        (ChunkKind.TEXT, "Before."),
        (ChunkKind.TABLE, table),
        (ChunkKind.TEXT, "After."),
    ]


def test_table_markdown_is_compact_and_escapes_pipes():
    rows = [["Species", "Count"], ["Common  Loon", "12"], ["a|b", ""]]
    assert table_markdown(rows) == (
        "| Species | Count |\n|---|---|\n| Common Loon | 12 |\n| a\\|b |  |"
    )


def test_table_markdown_of_empty_table_is_empty():
    assert table_markdown([]) == ""


def test_split_table_repeats_header_on_each_piece():
    header = "| Species | Count |\n|---|---|"
    rows = [f"| Species number {n} | {n} |" for n in range(200)]
    pieces = split_table("\n".join([header, *rows]))
    assert len(pieces) > 1
    assert all(piece.startswith(header + "\n") for piece in pieces)
    assert all(len(piece) <= MAX_CHUNK_CHARS for piece in pieces)
    assert [row for piece in pieces for row in piece.splitlines()[2:]] == rows


def test_split_table_splits_an_oversized_row_at_words():
    header = "| Index | Pages |\n|---|---|"
    row = "| " + " ".join(f"Goshawk, {n}," for n in range(400)) + " |"
    pieces = split_table(f"{header}\n{row}")
    assert len(pieces) > 1
    assert all(piece.startswith(header + "\n") for piece in pieces)
    assert all(len(piece) <= MAX_CHUNK_CHARS for piece in pieces)
    assert " ".join(piece.splitlines()[2] for piece in pieces) == row


def test_split_table_does_not_repeat_an_oversized_header():
    header = "| " + " ".join(f"Merlin, {n}," for n in range(400)) + " |"
    table = f"{header}\n|---|"
    pieces = split_table(table)
    assert len(pieces) > 1
    assert all(len(piece) <= MAX_CHUNK_CHARS for piece in pieces)
    assert sum(piece.count("|---|") for piece in pieces) == 1


def test_split_table_keeps_small_table_whole():
    table = "| A |\n|---|\n| 1 |"
    assert split_table(table) == [table]
