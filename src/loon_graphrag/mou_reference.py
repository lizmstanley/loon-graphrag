"""Build the MOU reference files from the public pages of moumn.org: the species index,
the article index, issue and seasonal report pages, the seasonal report accounts, and
the Records Committee's state checklist."""

import json
import logging
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Protocol
from urllib.parse import quote, urlencode

from loon_graphrag import state_checklist
from loon_graphrag.jsonl import Row

logger = logging.getLogger(__name__)

SITE = "https://moumn.org"
FAMILIES_URL = f"{SITE}/loon/"
SPECIES_INDEX_URL = f"{SITE}/loon/index_ref_99.php"
SEASONS_URL = f"{SITE}/loon/reports/index_99.php"
# Any year's page viewer lists every volume's issue pages and every report's pages.
VIEWER_URL = f"{SITE}/loon/view_frame_99.php?op=atomz&block=1&year=1929"
CHECKLIST_URL = f"{SITE}/mourc/{quote('MOURC Checklist.pdf')}"
CHECKLIST_PDF = "MOURC Checklist.pdf"
DOWNLOADED = "downloaded"

ISSUE_PAGES = "issue_pages.jsonl"
SEASONAL_REPORT_PAGES = "seasonal_report_pages.jsonl"
SEASONAL_REPORTS = "seasonal_reports.jsonl"
ARTICLE_INDEX = "article_index.jsonl"
SPECIES_PAGES = "species_pages.jsonl"
COUNTIES = "counties.jsonl"

_VOLUME = re.compile(
    r"loon\['(?P<year>\d{4})'\] = new Array\('(?P<last>\d+)',"
    r"(?P<spring>\w+),(?P<summer>\w+),(?P<fall>\w+),(?P<winter>\w+),"
)
_REPORT = re.compile(
    r"<option value='(?P<issue>\d{4}),(?P<first>\d+),(?P<last>\d+)'>"
    r"(?P<year>\d{4}) ?(?P<season>\w*)</option>"
)
_SEASON_LINK = re.compile(r"season_99\.php\?year=(?P<year>\d{4})&season=(?P<season>\w*)'")
_ACCOUNT = re.compile(
    r"<tr bgcolor='#\w{6}'><td nowrap><a name='(?P<species>.*?)' href=.*?"
    r"<td valign='center'>(?P<note>.*?)</td></tr>",
    re.DOTALL,
)
_NEST_IMAGE = re.compile(r'^<div style="float:right">\s*<img[^>]*></div>')
_FAMILY_LINK = re.compile(r'href="\?family=(?P<family>[^"]+)"')
_ARTICLE_ROW = re.compile(
    r'<a name = "(?P<species>[^"]*)" href=|'
    r'<tr VALIGN="TOP" bgcolor="#\w{6}" id="r\d+"><td>\d{4}</td>'
    r"<td>(?P<headline>.*?)</td><td><a [^>]*>(?P<vol>\d+)(?:\([^)]*\))?</a></td>"
    r"<td>(?P<pages>[\d-]+)</td><td>(?P<type>\w*)</td></tr>"
)
_SPECIES_OPTION = re.compile(r'<OPTION value="(?P<species>[^"]+)">')
_SPECIES_YEAR = re.compile(
    r"<tr><td>(?P<year>\d{4})</td><td>\[\d+\]</td><td colspan=2>(?P<pages>.*?)</td></tr>"
)
_BLOCK = re.compile(r"data-block='(\d+)'")
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9]+")


class Download(Protocol):
    @property
    def status(self) -> str: ...


class PageClient(Protocol):
    def get_text(self, url: str) -> str: ...

    def download(self, url: str, year: int, dest: Path) -> Download: ...


class ReferencePageError(RuntimeError):
    """mou_reference: a public page no longer holds what its parser reads."""

    def __init__(self, url: str, missing: str) -> None:
        super().__init__(f"mou_reference: no {missing} on {url}")
        self.url = url
        self.missing = missing


class ChecklistDownloadError(RuntimeError):
    """mou_reference: the state checklist PDF could not be downloaded."""

    def __init__(self, url: str) -> None:
        super().__init__(f"mou_reference: no checklist PDF at {url}")
        self.url = url


def issue_pages(html: str, last_public_year: int) -> list[Row]:
    """Each public volume's last page and its issues' first pages; `noissue` marks an
    issue the year did not publish."""
    return [
        {name: m[name] for name in ("year", "spring", "summer", "fall", "winter", "last")}
        for m in _VOLUME.finditer(html)
        if int(m["year"]) <= last_public_year
    ]


def seasonal_report_pages(html: str) -> list[Row]:
    """Each report the volumes print: `issue` is the printing volume's year."""
    return [
        {
            "year": int(m["year"]),
            "season": m["season"],
            "issue": int(m["issue"]),
            "first": int(m["first"]),
            "last": int(m["last"]),
        }
        for m in _REPORT.finditer(html)
    ]


def listed_seasons(html: str) -> list[tuple[str, str]]:
    """The (year, season) of each report the Seasonal Report Archive links to, in order."""
    return list(dict.fromkeys((m["year"], m["season"]) for m in _SEASON_LINK.finditer(html)))


def accounts(html: str, year: str, season: str) -> list[Row]:
    """One account per species row of a season's page, its note as the page writes it."""
    return [
        {
            "species": m["species"],
            "year": year,
            "season": season,
            "note": _NEST_IMAGE.sub("", m["note"]),
        }
        for m in _ACCOUNT.finditer(html)
    ]


def listed_families(html: str) -> list[str]:
    families = dict.fromkeys(m["family"] for m in _FAMILY_LINK.finditer(html))
    return [family for family in families if family != "issues"]


def article_index(html: str, last_public_year: int) -> list[Row]:
    """
    One row per species and article a family's page lists. `page2` is the article's
    last page, or blank when it fills one page.
    """
    rows: list[Row] = []
    species = ""
    for m in _ARTICLE_ROW.finditer(html):
        if m["species"] is not None:
            species = m["species"]
            continue
        if volume_year(int(m["vol"])) > last_public_year:
            continue
        first, _, last = m["pages"].partition("-")
        rows.append(
            {
                "species": species,
                "type": m["type"],
                "headline": m["headline"],
                "vol": int(m["vol"]),
                "page1": int(first),
                "page2": last,
            }
        )
    return rows


def volume_year(volume: int) -> int:
    return volume + 1928


def listed_species(html: str) -> list[str]:
    return list(dict.fromkeys(m["species"] for m in _SPECIES_OPTION.finditer(html)))


def species_pages(html: str, species: str, last_public_year: int) -> list[Row]:
    """
    One row per page or page range the species index gives a species in a public
    volume. `first` and `last` count the volume's PDF pages, as the index links them.
    """
    return [
        {"species": species, "year": int(m["year"]), "first": blocks[0], "last": blocks[-1]}
        for m in _SPECIES_YEAR.finditer(html)
        if int(m["year"]) <= last_public_year
        for item in m["pages"].split(", ")
        if (blocks := [int(block) for block in _BLOCK.findall(item)])
    ]


@dataclass
class PageCache:
    """Reads a page from `folder` when an earlier run saved it, otherwise from the site."""

    client: PageClient
    folder: Path
    force: bool = False

    def page(self, url: str, kind: str, name: str = "index") -> str:
        path = self.folder / kind / f"{_UNSAFE_NAME.sub('-', name).strip('-')}.html"
        if path.exists() and not self.force:
            return path.read_text(encoding="utf-8", newline="")
        text = self.client.get_text(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".part")
        partial.write_text(text, encoding="utf-8")
        partial.replace(path)
        return text


def fetch_reference(
    client: PageClient,
    cache_dir: Path,
    out_dir: Path,
    *,
    last_public_year: int,
    force: bool = False,
) -> dict[str, int]:
    """
    Read the public pages, saving each in `cache_dir` so a rerun requests only pages it
    lacks, and write the reference files to `out_dir`. Pages and rows for volumes after
    `last_public_year` are left out.

    @returns the rows written per file.
    @raises ReferencePageError: a page lacks what its parser reads.
    @raises ChecklistDownloadError: the checklist PDF could not be downloaded.
    @raises ChecklistParseError: the checklist's species count does not match.
    """
    pages = PageCache(client, cache_dir, force)
    viewer = pages.page(VIEWER_URL, "viewer")
    reports = _required(seasonal_report_pages(viewer), VIEWER_URL, "reports")
    files = {
        ISSUE_PAGES: _required(issue_pages(viewer, last_public_year), VIEWER_URL, "volumes"),
        SEASONAL_REPORT_PAGES: [row for row in reports if row["issue"] <= last_public_year],
    }
    files[SEASONAL_REPORTS] = list(_accounts(pages, reports, last_public_year))
    articles = list(_articles(pages, last_public_year))
    files[ARTICLE_INDEX] = articles
    names = [row["species"] for row in (*articles, *files[SEASONAL_REPORTS])]
    files[SPECIES_PAGES] = list(_species_pages(pages, names, last_public_year))
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, rows in files.items():
        write_rows(out_dir / name, rows)
    _write_counties(out_dir / COUNTIES)
    checklist = _checklist(client, out_dir, force)
    return {name: len(rows) for name, rows in files.items()} | {
        state_checklist.STATE_CHECKLIST: checklist
    }


def _required(rows: list[Row], url: str, missing: str) -> list[Row]:
    if not rows:
        raise ReferencePageError(url, missing)
    return rows


def _accounts(pages: PageCache, reports: Sequence[Row], last_public_year: int) -> Iterator[Row]:
    """A season the page list does not place in a volume counts as public by its year."""
    printed_in = {(str(row["year"]), row["season"]): row["issue"] for row in reports}
    seasons = listed_seasons(pages.page(SEASONS_URL, "seasons"))
    if not seasons:
        raise ReferencePageError(SEASONS_URL, "seasons")
    for year, season in seasons:
        if printed_in.get((year, season), int(year)) > last_public_year:
            logger.info("%s %s: members only", season, year)
            continue
        query = urlencode({"year": year, "season": season})
        html = pages.page(f"{SITE}/loon/reports/season_99.php?{query}", "seasons", query)
        yield from accounts(html, year, season)


def _articles(pages: PageCache, last_public_year: int) -> Iterator[Row]:
    families = listed_families(pages.page(FAMILIES_URL, "families"))
    if not families:
        raise ReferencePageError(FAMILIES_URL, "families")
    for family in families:
        url = f"{FAMILIES_URL}?{urlencode({'family': family})}"
        yield from article_index(pages.page(url, "families", family), last_public_year)


def _species_pages(
    pages: PageCache, also_named: Iterable[str], last_public_year: int
) -> Iterator[Row]:
    """
    The index lists most species by name; forms such as "Redpoll (Hoary)" have index
    pages too but are reached only by the names other pages give them. The index matches
    a name in any case, so a name differing only in case would repeat the same rows.
    """
    listed = listed_species(pages.page(SPECIES_INDEX_URL, "species"))
    if not listed:
        raise ReferencePageError(SPECIES_INDEX_URL, "species")
    first_spelling: dict[str, str] = {}
    for name in [*listed, *also_named]:
        first_spelling.setdefault(name.casefold(), name)
    for species in first_spelling.values():
        url = f"{SPECIES_INDEX_URL}?{urlencode({'species': species})}"
        yield from species_pages(pages.page(url, "species", species), species, last_public_year)


def _write_counties(path: Path) -> None:
    text = resources.files("loon_graphrag").joinpath(COUNTIES).read_text(encoding="utf-8")
    _write_text(path, text)


def _checklist(client: PageClient, out_dir: Path, force: bool) -> int:
    pdf = out_dir / CHECKLIST_PDF
    if force or not pdf.exists():
        download = client.download(CHECKLIST_URL, 0, pdf)
        if download.status != DOWNLOADED:
            raise ChecklistDownloadError(CHECKLIST_URL)
    entries = state_checklist.parse(state_checklist.pdf_text(pdf))
    state_checklist.write_checklist(out_dir, entries)
    return len(entries)


def write_rows(path: Path, rows: Iterable[Mapping[str, object]]) -> None:
    _write_text(path, "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))


def _write_text(path: Path, text: str) -> None:
    partial = path.with_name(path.name + ".part")
    partial.write_text(text, encoding="utf-8")
    partial.replace(path)
