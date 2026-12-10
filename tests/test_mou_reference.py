import json
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from test_state_checklist import TEXT

from loon_graphrag import fetch, mou_reference, state_checklist
from loon_graphrag.fetch import PoliteClient, make_client
from loon_graphrag.mou_reference import (
    ARTICLE_INDEX,
    CHECKLIST_PDF,
    CHECKLIST_URL,
    COUNTIES,
    ISSUE_PAGES,
    SEASONAL_REPORT_PAGES,
    SEASONAL_REPORTS,
    SPECIES_PAGES,
    ChecklistDownloadError,
    PageCache,
    ReferencePageError,
    accounts,
    article_index,
    fetch_reference,
    issue_pages,
    listed_families,
    listed_seasons,
    listed_species,
    seasonal_report_pages,
    species_pages,
)
from loon_graphrag.state_checklist import STATE_CHECKLIST

LAST_PUBLIC_YEAR = 2024

VIEWER_HTML = """
loon['1935'] = new Array('35',1,noissue,noissue,8,36,'');
loon['2024'] = new Array('214',1,49,97,153,215,'');
loon['2025'] = new Array('224',1,45,101,157,225,'');
<select id='year'><option value='1935'>1935 [7]</option></select>
<select id="season" class="season notes">
<option value='1958,0,27'>1957 </option>
<option value='2024,10,34'>2023 Summer</option>
<option value='2025,55,90'>2024 Summer</option>
</select>
"""

SEASONS_HTML = """
<tr><td><a href='season_99.php?year=2023&season=Summer'>2023&nbsp;&nbsp;</a></td>
<td><a href='season_99.php?year=2023&season=Summer'>Summer</a></td></tr>
<tr><td><a href='season_99.php?year=2024&season=Summer'>2024&nbsp;&nbsp;</a></td>
<td><a href='season_99.php?year=2024&season=Summer'>Summer</a></td></tr>
"""

SEASON_HTML = """
<tr><td colspan='6' align='center' class='hdr' bgcolor='#99cccc'><b>Geese</b></td></tr>
<tr bgcolor='#E5E5E5'><td nowrap><a name='Ross's Goose' href="../../gallery/right_page.php?\
region=MN&amp;species=Ross's Goose"><b>Ross's Goose</b></a><br><i>(Anser rossii)</i></td>\
<td valign='center'> Third summer record: <b>6/27</b> Kandiyohi &dagger;RAE.
</td></tr>
<tr bgcolor='#D5D5D5'><td nowrap><a name='Great Egret' href="x"><b>American Egret</b></a>\
</td><td valign='center'><div style="float:right">
<img class='lazy' src='' data-src="../../nesting/nest.php?species=Great Egret" width=104px>\
</div> Seen in 21 counties.
</td></tr>
<tr bgcolor='#E5E5E5'><td nowrap><a name='Redpoll (Hoary)' href="x"><b>Hoary Redpoll</b></a>\
</td><td valign='center'> One at Sax-Zim Bog.
</td></tr>
"""

FAMILIES_HTML = """
<a href="?family=Loons">Loons</a><a href="./?family=issues">Issues</a>
<a href="?family=Loons">Loons</a>
"""

FAMILY_HTML = """
<tr><td colspan=2><a name = "Red-throated Loon" href="../gallery/right_page.php?\
species=Red-throated Loon" ><b>Red-throated Loon</b> </a></td><th>Vol.</th></tr>
<tr VALIGN="TOP" bgcolor="#E5E5E5" id="r1"><td>1939</td><td>The Red-throated Loon in \
Minnesota</td><td><a href="view_frame.php?page=21&year=1939">11</a></td><td>21</td><td>N</td></tr>
<tr VALIGN="TOP" bgcolor="#D5D5D5" id="r3"><td>1946</td><td>Further Observations</td><td><a \
href="view_frame.php?page=11&year=1946">18</a></td><td>11-12</td><td>NP</td></tr>
<tr><td colspan=5>&nbsp;</td></tr>
<tr VALIGN="TOP" bgcolor="#D5D5D5" id="r4"><td>1937</td><td>Loons</td><td><a \
href="view_frame.php?page=6&year=1937">9(3-4)</a></td><td>6</td><td>N</td></tr>
<tr><td colspan=2><a name = "Common loon" href="x" ><b>Common loon</b> </a></td></tr>
<tr VALIGN="TOP" bgcolor="#E5E5E5" id="r8"><td>2024</td><td>Loon Nesting</td><td><a \
href="view_frame.php?page=3&year=2024">96</a></td><td>3</td><td>A</td></tr>
<tr VALIGN="TOP" bgcolor="#E5E5E5" id="r9"><td>2025</td><td>Loons in 2025</td><td><a \
href="view_frame.php?page=3&year=2025">97</a></td><td>3</td><td>A</td></tr>
"""

SPECIES_INDEX_HTML = """
<select id='species' onchange='change_species()'>
<OPTION value="Ross's Goose">Ross's Goose
<OPTION value="Common Loon">Common Loon
</select>
"""

SPECIES_HTML = """
<tr><td>1961</td><td>[33]</td><td colspan=2><a id='57' class='ref' data-block='4'>2</a>, \
<a id='58' class='ref' data-block='32'>b32</a>-<a id='59' class='ref' data-block='35'>31</a>\
</td></tr>
<tr><td>2024</td><td>[96]</td><td colspan=2><a id='60' class='ref' data-block='17'>17</a>\
</td></tr>
<tr><td>2025</td><td>[97]</td><td colspan=2><a id='61' class='ref' data-block='18'>18</a>\
</td></tr>
"""


def test_issue_pages_keeps_public_volumes_and_unpublished_issues():
    assert issue_pages(VIEWER_HTML, LAST_PUBLIC_YEAR) == [
        {
            "year": "1935",
            "spring": "1",
            "summer": "noissue",
            "fall": "noissue",
            "winter": "8",
            "last": "35",
        },
        {
            "year": "2024",
            "spring": "1",
            "summer": "49",
            "fall": "97",
            "winter": "153",
            "last": "214",
        },
    ]


def test_seasonal_report_pages_reads_each_report_and_its_printing_volume():
    assert seasonal_report_pages(VIEWER_HTML) == [
        {"year": 1957, "season": "", "issue": 1958, "first": 0, "last": 27},
        {"year": 2023, "season": "Summer", "issue": 2024, "first": 10, "last": 34},
        {"year": 2024, "season": "Summer", "issue": 2025, "first": 55, "last": 90},
    ]


def test_listed_seasons_reads_each_linked_report_once():
    assert listed_seasons(SEASONS_HTML) == [("2023", "Summer"), ("2024", "Summer")]


def test_accounts_file_each_note_under_the_species_the_row_names():
    assert accounts(SEASON_HTML, "2023", "Summer") == [
        {
            "species": "Ross's Goose",
            "year": "2023",
            "season": "Summer",
            "note": " Third summer record: <b>6/27</b> Kandiyohi &dagger;RAE.\n",
        },
        {
            "species": "Great Egret",
            "year": "2023",
            "season": "Summer",
            "note": " Seen in 21 counties.\n",
        },
        {
            "species": "Redpoll (Hoary)",
            "year": "2023",
            "season": "Summer",
            "note": " One at Sax-Zim Bog.\n",
        },
    ]


def test_listed_families_leaves_out_the_issues_page():
    assert listed_families(FAMILIES_HTML) == ["Loons"]


def test_article_index_reads_page_ranges_and_leaves_out_members_only_volumes():
    assert article_index(FAMILY_HTML, LAST_PUBLIC_YEAR) == [
        {
            "species": "Red-throated Loon",
            "type": "N",
            "headline": "The Red-throated Loon in Minnesota",
            "vol": 11,
            "page1": 21,
            "page2": "",
        },
        {
            "species": "Red-throated Loon",
            "type": "NP",
            "headline": "Further Observations",
            "vol": 18,
            "page1": 11,
            "page2": "12",
        },
        {
            "species": "Red-throated Loon",
            "type": "N",
            "headline": "Loons",
            "vol": 9,
            "page1": 6,
            "page2": "",
        },
        {
            "species": "Common loon",
            "type": "A",
            "headline": "Loon Nesting",
            "vol": 96,
            "page1": 3,
            "page2": "",
        },
    ]


def test_listed_species_reads_the_index_choices():
    assert listed_species(SPECIES_INDEX_HTML) == ["Ross's Goose", "Common Loon"]


def test_species_pages_count_pdf_pages_and_leave_out_members_only_volumes():
    assert species_pages(SPECIES_HTML, "Common Loon", LAST_PUBLIC_YEAR) == [
        {"species": "Common Loon", "year": 1961, "first": 4, "last": 4},
        {"species": "Common Loon", "year": 1961, "first": 32, "last": 35},
        {"species": "Common Loon", "year": 2024, "first": 17, "last": 17},
    ]


class ReferenceSite:
    """A fake moumn.org serving one page per URL the reference fetch reads."""

    def __init__(self, checklist_status: int = 200) -> None:
        self.requests: list[httpx.Request] = []
        self.checklist_status = checklist_status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url == CHECKLIST_URL:
            return httpx.Response(self.checklist_status, content=b"%PDF-1.4 checklist")
        query = parse_qs(request.url.query.decode())
        pages = {
            "/loon/view_frame_99.php": VIEWER_HTML,
            "/loon/reports/index_99.php": SEASONS_HTML,
            "/loon/reports/season_99.php": SEASON_HTML,
            "/loon/index_ref_99.php": SPECIES_HTML if "species" in query else SPECIES_INDEX_HTML,
            "/loon/": FAMILY_HTML if "family" in query else FAMILIES_HTML,
        }
        return httpx.Response(200, text=pages[request.url.path])

    def asked(self, path: str, name: str) -> list[str]:
        return [
            parse_qs(r.url.query.decode())[name][0]
            for r in self.requests
            if r.url.path == path and name in parse_qs(r.url.query.decode())
        ]


@pytest.fixture
def checklist_text(monkeypatch):
    monkeypatch.setattr(state_checklist, "pdf_text", lambda pdf: TEXT.format(total=5))


def run(site: ReferenceSite, tmp_path: Path, **options) -> tuple[dict[str, int], list[float]]:
    sleeps: list[float] = []
    with make_client(httpx.MockTransport(site)) as http:
        counts = fetch_reference(
            PoliteClient(http, sleep=sleeps.append),
            tmp_path / "pages",
            tmp_path / "reference",
            last_public_year=LAST_PUBLIC_YEAR,
            **options,
        )
    return counts, sleeps


def read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_fetch_writes_every_reference_file(tmp_path, checklist_text):
    site = ReferenceSite()

    counts, _ = run(site, tmp_path)

    out = tmp_path / "reference"
    assert counts == {
        ISSUE_PAGES: 2,
        SEASONAL_REPORT_PAGES: 2,
        SEASONAL_REPORTS: 3,
        ARTICLE_INDEX: 4,
        SPECIES_PAGES: 15,
        STATE_CHECKLIST: 7,
    }
    assert [row["year"] for row in read(out / ISSUE_PAGES)] == ["1935", "2024"]
    assert read(out / SEASONAL_REPORTS)[0]["species"] == "Ross's Goose"
    assert len(read(out / STATE_CHECKLIST)) == 7
    assert (out / CHECKLIST_PDF).read_bytes() == b"%PDF-1.4 checklist"
    assert read(out / COUNTIES)[0]["county"] == "Aitkin"
    assert len(read(out / COUNTIES)) == 87


def test_fetch_skips_reports_a_members_only_volume_prints(tmp_path, checklist_text):
    site = ReferenceSite()

    run(site, tmp_path)

    assert site.asked("/loon/reports/season_99.php", "year") == ["2023"]


def test_fetch_asks_the_index_once_for_each_name_any_page_gives(tmp_path, checklist_text):
    site = ReferenceSite()

    run(site, tmp_path)

    assert site.asked("/loon/index_ref_99.php", "species") == [
        "Ross's Goose",
        "Common Loon",
        "Red-throated Loon",
        "Great Egret",
        "Redpoll (Hoary)",
    ]


def test_fetch_requests_each_page_once_and_waits_between_requests(tmp_path, checklist_text):
    site = ReferenceSite()

    _, sleeps = run(site, tmp_path)

    urls = [str(r.url) for r in site.requests]
    assert len(urls) == len(set(urls)) == 12
    assert sleeps == [fetch.DELAY_SECONDS] * 11


def test_rerun_reads_saved_pages_without_a_request(tmp_path, checklist_text):
    run(ReferenceSite(), tmp_path)
    site = ReferenceSite()

    counts, _ = run(site, tmp_path)

    assert site.requests == []
    assert counts[SPECIES_PAGES] == 15


def test_force_requests_every_page_again(tmp_path, checklist_text):
    run(ReferenceSite(), tmp_path)
    site = ReferenceSite()

    run(site, tmp_path, force=True)

    assert len(site.requests) == 12


def test_viewer_page_without_reports_stops_the_run(tmp_path, checklist_text, monkeypatch):
    monkeypatch.setattr(mou_reference, "VIEWER_URL", "https://moumn.org/loon/reports/index_99.php")

    with pytest.raises(ReferencePageError) as caught:
        run(ReferenceSite(), tmp_path)

    assert caught.value.missing == "reports"
    assert not (tmp_path / "reference").exists()


@pytest.mark.parametrize(
    ("argv", "named"),
    [
        pytest.param(["--reference", "mou", "--dry-run"], "--dry-run", id="dry-run"),
        pytest.param(
            ["--reference", "mou", "--publication", "newsletter"], "--publication", id="publication"
        ),
        pytest.param(["--all", "--out", "x"], "--out", id="out-without-reference"),
    ],
)
def test_cli_refuses_options_the_mode_does_not_use(argv, named, capsys):
    with pytest.raises(SystemExit):
        fetch.main(argv)

    assert f"error: {named} applies to" in capsys.readouterr().err


@pytest.mark.parametrize("status", [404, 503])
def test_checklist_that_cannot_be_downloaded_stops_the_run(tmp_path, checklist_text, status):
    with pytest.raises(ChecklistDownloadError):
        run(ReferenceSite(checklist_status=status), tmp_path)


def test_forced_checklist_that_fails_does_not_parse_the_old_one(tmp_path, checklist_text):
    run(ReferenceSite(), tmp_path)

    with pytest.raises(ChecklistDownloadError):
        run(ReferenceSite(checklist_status=503), tmp_path, force=True)


def test_saved_page_reads_back_with_its_line_endings(tmp_path):
    with make_client(httpx.MockTransport(lambda r: httpx.Response(200, text="a\r\nb"))) as http:
        pages = PageCache(PoliteClient(http, sleep=lambda _: None), tmp_path)
        first = pages.page("https://moumn.org/loon/", "families")
        again = pages.page("https://moumn.org/loon/", "families")

    assert first == again == "a\r\nb"
