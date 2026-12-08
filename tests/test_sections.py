import pytest
from conftest import write_jsonl

from loon_graphrag.jsonl import JsonlFieldError
from loon_graphrag.sections import (
    SEASONAL_REPORT_PAGES,
    Section,
    load_seasonal_pages,
    section_of,
)


@pytest.fixture
def seasonal(tmp_path):
    write_jsonl(
        tmp_path / SEASONAL_REPORT_PAGES,
        [
            {"year": 2017, "season": "Winter", "issue": 2018, "first": 92, "last": 110},
            {"year": 2018, "season": "Spring", "issue": 2018, "first": 148, "last": 184},
        ],
    )
    return load_seasonal_pages(tmp_path)


@pytest.mark.parametrize(
    ("year", "printed_page", "section"),
    [
        pytest.param(2018, 148, Section.SEASONAL_REPORT, id="first-page"),
        pytest.param(2018, 184, Section.SEASONAL_REPORT, id="last-page"),
        pytest.param(2018, 100, Section.SEASONAL_REPORT, id="winter-in-next-volume"),
        pytest.param(2018, 147, Section.ARTICLE, id="before-range"),
        pytest.param(2018, 185, Section.ARTICLE, id="after-range"),
        pytest.param(2017, 100, Section.ARTICLE, id="season-year-is-not-volume-year"),
        pytest.param(1936, 30, Section.ARTICLE, id="volume-without-reports"),
        pytest.param(2018, None, Section.UNKNOWN, id="no-printed-page"),
    ],
)
def test_section_of(seasonal, year, printed_page, section):
    assert section_of(year, printed_page, seasonal) is section


def test_load_seasonal_pages_rejects_a_non_integer_page(tmp_path):
    write_jsonl(
        tmp_path / SEASONAL_REPORT_PAGES,
        [{"year": 2018, "season": "Spring", "issue": 2018, "first": "148", "last": 184}],
    )
    with pytest.raises(JsonlFieldError, match="line 1: bad or missing field 'first'"):
        load_seasonal_pages(tmp_path)
