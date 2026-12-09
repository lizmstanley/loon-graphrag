import pytest

from loon_graphrag.question_dates import QuestionDates, read_dates
from loon_graphrag.sections import Section

THIS_YEAR = 2026


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        pytest.param(
            "Canada Jay 1990",
            QuestionDates("Canada Jay", range(1990, 1992), ranked_year=1990),
            id="bare year reaches the next volume and ranks its own first",
        ),
        pytest.param(
            "Gray Jay 1950-1959",
            QuestionDates("Gray Jay", range(1950, 1960)),
            id="range with a hyphen",
        ),
        pytest.param(
            "Gray Jay 1950 – 1959",
            QuestionDates("Gray Jay", range(1950, 1960)),
            id="range with an en dash",
        ),
        pytest.param(
            "Gray Jay 1950-59",
            QuestionDates("Gray Jay", range(1950, 1960)),
            id="range ending in two digits",
        ),
        pytest.param(
            "winter 1984-85 seasonal report",
            QuestionDates("winter seasonal report", range(1984, 1987), Section.SEASONAL_REPORT),
            id="season with a range reaches the volume after its last year",
        ),
        pytest.param(
            "winter 1999-00",
            QuestionDates("winter", range(1999, 2002), Section.SEASONAL_REPORT),
            id="two-digit range end in the next century",
        ),
        pytest.param(
            "Winter 1984 to 1985",
            QuestionDates("Winter", range(1984, 1987), Section.SEASONAL_REPORT),
            id="season with a four-digit range",
        ),
        pytest.param(
            "loons nesting from 1950 to 1959",
            QuestionDates("loons nesting from", range(1950, 1960)),
            id="range with to",
        ),
        pytest.param(
            "loons in the 1950s", QuestionDates("loons in the", range(1950, 1960)), id="decade"
        ),
        pytest.param(
            "1920's loons",
            QuestionDates("loons", range(1920, 1930)),
            id="decade the archive starts in",
        ),
        pytest.param(
            "Fall 1984 seasonal report",
            QuestionDates("Fall seasonal report", range(1984, 1986), Section.SEASONAL_REPORT),
            id="season keeps its word and reaches the printing volume",
        ),
        pytest.param(
            "Canada Jay winter of 2017",
            QuestionDates("Canada Jay winter", range(2017, 2019), Section.SEASONAL_REPORT),
            id="season of a year",
        ),
        pytest.param(
            "Canada Jay 1990 and 1995",
            QuestionDates("Canada Jay and", range(1990, 1997)),
            id="two years span both, with no year ranked",
        ),
        pytest.param(
            "Summer 1936 or the 1950s",
            QuestionDates("Summer or the", range(1936, 1960)),
            id="a season beside another date filters no section",
        ),
        pytest.param(
            "1990", QuestionDates("1990", range(1990, 1992), ranked_year=1990), id="only a year"
        ),
    ],
)
def test_reads_dates_and_removes_their_years(question, expected):
    assert read_dates(question, THIS_YEAR) == expected


@pytest.mark.parametrize(
    "question",
    [
        pytest.param("Lesser Black-backed Gull first state record", id="no number"),
        pytest.param("Canada Jay 1928", id="year before the first volume"),
        pytest.param("Canada Jay 2027", id="year after this one"),
        pytest.param("Gray Jay 1959-1950", id="range that runs backwards"),
        pytest.param("loons in the 2030s", id="decade after this year"),
        pytest.param("Christmas Bird Count 19900", id="five digits"),
    ],
)
def test_reads_no_date(question):
    assert read_dates(question, THIS_YEAR) == QuestionDates(question)
