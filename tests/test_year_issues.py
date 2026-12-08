import pytest

from loon_graphrag.chunks import BlockKind, PageItem
from loon_graphrag.issue import IssueSource
from loon_graphrag.year_issues import find_issues, front_matter_issue, header_issue_date

FRONT = IssueSource.FRONT_MATTER
BOUNDARY = IssueSource.BOUNDARY
NONE = IssueSource.NONE
VOLUME = 90
BODY = PageItem(BlockKind.TEXT, "Synthetic body paragraph about a heron.")


def page(*lines: str, header: str | None = None) -> list[PageItem]:
    furniture = [] if header is None else [PageItem(BlockKind.TEXT, header, is_furniture=True)]
    return [*furniture, *(PageItem(BlockKind.TEXT, line) for line in lines), BODY]


def dated(season: str, count: int) -> list[list[PageItem]]:
    return [page(header=f"{season} 2018 {n}") for n in range(1, count + 1)]


def labels(pages):
    return [(p.number, p.source) for p in find_issues(pages, VOLUME)]


def numbers(pages):
    return [p.number for p in find_issues(pages, VOLUME)]


@pytest.mark.parametrize(
    ("text", "volume", "expected"),
    [
        pytest.param("VOLUME 90 — NUMBER 4", 90, 4, id="modern-cover"),
        pytest.param("Vol. 29, No. 3", 29, 3, id="abbreviated"),
        pytest.param("VOLUME 10 DECEMBER, 1938 NUMBERS 3, 4", 10, 3, id="combined-with-date"),
        pytest.param("LUME 57- NUMBER 3", 57, 3, id="cover-word-cut-off"),
        pytest.param("Vol. 24, No. 3", 29, None, id="another-volume"),
        pytest.param("VOLUME 900 NUMBER 1", 90, None, id="longer-volume-number"),
        pytest.param("VOLUME 90 NUMBER 7", 90, None, id="not-a-quarter"),
        pytest.param("VOLUME 90", 90, None, id="no-number"),
        pytest.param("The Loon 90, No. 2: 45.", 90, None, id="citation-without-label"),
    ],
)
def test_front_matter_issue(text, volume, expected):
    assert front_matter_issue(text, volume) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("September, 1957  91", "sep", id="month-and-page"),
        pytest.param("Spring 2018 3", "spr", id="season"),
        pytest.param("AUTUMN 1990", "fal", id="autumn-is-fall"),
        pytest.param("The Loon Volume 90", None, id="no-date"),
        pytest.param("The 2017 Fall Season", None, id="section-title-season"),
        pytest.param("Sept. 1957 95", "sep", id="abbreviated-month"),
        pytest.param("A heron fished the river each September, 1957 and after.", None, id="prose"),
    ],
)
def test_header_issue_date(text, expected):
    assert header_issue_date(text) == expected


def test_masthead_split_across_items_names_the_issue():
    pages = [page(), page("VOLUME 90", "NUMBERS 1, 2"), page(), page("VOLUME 90", "NUMBER 3")]
    assert labels(pages) == [(1, FRONT), (1, FRONT), (None, NONE), (3, FRONT)]


def test_number_in_long_body_text_is_a_reference_not_front_matter():
    reference = "As reported in The Loon, Volume 90, Number 2, a heron nested on the river."
    assert labels([page(reference)]) == [(None, NONE)]


def test_four_dated_issues_without_numbers_are_numbered_by_position():
    seasons = ["Spring", "Summer", "Fall", "Winter"]
    gap = [page()]
    pages = [page(), *[p for s in seasons for p in [*dated(s, 2), *gap]]]
    assert numbers(pages) == [1, 1, 1, None, 2, 2, None, 3, 3, None, 4, 4, 4]
    assert {s for _, s in labels(pages)} == {BOUNDARY, NONE}


def test_three_dated_issues_without_numbers_get_none():
    pages = [*dated("Spring", 2), *dated("Fall", 2), *dated("Winter", 2)]
    assert set(labels(pages)) == {(None, NONE)}


def test_printed_numbers_fill_the_rest_by_position_when_they_agree():
    pages = [
        *dated("Spring", 2),
        page("VOLUME 90 — NUMBER 2"),
        *dated("Summer", 1),
        *dated("Fall", 1),
        page("VOLUME 90 — NUMBER 4"),
        *dated("Winter", 1),
    ]
    assert labels(pages) == [
        (1, BOUNDARY),
        (1, BOUNDARY),
        (2, FRONT),
        (2, FRONT),
        (3, BOUNDARY),
        (4, FRONT),
        (4, FRONT),
    ]


def test_position_is_not_used_when_a_printed_number_disagrees():
    pages = [
        *dated("Spring", 1),
        page("VOLUME 90 — NUMBER 3", header="Summer 2018 2"),
        *dated("Fall", 1),
        *dated("Winter", 1),
    ]
    assert numbers(pages) == [None, 3, None, None]


def test_back_cover_repeating_the_number_does_not_start_an_issue():
    pages = [
        page("VOLUME 90 — NUMBER 1"),
        *dated("Spring", 2),
        page("Volume 90 Number 1"),
        page("VOLUME 90 — NUMBER 2"),
        *dated("Summer", 1),
    ]
    assert numbers(pages) == [1, 1, 1, 1, 2, 2]


def test_stray_date_inside_an_issue_is_ignored():
    pages = [*dated("Spring", 2), page(header="June 2018 3"), *dated("Spring", 2)]
    pages = [page("VOLUME 90 — NUMBER 1"), *pages]
    assert set(numbers(pages)) == {1}


def test_date_in_body_text_is_not_a_header():
    pages = [page("VOLUME 90 — NUMBER 1"), page("Summer 2018"), *dated("Spring", 1)]
    assert numbers(pages) == [1, 1, 1]


def test_pdf_without_issue_signals_gets_none():
    assert labels([page(), page()]) == [(None, NONE), (None, NONE)]


def test_back_cover_number_names_the_unnumbered_issue_before_it():
    pages = [
        *dated("Spring", 2),
        page("Volume 90 Number 1"),
        *dated("Summer", 2),
        page("Volume 90 Number 2"),
        *dated("Fall", 2),
    ]
    assert numbers(pages) == [1, 1, 1, 2, 2, 2, None, None]


def test_masthead_inside_a_dated_issue_does_not_split_it():
    masthead = [PageItem(BlockKind.TEXT, "VOLUME 90 NUMBER 1"), *page(header="Spring 2018 3")]
    pages = [*dated("Spring", 2), masthead, *dated("Summer", 2)]
    assert numbers(pages) == [1, 1, 1, None, None]


def test_masthead_sharing_the_header_date_names_an_issue_out_of_position():
    masthead = [PageItem(BlockKind.TEXT, "VOLUME 90 NUMBER 2"), *page(header="Summer 2018 3")]
    pages = [*dated("Summer", 2), masthead, *dated("Fall", 2)]
    assert numbers(pages) == [2, 2, 2, None, None]


def test_stray_date_on_the_first_dated_page_is_ignored():
    pages = [
        page(header="December 2017 1"),
        *dated("Spring", 2),
        page("VOLUME 90 NUMBER 2"),
        *dated("Summer", 2),
    ]
    assert numbers(pages) == [None, None, None, 2, 2, 2]


def test_one_dated_page_in_the_first_issue_still_ends_it():
    pages = [
        page("VOLUME 90 NUMBER 1"),
        *dated("Spring", 1),
        *dated("Summer", 2),
        page("VOLUME 90 NUMBER 2", header="Summer 2018 4"),
        *dated("Summer", 1),
    ]
    assert numbers(pages) == [1, 1, 2, 2, 2, 2]


def test_one_dated_page_in_an_opening_winter_issue_still_ends_it():
    pages = [
        page("VOLUME 90 NUMBER 1"),
        *dated("Winter", 1),
        *dated("Spring", 2),
        page("VOLUME 90 NUMBER 2", header="Spring 2018 4"),
        *dated("Spring", 1),
    ]
    assert numbers(pages) == [1, 1, 2, 2, 2, 2]


@pytest.mark.parametrize(("before", "last"), [("Summer", "Fall"), ("Fall", "Winter")])
def test_one_dated_page_in_the_last_issue_still_starts_it(before, last):
    pages = [*dated("Spring", 2), *dated(before, 2), *dated(last, 1)]
    assert [p.part for p in find_issues(pages, VOLUME)] == [0, 0, 1, 1, 2]


def test_stray_date_a_quarter_before_the_last_issue_is_ignored():
    pages = [*dated("Spring", 2), *dated("Fall", 2), *dated("Summer", 1)]
    assert [p.part for p in find_issues(pages, VOLUME)] == [0, 0, 1, 1, 1]


def test_stray_date_a_month_off_on_the_first_dated_page_is_ignored():
    def issue(number, month, count):
        return [page(f"VOLUME 90 NUMBER {number}"), *dated(month, count)]

    pages = [
        page("VOLUME 90 NUMBER 1"),
        page(header="March 2018 2"),
        *dated("April", 2),
        *issue(2, "June", 2),
        *issue(3, "September", 2),
        *issue(4, "December", 2),
    ]
    assert numbers(pages) == [1, 1, 1, 1, 2, 2, 2, 3, 3, 3, 4, 4, 4]


def test_parts_count_issues_and_skip_pages_between_them():
    pages = [*dated("Spring", 2), page(), *dated("Fall", 2), page(), *dated("Winter", 2)]
    assert [p.part for p in find_issues(pages, VOLUME)] == [0, 0, None, 1, 1, None, 2, 2]


def test_section_title_season_in_the_header_does_not_split_an_issue():
    report = [PageItem(BlockKind.TEXT, "The 2017 Fall Season", is_furniture=True)]
    pages = [*dated("Summer", 2), [*report, *page(header="Summer 2018 3")], *dated("Summer", 2)]
    assert labels(pages) == [(None, NONE)] * 5
    assert [p.part for p in find_issues(pages, VOLUME)] == [0] * 5
