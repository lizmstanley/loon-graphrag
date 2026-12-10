"""Read the species accounts of the journal's seasonal reports from the seasonal report
reference file: one passage per species per report, with observer names and initials
removed, the counties it names, and the journal articles it cites."""

from __future__ import annotations

import html
import re
from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from loon_graphrag import jsonl
from loon_graphrag.issue import FIRST_LOON_YEAR, FIRST_VOLUME_YEAR
from loon_graphrag.jsonl import JsonlFieldError, read_rows
from loon_graphrag.sections import SEASONAL_REPORT_PAGES
from loon_graphrag.volumes import ISSUE_PAGES, read_volumes

SEASONAL_REPORTS = "seasonal_reports.jsonl"
COUNTIES = "counties.jsonl"
GIVEN_NAMES = "given_names.txt"
UNKNOWN_SEASON = "Unknown"
FIRST_ACCOUNT_YEAR = FIRST_LOON_YEAR
"""The Flicker's reports name observers in full in running prose, which no rule here
removes reliably."""
LAST_PUBLIC_YEAR = 2024
"""The last public volume; the reports printed after it are for members only."""

STRIPPED_INITIALS = "initials"
STRIPPED_INITIAL_NAMES = "initial and surname"
STRIPPED_FULL_NAMES = "given name and surname"

ABBREVIATIONS = frozenset(
    {
        *("CBC", "CBCs", "BBS", "MCBS", "MOU", "MOURC", "DNR", "USFWS", "USGS", "MNDOT"),
        *("NWR", "SNWR", "WMA", "WPA", "SNA", "WTP", "HRNR", "NRRI", "UMD", "TNC"),
        *("BWCA", "BWCAW", "ATV"),
    }
)
"""Upper-case words the reports use for counts, agencies, and kinds of place, and no
observer's initials."""
_ROADS = frozenset({"CR", "CSAH", "US", "SR", "TH", "MN"})
_DIRECTIONS = frozenset(
    {"NE", "NW", "SE", "SW", "NNE", "NNW", "SSE", "SSW", "ENE", "ESE", "WNW", "WSW"}
)
_PLACE_WORDS = frozenset(
    {
        *("Lake", "Lakes", "L", "River", "R", "Creek", "Park", "Point", "Pt", "Bay"),
        *("Island", "Marsh", "Prairie", "Pond", "Ponds", "Slough", "Bog", "Woods", "Forest"),
        *("Refuge", "Reservoir", "Road", "Rd", "Avenue", "Ave", "Street", "Trail", "Twp"),
        *("Township", "County", "Co", "Christmas", "CBC", "Regional", "State", "Memorial"),
        *("Cemetery", "Farm", "Beach", "Harbor", "Harbors", "Falls", "Hill", "Hills"),
        *("Mountain", "Valley", "Ridge", "Dam", "Pool", "Pools", "Wetland", "Wetlands"),
        *("Unit", "Preserve", "Reserve", "Sanctuary", "Center", "Nature", "Arboretum"),
        *("City", "Landing", "Bridge", "Lagoon", "Lagoons", "Impoundment", "St", "Shore"),
        *("Bird",),
        *("WMA", "NWR", "SNA", "WPA", "SP", "SF", "CP", "Farms", "Pines"),
    }
)
"""A word after a name that makes it a place named for a person, such as Theodore Wirth
Park."""
_PLACE_NAMES = frozenset({"Albert Lea", "Carlos Avery", "Jay Cooke", "Stanley Eddy"})
"""Places named for a person and written without a place word."""

_BREAK_TAG = re.compile(r"<(?:br|p)\b[^>]*>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]*>")
_MARKS = str.maketrans({"†": " ", "\xa0": " ", "\xad": ""})
_WORD = r"[A-Z][a-z]+(?:-[A-Z][a-z]+)?"
_INITIALS = r"(?:[A-Z]\.\s?){1,2}"
_INITIAL_NAME = re.compile(rf"(?<![\w.])(?P<initials>{_INITIALS})(?P<surname>{_WORD})\b")
_LAKE = re.compile(r"\bLake (?P<name>[A-Z][a-z]+)")
_NEXT_WORD = re.compile(r"\s*(?P<word>[A-Za-z]+)")
_NEXT_ABBREVIATION = re.compile(r"\s*(?P<word>[A-Za-z.]+)")
_CODE = re.compile(r"(?<![\w.'’&-])[A-Z][A-Za-z]{1,4}(?![\w'’-])")
_FIDE = re.compile(r"\bfide\b")
_LOON_REFERENCE = re.compile(
    r"\bLoon,?\s+(?:Vol\.?\s*)?(?P<volume>\d{1,3})\s*:\s*(?P<page>\d{1,3})"
)
_COUNTY_SUFFIX = r"(?:\s+Co(?:\.|unty\b))?"
_NAMED_COUNTY = re.compile(
    r"(?<![\w.])(?P<name>(?:St\.\s)?[A-Z][a-z]+(?:\s+(?:qui|of|the|[A-Z][a-z]+))*)"
    r"\s+Co(?:\.|unty\b)"
)
_CLEANUPS = (
    (re.compile(r"\s*/\s*(?=[,;:.)]|$)"), ""),
    (re.compile(r"(?<=[(,;])\s*/\s*"), " "),
    (re.compile(r"\(\s*[,;/]*\s*\)"), ""),
    (re.compile(r"\(\s*[,;]\s*"), "("),
    (re.compile(r"\s*[,;]\s*(?=\))"), ""),
    (re.compile(r"\s+([,;:.)])"), r"\1"),
    (re.compile(r"\(\s+"), "("),
    (re.compile(r",(?:\s*,)+"), ","),
    (re.compile(r",\s*(?=[;.])"), ""),
    (re.compile(r"^[\s,;]+|[\s,;]+$"), ""),
    (re.compile(r"\s{2,}"), " "),
)


@dataclass(frozen=True)
class Report:
    """
    One seasonal report and where the journal printed it.

    @param volume_year: the year of the volume that printed it.
    @param issue: the issue that printed its first page, or None when `issue_pages`
        has no such page.
    """

    report_id: str
    year: int
    season: str
    volume_year: int
    issue: int | None
    first_page: int
    last_page: int

    @property
    def label(self) -> str:
        return f"{self.season} {self.year} seasonal report"


@dataclass(frozen=True)
class Account:
    """
    @param species: the name the report filed the account under.
    @param text: the account with observer names and initials removed.
    @param counties: the counties the text names, in order of first mention.
    @param references: the (volume, page) of each journal article the text cites.
    """

    account_id: str
    species: str
    report: Report
    text: str
    counties: tuple[str, ...]
    references: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class Accounts:
    """
    @param skipped: rows left out, by reason.
    @param stripped: observer names and initials removed, by rule.
    @param unmatched_counties: names written as a county ("Ottertail Co.") that are
        no county in the county list, with how often.
    """

    accounts: tuple[Account, ...]
    skipped: Counter[str]
    stripped: Counter[str]
    unmatched_counties: Counter[str]


@dataclass(frozen=True)
class TextRules:
    """
    The county list and the patterns built from it and the given names.

    @param lakes: the names written as "Lake <name>" anywhere in the accounts, so
        "L. <name>" is a lake and not an observer.
    """

    counties: frozenset[str]
    lakes: frozenset[str]
    county: re.Pattern[str]
    full_name: re.Pattern[str]


class DuplicateAccountError(ValueError):
    """seasonal_accounts: two rows give one report the same species."""

    def __init__(self, account_id: str) -> None:
        super().__init__(f"seasonal_accounts: two rows share the account {account_id!r}")
        self.account_id = account_id


def report_id(year: int, season: str) -> str:
    return f"{year}-{season.strip() or UNKNOWN_SEASON}"


def load_reports(reference_dir: Path) -> dict[str, Report]:
    """
    @returns each report in `seasonal_report_pages` by its ID.
    @raises JsonlFieldError: a row lacks a field or holds the wrong type.
    """
    volumes, _ = read_volumes(reference_dir / ISSUE_PAGES)
    path = reference_dir / SEASONAL_REPORT_PAGES
    reports: dict[str, Report] = {}
    for line, row in read_rows(path):
        year = jsonl.field(path, line, row, "year", int)
        season = jsonl.field(path, line, row, "season", str).strip() or UNKNOWN_SEASON
        volume_year = jsonl.field(path, line, row, "issue", int)
        first = jsonl.field(path, line, row, "first", int)
        volume = volumes.get(volume_year)
        reports[report_id(year, season)] = Report(
            report_id=report_id(year, season),
            year=year,
            season=season,
            volume_year=volume_year,
            issue=None if volume is None else volume.issue_number(first),
            first_page=first,
            last_page=jsonl.field(path, line, row, "last", int),
        )
    return reports


def read_accounts(reference_dir: Path) -> Accounts:
    """
    The accounts of the reports from FIRST_ACCOUNT_YEAR through LAST_PUBLIC_YEAR.

    @raises JsonlFieldError: a row lacks a field or holds the wrong type.
    @raises DuplicateAccountError: two rows file one species in one report.
    """
    reports = load_reports(reference_dir)
    path = reference_dir / SEASONAL_REPORTS
    rules = text_rules(_county_names(reference_dir / COUNTIES), _lake_names(path))
    accounts: dict[str, Account] = {}
    skipped: Counter[str] = Counter()
    stripped: Counter[str] = Counter()
    unmatched: Counter[str] = Counter()
    for line, row in read_rows(path):
        year_text = jsonl.field(path, line, row, "year", str)
        if not year_text.isdigit():
            raise JsonlFieldError(path, line, "year")
        year = int(year_text)
        season = jsonl.field(path, line, row, "season", str)
        species = jsonl.field(path, line, row, "species", str).strip()
        note = jsonl.field(path, line, row, "note", str)
        reason = _skip_reason(year, report_id(year, season), reports)
        if reason:
            skipped[reason] += 1
            continue
        text, removed = strip_observers(plain_text(note), rules)
        if not text:
            skipped["no text"] += 1
            continue
        stripped += removed
        named, unknown = county_mentions(text, rules)
        unmatched += unknown
        report = reports[report_id(year, season)]
        key = account_id(report, species)
        if key in accounts:
            raise DuplicateAccountError(key)
        accounts[key] = Account(key, species, report, text, named, article_references(text))
    return Accounts(tuple(accounts.values()), skipped, stripped, unmatched)


def _skip_reason(year: int, key: str, reports: Mapping[str, Report]) -> str | None:
    """A report's volume decides whether it is public: the volume after LAST_PUBLIC_YEAR
    prints the summer, fall, and winter reports of that year."""
    if year < FIRST_ACCOUNT_YEAR:
        return "before the first account year"
    if key not in reports:
        return "no report pages"
    if reports[key].volume_year > LAST_PUBLIC_YEAR:
        return "members-only volume"
    return None


def account_id(report: Report, species: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", re.sub(r"['’]", "", species.casefold())).strip("-")
    return f"account-{report.report_id.casefold()}-{slug}"


def _county_names(path: Path) -> frozenset[str]:
    return frozenset(jsonl.field(path, line, row, "county", str) for line, row in read_rows(path))


def _lake_names(path: Path) -> frozenset[str]:
    return frozenset(
        match["name"]
        for line, row in read_rows(path)
        for match in _LAKE.finditer(jsonl.field(path, line, row, "note", str))
    )


def text_rules(counties: Collection[str], lakes: Collection[str] = ()) -> TextRules:
    """A given name that is also a county, such as Scott, is left out of the name rule."""
    text = files("loon_graphrag").joinpath(GIVEN_NAMES).read_text(encoding="utf-8")
    given = "|".join(sorted(set(text.split()) - set(counties), key=len, reverse=True))
    names = "|".join(re.escape(name) for name in sorted(counties, key=len, reverse=True))
    return TextRules(
        counties=frozenset(counties),
        lakes=frozenset(lakes),
        county=re.compile(rf"(?<![\w.])(?P<name>{names})\b{_COUNTY_SUFFIX}"),
        full_name=re.compile(
            rf"(?<!St\.\s)(?<!St\s)\b(?P<given>{given})(?:\s*&\s*(?:{given}))?\s+"
            rf"(?:{_INITIALS})?(?P<surname>{_WORD})\b"
        ),
    )


def plain_text(note: str) -> str:
    """The note without HTML markup, entities, dagger marks, or extra whitespace."""
    text = _TAG.sub("", _BREAK_TAG.sub(" ", note))
    return " ".join(html.unescape(text).translate(_MARKS).split())


def strip_observers(text: str, rules: TextRules) -> tuple[str, Counter[str]]:
    """
    Remove observer names and initials: an initial or two before a surname ("J.
    Newman"), a known given name before a surname ("Warren Nelson", "Steve & Diane
    Millard"), and upper-case initials ("KE", "MNv", "SLC"). A name before a place word
    is a place ("Theodore Wirth Park"), and so is a word in ABBREVIATIONS. "L." before a
    lake's name is the lake ("L. Superior"). A road code before a number ("CR 54") and a
    direction before "of" or a name ("NE of Waskish", "SW Minnesota") stay; elsewhere they
    could be initials, so they go.

    @returns the text, and how many names and initials each rule removed.
    """
    removed: Counter[str] = Counter()

    def initial_name(match: re.Match[str]) -> str:
        is_lake = match["initials"].strip() == "L." and match["surname"] in rules.lakes
        if is_lake or _is_place(match):
            return match[0]
        removed[STRIPPED_INITIAL_NAMES] += 1
        return ""

    def full_name(match: re.Match[str]) -> str:
        name = f"{match['given']} {match['surname']}"
        if name in _PLACE_NAMES or _is_place(match):
            return match[0]
        removed[STRIPPED_FULL_NAMES] += 1
        return ""

    def initials(match: re.Match[str]) -> str:
        if not _is_initials(match):
            return match[0]
        removed[STRIPPED_INITIALS] += 1
        return ""

    text = rules.full_name.sub(full_name, text)
    text = _INITIAL_NAME.sub(initial_name, text)
    text = _CODE.sub(initials, text)
    if removed:
        text = _FIDE.sub("", text)
    for pattern, replacement in _CLEANUPS:
        text = pattern.sub(replacement, text)
    return text, removed


def _is_place(match: re.Match[str]) -> bool:
    """
    A surname that is a county, as in "J. Morrison", is still a name. A place word may
    be written with dots, as in Charles A. Lindbergh S.P.
    """
    following = _NEXT_ABBREVIATION.match(match.string, match.end())
    next_word = following["word"].replace(".", "") if following else ""
    is_before_place = next_word in _PLACE_WORDS
    return match["surname"] in _PLACE_WORDS or is_before_place


def _is_initials(match: re.Match[str]) -> bool:
    token = match[0]
    if sum(c.isupper() for c in token) < 2 or token in ABBREVIATIONS:
        return False
    following = _NEXT_WORD.match(match.string, match.end())
    rest = match.string[match.end() :]
    if token in _ROADS and re.match(r"\s*\d", rest):
        return False
    if token in _DIRECTIONS:
        before = match.string[: match.start()].rstrip()
        is_named = following is not None and (
            following["word"] == "of" or following["word"][0].isupper()
        )
        return not (is_named or before.endswith((" the", "(the")))
    return True


def initials_left(text: str) -> Counter[str]:
    """
    Words left in an account that look like initials, or like an initial and a surname,
    for measuring the strip rule.
    """
    codes = [token for token in _CODE.findall(text) if sum(c.isupper() for c in token) >= 2]
    named = [" ".join(match[0].split()) for match in _INITIAL_NAME.finditer(text)]
    return Counter([*codes, *named])


def county_mentions(text: str, rules: TextRules) -> tuple[tuple[str, ...], Counter[str]]:
    """
    A county is its exact name from the county list, with "Co." or "County" after it
    or not. Without one, a name with a capitalized word right before or after it is a
    place, such as Lake Superior or Rice Lake.

    @returns the counties in order of first mention, and each run of capitalized words
        written as a county ("Ottertail Co.") that is no county in the list.
    """
    found: dict[str, None] = {}
    for match in rules.county.finditer(text):
        before = text[: match.start()].rstrip()
        after = text[match.end() :]
        has_suffix = match[0] != match["name"]
        is_after_word = re.search(r"\b[A-Z][a-z]+$", before) is not None
        is_before_word = re.match(r"\s+[A-Z][a-z]", after) is not None
        if has_suffix or not (is_after_word or is_before_word):
            found.setdefault(match["name"])
    named = (match["name"] for match in _NAMED_COUNTY.finditer(text))
    unmatched = Counter(name for name in named if name not in rules.counties)
    return tuple(found), unmatched


def article_references(text: str) -> tuple[tuple[int, int], ...]:
    """
    @returns the (volume, first page) of each "The Loon <volume>:<page>" reference,
        in order, once each; a reference to a page range keeps its first page.
    """
    found = {
        (int(match["volume"]), int(match["page"])): None for match in _LOON_REFERENCE.finditer(text)
    }
    return tuple(found)


def reference_year(volume: int) -> int:
    return volume + FIRST_VOLUME_YEAR - 1
