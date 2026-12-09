import argparse
import hashlib
import json
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest

from loon_graphrag import fetch
from loon_graphrag.fetch import (
    ISSUES_URL,
    JOURNAL_ARCHIVE,
    NEWSLETTER_ARCHIVE,
    NEWSLETTER_ISSUES_URL,
    USER_AGENT,
    Action,
    FetchAbortedError,
    FileStatus,
    IssuesPageError,
    ManifestEntry,
    PoliteClient,
    RetriesExhaustedError,
    fetch_issues,
    listed_issues,
    main,
    make_client,
    pdf_url,
    read_manifest,
    write_manifest,
    year_range,
)
from loon_graphrag.issue import Issue, Publication

CURRENT_YEAR = 2026
PDF = b"%PDF-1.4 journal body"

ISSUES_HTML = """
<fieldset><legend><a href = "pdf/1929.pdf#zoom=100">1929</a></legend>
<a href = "view_frame.php?page=1&year=1929"><img src="covers/1929-1.jpg"></a></fieldset>
<fieldset><legend><a href = "pdf/1930.pdf#zoom=100">1930</a></legend></fieldset>
<fieldset><legend><a href = "pdf/1931.pdf#zoom=100">1931</a></legend></fieldset>
<fieldset><legend><a href = "pdf/1932.pdf#zoom=100">1932</a></legend></fieldset>
<fieldset><legend><a href = "pdf/2024.pdf#zoom=100">2024</a></legend>
<a href = "pdf/issue/2024-1.pdf">Issue 1</a></fieldset>
<fieldset><legend><a href = "pdf/2025.pdf#zoom=100">2025</a></legend></fieldset>
"""

NEWSLETTER_HTML = """
<li><a href="2013-03.pdf">March 2013</a></li>
<li><a href="2013-11.pdf">November 2013</a></li>
<li><a href="2024-11.pdf">November 2024</a></li>
<li><a href="2025-01.pdf">January 2025</a></li>
<li><a href="2023-13.pdf">A typo</a></li>
<li><a href="https://moumn.org/checklist.pdf">Checklist</a></li>
"""


def newsletter(year: int, month: int) -> Issue:
    return Issue(year, month, Publication.NEWSLETTER)


class Site:
    """A fake moumn.org: the issues page plus one handler per PDF path."""

    def __init__(self, pdfs: dict[int, Callable[[], httpx.Response]] | None = None) -> None:
        self.pdfs = pdfs or {}
        self.html = ISSUES_HTML
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if str(request.url) == ISSUES_URL:
            return httpx.Response(200, text=self.html, headers={"Set-Cookie": "session=abc"})
        year = int(request.url.path.removeprefix("/loon/pdf/").removesuffix(".pdf"))
        handler = self.pdfs.get(year)
        return handler() if handler else httpx.Response(404)

    @property
    def pdf_years(self) -> list[int]:
        return [
            int(r.url.path.removeprefix("/loon/pdf/").removesuffix(".pdf"))
            for r in self.requests
            if r.url.path.endswith(".pdf")
        ]


def ok(body: bytes = PDF) -> Callable[[], httpx.Response]:
    return lambda: httpx.Response(200, content=body)


def sequence(*responses: Callable[[], httpx.Response]) -> Callable[[], httpx.Response]:
    remaining = iter(responses)
    return lambda: next(remaining)()


class CutOffStream(httpx.SyncByteStream):
    def __iter__(self) -> Iterator[bytes]:
        yield PDF[:8]
        raise httpx.ReadError("connection reset")


def run(site: Site, cache: Path, years, **options) -> tuple[list[tuple[int, Action]], list[float]]:
    sleeps: list[float] = []
    with make_client(httpx.MockTransport(site)) as http:
        client = PoliteClient(http, sleep=sleeps.append)
        found = fetch_issues(
            client, JOURNAL_ARCHIVE, cache, years, current_year=CURRENT_YEAR, **options
        )
        results = [(issue.year, action) for issue, action in found]
    return results, sleeps


class NewsletterSite:
    """A fake newsletter archive: the issues page plus a PDF for every listed issue."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if str(request.url) == NEWSLETTER_ISSUES_URL:
            return httpx.Response(200, text=NEWSLETTER_HTML)
        return httpx.Response(200, content=PDF)


def run_newsletter(cache: Path, years) -> tuple[list[tuple[Issue, Action]], NewsletterSite]:
    site = NewsletterSite()
    with make_client(httpx.MockTransport(site)) as http:
        client = PoliteClient(http, sleep=lambda _: None)
        found = fetch_issues(client, NEWSLETTER_ARCHIVE, cache, years, current_year=CURRENT_YEAR)
        return list(found), site


def test_downloads_a_year_and_records_it(tmp_path):
    site = Site({1929: ok()})

    results, sleeps = run(site, tmp_path, [1929])

    assert results == [(1929, Action.DOWNLOADED)]
    assert (tmp_path / "1929.pdf").read_bytes() == PDF
    entry = read_manifest(tmp_path)[Issue(1929)]
    assert (entry.url, entry.status, entry.size, entry.sha256) == (
        "https://moumn.org/loon/pdf/1929.pdf",
        FileStatus.DOWNLOADED,
        len(PDF),
        hashlib.sha256(PDF).hexdigest(),
    )
    assert entry.downloaded_at is not None
    assert sleeps == [5.0]
    assert {r.headers["User-Agent"] for r in site.requests} == {USER_AGENT}


def test_sends_no_cookie_the_site_set(tmp_path):
    site = Site({1929: ok()})

    run(site, tmp_path, [1929])

    assert [r.headers.get("Cookie") for r in site.requests] == [None, None]


def test_waits_before_every_request_after_the_first(tmp_path):
    site = Site({1929: ok(), 1930: ok(), 1931: ok()})

    _, sleeps = run(site, tmp_path, [1929, 1930, 1931])

    assert sleeps == [5.0, 5.0, 5.0]


def test_all_fetches_every_listed_public_year(tmp_path):
    site = Site({year: ok() for year in (1929, 1930, 1931, 1932, 2024)})

    results, _ = run(site, tmp_path, None)

    assert results == [
        (1929, Action.DOWNLOADED),
        (1930, Action.DOWNLOADED),
        (1931, Action.DOWNLOADED),
        (1932, Action.DOWNLOADED),
        (2024, Action.DOWNLOADED),
        (2025, Action.MEMBERS_ONLY),
    ]
    assert site.pdf_years == [1929, 1930, 1931, 1932, 2024]


def test_cached_file_is_not_downloaded_again(tmp_path):
    site = Site({1929: ok(), 1930: ok()})
    run(site, tmp_path, [1929])
    manifest = (tmp_path / "manifest.json").read_text()

    results, _ = run(site, tmp_path, [1929, 1930])

    assert results == [(1929, Action.CACHED), (1930, Action.DOWNLOADED)]
    assert site.pdf_years == [1929, 1930]
    assert (
        json.loads((tmp_path / "manifest.json").read_text())["files"]["1929.pdf"]
        == (json.loads(manifest)["files"]["1929.pdf"])
    )


@pytest.mark.parametrize(
    ("status", "action"),
    [
        pytest.param(404, Action.MISSING, id="missing"),
        pytest.param(503, Action.FAILED, id="failed"),
    ],
)
def test_unsuccessful_forced_download_keeps_the_cached_file_recorded(tmp_path, status, action):
    site = Site({1929: sequence(ok(), *[lambda: httpx.Response(status)] * 3)})
    run(site, tmp_path, [1929])

    results, _ = run(site, tmp_path, [1929], force=True)

    assert results == [(1929, action)]
    assert (tmp_path / "1929.pdf").read_bytes() == PDF
    assert read_manifest(tmp_path)[Issue(1929)].status is FileStatus.DOWNLOADED


def test_cached_file_that_changed_size_is_recorded_again(tmp_path):
    site = Site({1929: ok()})
    run(site, tmp_path, [1929])
    (tmp_path / "1929.pdf").write_bytes(b"%PDF-a longer file put here by hand")

    run(site, tmp_path, [1929])

    entry = read_manifest(tmp_path)[Issue(1929)]
    assert entry.sha256 == hashlib.sha256(b"%PDF-a longer file put here by hand").hexdigest()


def test_force_downloads_a_cached_file_again(tmp_path):
    site = Site({1929: sequence(ok(b"%PDF-old"), ok(b"%PDF-new"))})
    run(site, tmp_path, [1929])

    results, _ = run(site, tmp_path, [1929], force=True)

    assert results == [(1929, Action.DOWNLOADED)]
    assert (tmp_path / "1929.pdf").read_bytes() == b"%PDF-new"
    assert read_manifest(tmp_path)[Issue(1929)].sha256 == hashlib.sha256(b"%PDF-new").hexdigest()


def test_resume_records_a_finished_file_and_clears_a_cut_off_one(tmp_path):
    (tmp_path / "1929.pdf").write_bytes(PDF)
    (tmp_path / "1930.pdf.part").write_bytes(PDF[:4])
    (tmp_path / "browser.part").write_bytes(b"not ours")
    (tmp_path / "1930-1.pdf.part").write_bytes(b"not ours either")
    site = Site({1929: ok(), 1930: ok()})

    results, _ = run(site, tmp_path, [1929, 1930])

    assert results == [(1929, Action.CACHED), (1930, Action.DOWNLOADED)]
    assert site.pdf_years == [1930]
    assert read_manifest(tmp_path)[Issue(1929)].sha256 == hashlib.sha256(PDF).hexdigest()
    assert sorted(p.name for p in tmp_path.glob("*.part")) == ["1930-1.pdf.part", "browser.part"]


def test_year_not_listed_is_missing_without_a_request(tmp_path):
    site = Site()

    results, _ = run(site, tmp_path, [1928])

    assert results == [(1928, Action.MISSING)]
    assert site.pdf_years == []
    assert read_manifest(tmp_path)[Issue(1928)].status is FileStatus.MISSING


def test_listed_year_answering_404_is_missing_and_asked_again_next_run(tmp_path):
    site = Site({1931: ok()})

    first, _ = run(site, tmp_path, [1930, 1931])
    second, _ = run(site, tmp_path, [1930])

    assert first == [(1930, Action.MISSING), (1931, Action.DOWNLOADED)]
    assert second == [(1930, Action.MISSING)]
    assert site.pdf_years == [1930, 1931, 1930]
    assert not (tmp_path / "1930.pdf").exists()


def test_year_recorded_missing_is_downloaded_once_listed(tmp_path):
    site = Site({1957: ok()})
    run(site, tmp_path, [1957])
    site.html += '<a href = "pdf/1957.pdf#zoom=100">1957</a>'

    results, _ = run(site, tmp_path, [1957])

    assert results == [(1957, Action.DOWNLOADED)]
    assert read_manifest(tmp_path)[Issue(1957)].status is FileStatus.DOWNLOADED


def test_issues_page_listing_no_years_stops_the_run(tmp_path):
    site = Site()
    site.html = "<html>Bandwidth limit exceeded</html>"

    with pytest.raises(IssuesPageError, match="no PDFs"):
        run(site, tmp_path, [1929])

    assert list(tmp_path.iterdir()) == []


def test_html_instead_of_a_pdf_is_missing_and_not_kept(tmp_path):
    site = Site({1929: ok(b"<html>Please log in</html>")})

    results, _ = run(site, tmp_path, [1929])

    assert results == [(1929, Action.MISSING)]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["manifest.json"]


def test_members_only_years_are_skipped_without_a_request(tmp_path):
    site = Site({2024: ok(), 2025: ok(), 2026: ok()})

    results, _ = run(site, tmp_path, [2024, 2025, 2026])

    assert results == [
        (2024, Action.DOWNLOADED),
        (2025, Action.MEMBERS_ONLY),
        (2026, Action.MEMBERS_ONLY),
    ]
    assert site.pdf_years == [2024]
    assert set(read_manifest(tmp_path)) == {Issue(2024)}


def test_retries_a_server_error_with_backoff(tmp_path):
    site = Site({1929: sequence(lambda: httpx.Response(503), lambda: httpx.Response(429), ok())})

    results, sleeps = run(site, tmp_path, [1929])

    assert results == [(1929, Action.DOWNLOADED)]
    assert sleeps == [5.0, 10.0, 20.0]


def test_cut_off_download_leaves_no_file_behind(tmp_path):
    site = Site({1929: lambda: httpx.Response(200, stream=CutOffStream())})

    results, sleeps = run(site, tmp_path, [1929])

    assert results == [(1929, Action.FAILED)]
    assert sleeps == [5.0, 10.0, 20.0]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["manifest.json"]
    assert read_manifest(tmp_path)[Issue(1929)].status is FileStatus.FAILED


def test_failed_year_is_tried_again_on_the_next_run(tmp_path):
    site = Site({1929: sequence(*[lambda: httpx.Response(500)] * 3, ok())})
    run(site, tmp_path, [1929])

    results, _ = run(site, tmp_path, [1929])

    assert results == [(1929, Action.DOWNLOADED)]


def test_stops_after_three_failed_files_in_a_row(tmp_path):
    down = lambda: httpx.Response(502)  # noqa: E731
    site = Site({year: down for year in (1929, 1930, 1931, 1932)})

    with pytest.raises(FetchAbortedError, match="3 failed files in a row"):
        run(site, tmp_path, [1929, 1930, 1931, 1932])

    assert sorted(set(site.pdf_years)) == [1929, 1930, 1931]
    assert {e.status for e in read_manifest(tmp_path).values()} == {FileStatus.FAILED}


def test_cached_years_between_failures_do_not_reset_the_count(tmp_path):
    down = lambda: httpx.Response(502)  # noqa: E731
    (tmp_path / "1930.pdf").write_bytes(PDF)
    (tmp_path / "1932.pdf").write_bytes(PDF)
    site = Site({1929: down, 1931: down, 2024: down})

    with pytest.raises(FetchAbortedError):
        run(site, tmp_path, [1929, 1930, 1931, 1932, 2024])


def test_a_success_resets_the_failure_count(tmp_path):
    down = lambda: httpx.Response(502)  # noqa: E731
    site = Site({1929: down, 1930: down, 1931: ok(), 1932: down})

    results, _ = run(site, tmp_path, [1929, 1930, 1931, 1932])

    assert [action for _, action in results] == [
        Action.FAILED,
        Action.FAILED,
        Action.DOWNLOADED,
        Action.FAILED,
    ]


def test_issues_page_that_keeps_failing_stops_the_run(tmp_path):
    with (
        make_client(httpx.MockTransport(lambda _: httpx.Response(503))) as http,
        pytest.raises(RetriesExhaustedError, match=r"\?family=issues"),
    ):
        list(
            fetch_issues(
                PoliteClient(http, sleep=lambda _: None),
                JOURNAL_ARCHIVE,
                tmp_path,
                [1929],
                current_year=2026,
            )
        )


def test_dry_run_downloads_and_records_nothing(tmp_path):
    (tmp_path / "1929.pdf").write_bytes(PDF)
    site = Site({1930: ok()})

    results, _ = run(site, tmp_path, [1928, 1929, 1930, 2025], dry_run=True)

    assert results == [
        (1928, Action.MISSING),
        (1929, Action.CACHED),
        (1930, Action.WOULD_DOWNLOAD),
        (2025, Action.MEMBERS_ONLY),
    ]
    assert [str(r.url) for r in site.requests] == [ISSUES_URL]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["1929.pdf"]


def test_manifest_round_trips(tmp_path):
    entries = {
        Issue(1929): ManifestEntry("u1929", 1929, FileStatus.DOWNLOADED, 5, "ab", "t"),
        Issue(1928): ManifestEntry("u1928", 1928, FileStatus.MISSING),
        newsletter(2022, 3): ManifestEntry("u2022-03", 2022, FileStatus.DOWNLOADED, 5, "cd", "t"),
    }

    write_manifest(tmp_path, entries)

    assert read_manifest(tmp_path) == entries


def test_journal_issues_page_lists_whole_year_links_only():
    assert listed_issues(JOURNAL_ARCHIVE, ISSUES_HTML) == [
        Issue(year) for year in (1929, 1930, 1931, 1932, 2024, 2025)
    ]


def test_newsletter_issues_page_lists_its_issue_pdfs_only():
    assert listed_issues(NEWSLETTER_ARCHIVE, NEWSLETTER_HTML) == [
        newsletter(2013, 3),
        newsletter(2013, 11),
        newsletter(2024, 11),
        newsletter(2025, 1),
    ]


@pytest.mark.parametrize(
    ("archive", "issue", "url"),
    [
        pytest.param(
            JOURNAL_ARCHIVE, Issue(1957), "https://moumn.org/loon/pdf/1957.pdf", id="journal"
        ),
        pytest.param(
            NEWSLETTER_ARCHIVE,
            newsletter(2022, 3),
            "https://moumn.org/newsletter/issues/2022-03.pdf",
            id="newsletter",
        ),
    ],
)
def test_pdf_url(archive, issue, url):
    assert pdf_url(archive, issue) == url


def test_newsletter_fetches_the_listed_public_issues_of_the_years_asked(tmp_path):
    results, site = run_newsletter(tmp_path, [2013, 2024, 2025])

    assert results == [
        (newsletter(2013, 3), Action.DOWNLOADED),
        (newsletter(2013, 11), Action.DOWNLOADED),
        (newsletter(2024, 11), Action.DOWNLOADED),
        (newsletter(2025, 1), Action.MEMBERS_ONLY),
    ]
    assert [r.url.path for r in site.requests[1:]] == [
        "/newsletter/issues/2013-03.pdf",
        "/newsletter/issues/2013-11.pdf",
        "/newsletter/issues/2024-11.pdf",
    ]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "manifest.json",
        "minnesota-birding-2013-03.pdf",
        "minnesota-birding-2013-11.pdf",
        "minnesota-birding-2024-11.pdf",
    ]
    assert read_manifest(tmp_path)[newsletter(2013, 11)].url == (
        "https://moumn.org/newsletter/issues/2013-11.pdf"
    )


def test_newsletter_run_clears_only_its_own_cut_off_downloads(tmp_path):
    (tmp_path / "minnesota-birding-2013-11.pdf.part").write_bytes(PDF[:4])
    (tmp_path / "1930.pdf.part").write_bytes(PDF[:4])

    run_newsletter(tmp_path, [2012])

    assert [p.name for p in tmp_path.glob("*.part")] == ["1930.pdf.part"]


def test_newsletter_year_with_no_listed_issue_fetches_nothing(tmp_path):
    results, site = run_newsletter(tmp_path, [2012])

    assert results == []
    assert [str(r.url) for r in site.requests] == [NEWSLETTER_ISSUES_URL]


@pytest.mark.parametrize(
    ("text", "years"),
    [
        pytest.param("1957", [1957], id="one-year"),
        pytest.param("1950-1953", [1950, 1951, 1952, 1953], id="range"),
        pytest.param("1950-1950", [1950], id="one-year-range"),
    ],
)
def test_year_range(text, years):
    assert list(year_range(text)) == years


@pytest.mark.parametrize("text", ["57", "1959-1950", "1950-", "1950..1959", "all"])
def test_year_range_rejects(text):
    with pytest.raises(argparse.ArgumentTypeError):
        year_range(text)


def test_cli_exits_nonzero_when_a_file_failed(tmp_path, monkeypatch):
    site = Site({1929: lambda: httpx.Response(500), 1930: ok()})
    real_client = fetch.make_client
    real_polite = fetch.PoliteClient
    monkeypatch.setattr(fetch, "make_client", lambda: real_client(httpx.MockTransport(site)))
    monkeypatch.setattr(fetch, "PoliteClient", lambda http: real_polite(http, sleep=lambda _: None))

    with pytest.raises(SystemExit, match="1 files failed"):
        main(["1929-1930", "--cache", str(tmp_path)])

    assert (tmp_path / "1930.pdf").exists()
