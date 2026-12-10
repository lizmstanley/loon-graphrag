from collections import Counter

import pytest
from conftest import account_row, county_row, issue_row, write_jsonl

from loon_graphrag.jsonl import JsonlFieldError
from loon_graphrag.seasonal_accounts import (
    COUNTIES,
    SEASONAL_REPORTS,
    STRIPPED_FULL_NAMES,
    STRIPPED_INITIAL_NAMES,
    STRIPPED_INITIALS,
    DuplicateAccountError,
    article_references,
    county_mentions,
    initials_left,
    plain_text,
    read_accounts,
    strip_observers,
    text_rules,
)
from loon_graphrag.sections import SEASONAL_REPORT_PAGES
from loon_graphrag.volumes import ISSUE_PAGES

COUNTY_NAMES = (
    "Carlton",
    "St. Louis",
    "Lake",
    "Rice",
    "Dakota",
    "Lac qui Parle",
    "Lake of the Woods",
    "Aitkin",
    "Scott",
)


@pytest.fixture(scope="module")
def rules():
    return text_rules(COUNTY_NAMES, lakes={"Superior"})


def test_plain_text_drops_markup_entities_and_dagger_marks():
    note = " First county record 6/23 <u><b>Pope</b></u> &dagger;\xa0XYZ, 6/29&ndash;39\r\n"
    assert plain_text(note) == "First county record 6/23 Pope XYZ, 6/29–39"


@pytest.mark.parametrize(
    ("text", "stripped"),
    [
        pytest.param(
            "Late north 10/12 Carlton QRS, 11/6 St. Louis QXY.",
            "Late north 10/12 Carlton, 11/6 St. Louis.",
            id="initials-after-records",
        ),
        pytest.param(
            "6/17 Redwood (Hwy. 68 west of Wabasso) ph. MNv, m.ob.",
            "6/17 Redwood (Hwy. 68 west of Wabasso) ph., m.ob.",
            id="mixed-case-initials",
        ),
        pytest.param(
            "All reports: 4/1 Lake QS/MZ, 4/3 Aitkin.",
            "All reports: 4/1 Lake, 4/3 Aitkin.",
            id="slash-pair",
        ),
        pytest.param("Seen 3/2 Aitkin (fide QRS).", "Seen 3/2 Aitkin.", id="fide"),
        pytest.param(
            "5/6 St. Louis D. Quillon, 5/7 Aitkin.",
            "5/6 St. Louis, 5/7 Aitkin.",
            id="initial-surname-after-county",
        ),
        pytest.param("Up to 9 (all C. Quillon).", "Up to 9 (all).", id="initial-in-parentheses"),
        pytest.param("3/30 Aitkin (3) R. Quillon.", "3/30 Aitkin (3).", id="initial-after-a-count"),
        pytest.param(
            "Seen 5/2 Rice J. Scott, 5/3 Lake.",
            "Seen 5/2 Rice, 5/3 Lake.",
            id="surname-is-a-county",
        ),
        pytest.param("Off L. Quillon.", "Off.", id="l-before-no-lake"),
        pytest.param(
            "Banded by Warren Quillon at Duluth.", "Banded by at Duluth.", id="given-name"
        ),
        pytest.param("Photo by Steve & Diane Quillon.", "Photo by.", id="given-name-pair"),
        pytest.param("Found by Robert E. Quillon.", "Found by.", id="given-initial-surname"),
    ],
)
def test_strip_observers_removes_names_and_initials(rules, text, stripped):
    assert strip_observers(text, rules)[0] == stripped


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("Peak 4/26 Aitkin (2770, Carlos Avery WMA).", id="place-named-for-a-person"),
        pytest.param("Up to 9 at Jay Cooke State Park.", id="name-before-place-word"),
        pytest.param("Off L. Superior near Duluth.", id="place-initial"),
        pytest.param("Along CR 54 and US 2.", id="road-codes"),
        pytest.param("Koochiching (NE of Waskish), in the NE, SW Minnesota.", id="directions"),
        pytest.param("High count 12/19 St. Paul NE Suburban CBC, DNR survey.", id="abbreviations"),
        pytest.param("Warren Christmas Count.", id="given-name-before-place-word"),
        pytest.param("Seen in Scott Co.", id="county-not-a-given-name"),
        pytest.param("Up to 8 at Charles A. Lindbergh S.P.", id="dotted-place-word"),
        pytest.param("Hennepin (2, Hiram Southwick W.M.A.).", id="dotted-wma"),
    ],
)
def test_strip_observers_keeps_places_and_abbreviations(rules, text):
    assert strip_observers(text, rules) == (text, Counter())


def test_strip_observers_counts_each_rule(rules):
    text = "4/2 Rice QRS, MNv, 4/3 Lake J. Quillon; photo by Warren Quillon."
    assert strip_observers(text, rules) == (
        "4/2 Rice, 4/3 Lake; photo by.",
        Counter({STRIPPED_INITIALS: 2, STRIPPED_INITIAL_NAMES: 1, STRIPPED_FULL_NAMES: 1}),
    )


def test_initials_left_counts_upper_case_words():
    left = initials_left("CBC at Lake, NE of town, QRS, J. Quillon.")
    assert left == Counter({"CBC": 1, "NE": 1, "QRS": 1, "J. Quillon": 1})


@pytest.mark.parametrize(
    ("text", "counties"),
    [
        pytest.param(
            "Seen in Carlton, St. Louis Co., Lake.",
            ("Carlton", "St. Louis", "Lake"),
            id="plain-and-suffixed",
        ),
        pytest.param(
            "5/4 Lake of the Woods, 5/6 Lac qui Parle County",
            ("Lake of the Woods", "Lac qui Parle"),
            id="longest-name",
        ),
        pytest.param("On Lake Superior and Rice Lake.", (), id="part-of-a-place"),
        pytest.param("Also in South Dakota.", (), id="after-a-capitalized-word"),
        pytest.param("4/1 Lake QS, Rice, Lake.", ("Lake", "Rice"), id="once-each"),
    ],
)
def test_county_mentions_match_exact_names(rules, text, counties):
    assert county_mentions(text, rules) == (counties, Counter())


def test_county_mentions_count_names_written_as_counties_that_are_not(rules):
    named, unmatched = county_mentions("seen in Ottertail Co. and Northern St. Louis Co.", rules)
    assert named == ("St. Louis",)
    assert unmatched == Counter({"Ottertail": 1})


def test_article_references_read_volume_and_first_page_once_each():
    text = "First state record (The Loon 56:240-241); see Loon 58: 190 and The Loon 56:240."
    assert article_references(text) == ((56, 240), (58, 190))


@pytest.fixture
def account_dir(tmp_path):
    folder = tmp_path / "accounts"
    folder.mkdir()
    write_jsonl(
        folder / COUNTIES,
        [county_row(name, "Northeast", "North", "NE", "1") for name in COUNTY_NAMES],
    )
    write_jsonl(folder / ISSUE_PAGES, [issue_row(1985, "1", "60", "120", "180", last="240")])
    write_jsonl(
        folder / SEASONAL_REPORT_PAGES,
        [
            {"year": 1984, "season": "Fall", "issue": 1985, "first": 18, "last": 40},
            {"year": 1963, "season": "Fall", "issue": 1964, "first": 1, "last": 5},
            {"year": 2025, "season": "Spring", "issue": 2025, "first": 1, "last": 5},
            {"year": 2024, "season": "Fall", "issue": 2025, "first": 6, "last": 9},
        ],
    )
    write_jsonl(
        folder / SEASONAL_REPORTS,
        [
            account_row(
                1984, "Fall", "Lesser Black-backed Gull", " 10/19 Dakota QRS (The Loon 56:240).\r\n"
            ),
            account_row(1984, "Fall", "Common Loon", " "),
            account_row(1984, "Summer", "Common Loon", "No report pages."),
            account_row(1963, "Fall", "Common Loon", "Seen by Warren Quillon."),
            account_row(2025, "Spring", "Common Loon", "Members only."),
            account_row(2024, "Fall", "Common Loon", "Printed in a members-only volume."),
        ],
    )
    return folder


def test_read_accounts_keep_public_years_with_text_and_report_pages(account_dir):
    accounts = read_accounts(account_dir)
    [account] = accounts.accounts
    assert account.account_id == "account-1984-fall-lesser-black-backed-gull"
    assert (account.text, account.counties, account.references) == (
        "10/19 Dakota (The Loon 56:240).",
        ("Dakota",),
        ((56, 240),),
    )
    assert (account.report.volume_year, account.report.issue) == (1985, 1)
    assert (account.report.first_page, account.report.last_page) == (18, 40)
    assert accounts.skipped == Counter(
        {
            "no text": 1,
            "no report pages": 1,
            "before the first account year": 1,
            "members-only volume": 2,
        }
    )
    assert accounts.stripped == Counter({STRIPPED_INITIALS: 1})


def test_read_accounts_reject_one_species_twice_in_a_report(account_dir):
    path = account_dir / SEASONAL_REPORTS
    write_jsonl(
        path,
        [
            account_row(1984, "Fall", "Common Loon", "One."),
            account_row(1984, "Fall", "Common Loon", "Two."),
        ],
    )
    with pytest.raises(DuplicateAccountError):
        read_accounts(account_dir)


def test_read_accounts_reject_a_year_that_is_not_a_number(account_dir):
    write_jsonl(
        account_dir / SEASONAL_REPORTS, [account_row("198O", "Fall", "Common Loon", "One.")]
    )
    with pytest.raises(JsonlFieldError):
        read_accounts(account_dir)
