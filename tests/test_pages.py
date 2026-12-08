import pytest

from loon_graphrag.pages import PageSource, page_number_in_header, resolve_printed_pages

HEADER = PageSource.HEADER
INFERRED = PageSource.INFERRED
NONE = PageSource.NONE


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("19 - The Flicker, 1936", 19, id="flicker-1936"),
        pytest.param("21 - The FlickQ!:, 1936", 21, id="flicker-1936-ocr-noise"),
        pytest.param("September, 1957  91", 91, id="month-year-then-page"),
        pytest.param("92  THE FLICKER", 92, id="page-then-title"),
        pytest.param("214  The Loon Vol. 56", 214, id="page-then-volume"),
        pytest.param("142  The Loon Volume 90", 142, id="page-then-volume-word"),
        pytest.param("Winter 2018 139", 139, id="season-year-then-page"),
        pytest.param("95", 95, id="bare-number"),
        pytest.param(" 1 ", 1, id="bare-number-padded"),
        pytest.param("The Loon Vol. 56", None, id="volume-only"),
        pytest.param("VOLUME 90 — NUMBER 4", None, id="volume-and-number"),
        pytest.param("MAY 19.36", None, id="ocr-split-year"),
        pytest.param("Winter 1984", None, id="year-only"),
        pytest.param("1984", None, id="bare-year"),
        pytest.param("THE FLICKER", None, id="title-only"),
        pytest.param("(Continued from page 107)", None, id="continuation-note"),
        pytest.param("--- Minneapolis, Minnesota", None, id="sign-off"),
        pytest.param("12 --- Loon Lake, Minnesota", None, id="sign-off-naming-loon"),
        pytest.param("12 Marshall, Minnesota", None, id="sign-off-month-prefix"),
        pytest.param("12 Fergus Falls", None, id="sign-off-season-prefix"),
        pytest.param("", None, id="empty"),
    ],
)
def test_page_number_in_header(text, expected):
    assert page_number_in_header(text) == expected


def test_resolve_infers_pages_between_agreeing_headers():
    assert resolve_printed_pages([None, 88, None, None, 91, None]) == [
        (None, NONE),
        (88, HEADER),
        (89, INFERRED),
        (90, INFERRED),
        (91, HEADER),
        (None, NONE),
    ]


def test_resolve_leaves_pages_between_disagreeing_headers_unnumbered():
    assert resolve_printed_pages([10, None, 14]) == [(10, HEADER), (None, NONE), (14, HEADER)]


def test_resolve_replaces_misread_header_between_agreeing_neighbors():
    assert resolve_printed_pages([92, 93, 34, 95]) == [
        (92, HEADER),
        (93, HEADER),
        (94, INFERRED),
        (95, HEADER),
    ]


def test_resolve_keeps_edge_header_it_cannot_check():
    assert resolve_printed_pages([5, 93, 94]) == [(5, HEADER), (93, HEADER), (94, HEADER)]


def test_resolve_without_headers_numbers_nothing():
    assert resolve_printed_pages([None, None]) == [(None, NONE), (None, NONE)]
