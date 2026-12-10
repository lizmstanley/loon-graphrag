"""Download the public journal and newsletter PDFs from the MOU website."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path

import httpx

from loon_graphrag.issue import MONTH_PATTERN, Issue, Publication, issue_from_path
from loon_graphrag.mou_reference import (
    ChecklistDownloadError,
    ReferencePageError,
    fetch_reference,
)
from loon_graphrag.state_checklist import ChecklistParseError

logger = logging.getLogger(__name__)

ISSUES_URL = "https://moumn.org/loon/?family=issues"
NEWSLETTER_ISSUES_URL = "https://moumn.org/newsletter/issues/index_99.php"
USER_AGENT = "loon-graphrag-fetch/0.1 (+https://github.com/lizmstanley/loon-graphrag)"
MANIFEST_NAME = "manifest.json"
DELAY_SECONDS = 5.0
MAX_ATTEMPTS = 3
MAX_CONSECUTIVE_FAILURES = 3
# The site keeps "the last 2 years" for members; counted here as this year and last year.
MEMBERS_ONLY_YEARS = 2
TIMEOUT_SECONDS = 60.0
MOU_REFERENCE = "mou"
REFERENCE_DIR = Path("data/reference")
REFERENCE_CACHE = Path("data/reference/mou-pages")

_YEAR_RANGE = re.compile(r"(\d{4})(?:-(\d{4}))?")
_PDF_MAGIC = b"%PDF-"


@dataclass(frozen=True)
class Archive:
    """
    Where a publication's issues page lists its PDFs. `link` finds each PDF on the
    page, with a `year` group and, for an archive of single issues, an `issue` group.
    `pdf_path` is the PDF's URL relative to the issues page, formatted with `year` and
    `issue`. `part_glob` matches only the partial downloads this archive writes, since a
    cache folder can hold other files.
    """

    publication: Publication
    issues_url: str
    link: re.Pattern[str]
    pdf_path: str
    default_cache: Path
    part_glob: str


JOURNAL_ARCHIVE = Archive(
    Publication.JOURNAL,
    ISSUES_URL,
    re.compile(r"\bpdf/(?P<year>\d{4})\.pdf\b"),
    "pdf/{year}.pdf",
    Path("data/pdfs"),
    "[0-9][0-9][0-9][0-9].pdf.part",
)
NEWSLETTER_ARCHIVE = Archive(
    Publication.NEWSLETTER,
    NEWSLETTER_ISSUES_URL,
    re.compile(rf"""href\s*=\s*["'](?P<year>\d{{4}})-(?P<issue>{MONTH_PATTERN})\.pdf["']"""),
    "{year}-{issue:02}.pdf",
    Path("data/newsletter/pdfs"),
    "minnesota-birding-*.pdf.part",
)
ARCHIVES = {archive.publication: archive for archive in (JOURNAL_ARCHIVE, NEWSLETTER_ARCHIVE)}


class FileStatus(StrEnum):
    DOWNLOADED = "downloaded"
    MISSING = "missing"
    FAILED = "failed"


class Action(StrEnum):
    """What a run did for one year."""

    DOWNLOADED = "downloaded"
    CACHED = "cached"
    MISSING = "missing"
    FAILED = "failed"
    MEMBERS_ONLY = "members only"
    WOULD_DOWNLOAD = "would download"


@dataclass(frozen=True)
class ManifestEntry:
    url: str
    year: int
    status: FileStatus
    size: int | None = None
    sha256: str | None = None
    downloaded_at: str | None = None


class RetriesExhaustedError(RuntimeError):
    """fetch: a request kept failing with a server or network error."""

    def __init__(self, url: str) -> None:
        super().__init__(f"fetch: gave up after {MAX_ATTEMPTS} attempts: {url}")
        self.url = url


class IssuesPageError(RuntimeError):
    """fetch: the issues page lists no PDFs, so it is not the archive page."""

    def __init__(self, url: str) -> None:
        super().__init__(f"fetch: no PDFs listed on {url}")
        self.url = url


class FetchAbortedError(RuntimeError):
    """fetch: several files in a row failed, so the run stopped."""

    def __init__(self, failures: int) -> None:
        super().__init__(f"fetch: stopped after {failures} failed files in a row")
        self.failures = failures


class ServerBusyError(Exception):
    """fetch: the server answered 429 or 5xx; worth retrying after a pause."""

    def __init__(self, url: str, status: int) -> None:
        super().__init__(f"fetch: HTTP {status}: {url}")
        self.url = url
        self.status = status


def make_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """An HTTP client that names this tool, keeps no cookies, and follows no redirects."""
    no_cookies = CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))
    return httpx.Client(
        headers={"User-Agent": USER_AGENT},
        cookies=no_cookies,
        timeout=TIMEOUT_SECONDS,
        follow_redirects=False,
        transport=transport,
    )


def listed_issues(archive: Archive, html: str) -> list[Issue]:
    """The issues with a PDF link on the archive's issues page, in order."""
    found = {
        Issue(int(m["year"]), _optional_int(m.groupdict().get("issue")), archive.publication)
        for m in archive.link.finditer(html)
    }
    return sorted(found, key=lambda issue: issue.slug)


def _optional_int(text: str | None) -> int | None:
    return None if text is None else int(text)


def pdf_url(archive: Archive, issue: Issue) -> str:
    path = archive.pdf_path.format(year=issue.year, issue=issue.issue)
    return str(httpx.URL(archive.issues_url).join(path))


def is_members_only(year: int, current_year: int) -> bool:
    return year > last_public_year(current_year)


def last_public_year(current_year: int) -> int:
    return current_year - MEMBERS_ONLY_YEARS


@dataclass
class PoliteClient:
    """Sends one request at a time, with a pause before every request after the first."""

    client: httpx.Client
    sleep: Callable[[float], None] = time.sleep
    _has_sent: bool = field(default=False, init=False)

    def get_text(self, url: str) -> str:
        """
        @raises RetriesExhaustedError: every attempt hit a server or network error.
        @raises httpx.HTTPStatusError: the page answered with a client error.
        """

        def send() -> str:
            response = self.client.get(url)
            _raise_if_busy(url, response)
            response.raise_for_status()
            return response.text

        return self._send(url, send)

    def download(self, url: str, year: int, dest: Path) -> ManifestEntry:
        """
        Download one PDF to `dest`, through a `.part` file renamed when complete.

        @param year: the year the PDF holds, for its manifest entry.
        @returns the manifest entry: downloaded, missing (no public PDF at the URL), or
            failed (retries ran out).
        """
        part = _part_path(dest)
        try:
            body = self._send(url, lambda: self._stream_to(url, part, dest))
        except RetriesExhaustedError:
            return ManifestEntry(url, year, FileStatus.FAILED)
        finally:
            part.unlink(missing_ok=True)
        if body is None:
            return ManifestEntry(url, year, FileStatus.MISSING)
        part_size, sha256 = body
        return ManifestEntry(url, year, FileStatus.DOWNLOADED, part_size, sha256, _now())

    def _send[T](self, url: str, send: Callable[[], T]) -> T:
        for attempt in range(MAX_ATTEMPTS):
            if self._has_sent:
                self.sleep(DELAY_SECONDS * 2**attempt)
            self._has_sent = True
            try:
                return send()
            except (httpx.TransportError, ServerBusyError) as err:
                logger.warning("attempt %d of %d failed: %s", attempt + 1, MAX_ATTEMPTS, err)
                last_error = err
        raise RetriesExhaustedError(url) from last_error

    def _stream_to(self, url: str, part: Path, dest: Path) -> tuple[int, str] | None:
        """The size and SHA-256 of the PDF saved from `url`, or None if it has no public PDF."""
        with self.client.stream("GET", url) as response:
            _raise_if_busy(url, response)
            if response.status_code != httpx.codes.OK:
                return None
            digest = hashlib.sha256()
            size = 0
            with part.open("wb") as file:
                for chunk in response.iter_bytes():
                    file.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
        if not _is_pdf(part):
            return None
        part.replace(dest)
        return size, digest.hexdigest()


def _raise_if_busy(url: str, response: httpx.Response) -> None:
    if response.status_code == httpx.codes.TOO_MANY_REQUESTS or response.is_server_error:
        raise ServerBusyError(url, response.status_code)


def _is_pdf(path: Path) -> bool:
    with path.open("rb") as file:
        return file.read(len(_PDF_MAGIC)) == _PDF_MAGIC


def _part_path(dest: Path) -> Path:
    return dest.with_name(dest.name + ".part")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def read_manifest(cache_dir: Path) -> dict[Issue, ManifestEntry]:
    path = cache_dir / MANIFEST_NAME
    if not path.exists():
        return {}
    files = json.loads(path.read_text(encoding="utf-8"))["files"]
    return {
        issue_from_path(Path(name)): replace(entry, status=FileStatus(entry.status))
        for name, entry in ((name, ManifestEntry(**raw)) for name, raw in files.items())
    }


def write_manifest(cache_dir: Path, entries: dict[Issue, ManifestEntry]) -> None:
    by_name = {_pdf_name(issue): entry for issue, entry in entries.items()}
    files = {name: asdict(by_name[name]) for name in sorted(by_name)}
    path = cache_dir / MANIFEST_NAME
    partial = _part_path(path)
    partial.write_text(json.dumps({"files": files}, indent=2) + "\n", encoding="utf-8")
    partial.replace(path)


def _pdf_name(issue: Issue) -> str:
    return f"{issue.slug}.pdf"


def _entry_from_file(url: str, year: int, path: Path) -> ManifestEntry:
    with path.open("rb") as file:
        sha256 = hashlib.file_digest(file, "sha256").hexdigest()
    stat = path.stat()
    downloaded_at = datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="seconds")
    return ManifestEntry(url, year, FileStatus.DOWNLOADED, stat.st_size, sha256, downloaded_at)


def fetch_issues(
    client: PoliteClient,
    archive: Archive,
    cache_dir: Path,
    years: Iterable[int] | None,
    *,
    current_year: int,
    force: bool = False,
    dry_run: bool = False,
) -> Iterator[tuple[Issue, Action]]:
    """
    Download an archive's PDFs into `cache_dir`, recording each in the manifest. A
    journal PDF is saved as `<year>.pdf`, a newsletter PDF as
    `minnesota-birding-<year>-<month>.pdf`.

    A file already in the cache is kept unless `force` is set. A journal year the issues
    page does not list is recorded as missing without a request.

    @param years: the years to fetch, or None for every year the issues page lists.
    @param current_year: sets the members-only window, which is never fetched.
    @param dry_run: read the issues page only; download and record nothing.
    @returns per issue as each one finishes: the issue and what was done.
    @raises RetriesExhaustedError: the issues page kept failing.
    @raises IssuesPageError: the issues page lists no PDFs.
    @raises FetchAbortedError: several downloads in a row failed.
    """
    listed = listed_issues(archive, client.get_text(archive.issues_url))
    if not listed:
        raise IssuesPageError(archive.issues_url)
    manifest = read_manifest(cache_dir)
    if not dry_run:
        cache_dir.mkdir(parents=True, exist_ok=True)
        for stale in cache_dir.glob(archive.part_glob):
            stale.unlink()
    failures = 0
    for issue in _wanted(archive, listed, years):
        path = cache_dir / _pdf_name(issue)
        url = pdf_url(archive, issue)
        action = _plan(issue, path, listed, current_year, force)
        if dry_run or action is Action.MEMBERS_ONLY:
            yield issue, action
            continue
        if action is Action.WOULD_DOWNLOAD:
            entry = client.download(url, issue.year, path)
            action = Action(entry.status)
            failures = failures + 1 if action is Action.FAILED else 0
            if entry.status is not FileStatus.DOWNLOADED and path.exists():
                entry = _recorded(url, issue.year, path, manifest.get(issue))
        else:
            entry = _recorded(url, issue.year, path, manifest.get(issue))
        if manifest.get(issue) != entry:
            manifest[issue] = entry
            write_manifest(cache_dir, manifest)
        yield issue, action
        if failures >= MAX_CONSECUTIVE_FAILURES:
            raise FetchAbortedError(failures)


def _wanted(archive: Archive, listed: Sequence[Issue], years: Iterable[int] | None) -> list[Issue]:
    """
    The journal lists one PDF per year, so each year asked for is one PDF, listed or not.
    The newsletter lists several per year, so only the listed ones can be asked for.
    """
    if years is None:
        return list(listed)
    if archive.publication is Publication.JOURNAL:
        return [Issue(year) for year in years]
    wanted = set(years)
    return [issue for issue in listed if issue.year in wanted]


def _plan(
    issue: Issue,
    path: Path,
    listed: Sequence[Issue],
    current_year: int,
    force: bool,
) -> Action:
    if is_members_only(issue.year, current_year):
        return Action.MEMBERS_ONLY
    if not force and path.exists():
        return Action.CACHED
    return Action.WOULD_DOWNLOAD if issue in listed else Action.MISSING


def _recorded(url: str, year: int, path: Path, entry: ManifestEntry | None) -> ManifestEntry:
    """The manifest entry for an issue the run did not download."""
    if not path.exists():
        return ManifestEntry(url, year, FileStatus.MISSING)
    is_current = (
        entry is not None
        and entry.status is FileStatus.DOWNLOADED
        and entry.size == path.stat().st_size
    )
    return entry if is_current else _entry_from_file(url, year, path)


def year_range(text: str) -> range:
    """
    Parse `1957` or `1950-1959` into the years it names, both ends included.

    @raises argparse.ArgumentTypeError: not a year or an ascending range of years.
    """
    match = _YEAR_RANGE.fullmatch(text)
    if match is None:
        raise argparse.ArgumentTypeError(f"expected a year or a range such as 1950-1959: {text}")
    start = int(match[1])
    end = int(match[2] or start)
    if end < start:
        raise argparse.ArgumentTypeError(f"range ends before it starts: {text}")
    return range(start, end + 1)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="loon-fetch",
        description="Download public journal or newsletter PDFs, or the MOU reference data, "
        "from the MOU website.",
    )
    wanted = parser.add_mutually_exclusive_group(required=True)
    wanted.add_argument(
        "years", nargs="?", type=year_range, help="a year or range: 1957, 1950-1959"
    )
    wanted.add_argument(
        "--all", action="store_true", help="every public year (the journal is about 1.2 GB)"
    )
    wanted.add_argument(
        "--reference",
        choices=[MOU_REFERENCE],
        help="build the MOU reference files from the site's public index pages",
    )
    parser.add_argument(
        "--publication",
        type=Publication,
        choices=list(Publication),
        help="the journal (one PDF per year, the default) or the newsletter (one PDF per issue)",
    )
    parser.add_argument(
        "--cache",
        type=Path,
        help="download folder: data/pdfs for the journal, data/newsletter/pdfs for the "
        f"newsletter, {REFERENCE_CACHE} for the reference pages",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help=f"where --reference writes the reference files, {REFERENCE_DIR} by default",
    )
    parser.add_argument("--force", action="store_true", help="download again files already cached")
    parser.add_argument("--dry-run", action="store_true", help="list what would be downloaded")
    args = parser.parse_args(argv)
    pdf_only = {"--publication": args.publication, "--dry-run": args.dry_run}
    if args.reference and any(pdf_only.values()):
        parser.error(f"{', '.join(k for k, v in pdf_only.items() if v)} applies to PDFs only")
    if args.out and not args.reference:
        parser.error("--out applies to --reference only")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if args.reference:
        _fetch_reference(args.cache or REFERENCE_CACHE, args.out or REFERENCE_DIR, args.force)
        return
    archive = ARCHIVES[args.publication or Publication.JOURNAL]
    counts: Counter[Action] = Counter()
    with make_client() as http:
        results = fetch_issues(
            PoliteClient(http),
            archive,
            args.cache or archive.default_cache,
            None if args.all else args.years,
            current_year=datetime.now(UTC).year,
            force=args.force,
            dry_run=args.dry_run,
        )
        try:
            for issue, action in results:
                logger.info("%s: %s", issue.slug, action)
                counts[action] += 1
        except (
            RetriesExhaustedError,
            IssuesPageError,
            FetchAbortedError,
            httpx.HTTPStatusError,
        ) as err:
            sys.exit(str(err))
    logger.info("; ".join(f"{action}: {counts[action]}" for action in Action if counts[action]))
    if counts[Action.FAILED]:
        sys.exit(f"fetch: {counts[Action.FAILED]} files failed; run again to retry them")


def _fetch_reference(cache_dir: Path, out_dir: Path, force: bool) -> None:
    with make_client() as http:
        try:
            counts = fetch_reference(
                PoliteClient(http),
                cache_dir,
                out_dir,
                last_public_year=last_public_year(datetime.now(UTC).year),
                force=force,
            )
        except (
            RetriesExhaustedError,
            ReferencePageError,
            ChecklistDownloadError,
            ChecklistParseError,
            httpx.HTTPStatusError,
        ) as err:
            sys.exit(str(err))
    for name, rows in counts.items():
        logger.info("%s: %d rows", out_dir / name, rows)


if __name__ == "__main__":
    main()
