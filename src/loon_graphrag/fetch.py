"""Download the public journal PDFs, one file per year, from the MOU website."""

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

logger = logging.getLogger(__name__)

ISSUES_URL = "https://moumn.org/loon/?family=issues"
USER_AGENT = "loon-graphrag-fetch/0.1 (+https://github.com/lizmstanley/loon-graphrag)"
DEFAULT_CACHE_DIR = Path("data/pdfs")
MANIFEST_NAME = "manifest.json"
DELAY_SECONDS = 5.0
MAX_ATTEMPTS = 3
MAX_CONSECUTIVE_FAILURES = 3
# The site keeps "the last 2 years" for members; counted here as this year and last year.
MEMBERS_ONLY_YEARS = 2
TIMEOUT_SECONDS = 60.0

_YEAR_LINK = re.compile(r"\bpdf/(\d{4})\.pdf\b")
_YEAR_RANGE = re.compile(r"(\d{4})(?:-(\d{4}))?")
_PDF_MAGIC = b"%PDF-"
_PDF_PART_GLOB = "[0-9][0-9][0-9][0-9].pdf.part"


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
    """fetch: the issues page lists no year PDFs, so it is not the archive page."""

    def __init__(self, url: str) -> None:
        super().__init__(f"fetch: no year PDFs listed on {url}")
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


def listed_years(html: str) -> list[int]:
    """The years with a whole-year PDF link on the issues page, in order."""
    return sorted({int(year) for year in _YEAR_LINK.findall(html)})


def year_pdf_url(year: int) -> str:
    return str(httpx.URL(ISSUES_URL).join(f"pdf/{year}.pdf"))


def is_members_only(year: int, current_year: int) -> bool:
    return year > current_year - MEMBERS_ONLY_YEARS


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

    def download(self, year: int, dest: Path) -> ManifestEntry:
        """
        Download one year's PDF to `dest`, through a `.part` file renamed when complete.

        @returns the manifest entry: downloaded, missing (no public PDF at the URL), or
            failed (retries ran out).
        """
        url = year_pdf_url(year)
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


def read_manifest(cache_dir: Path) -> dict[int, ManifestEntry]:
    path = cache_dir / MANIFEST_NAME
    if not path.exists():
        return {}
    files = json.loads(path.read_text(encoding="utf-8"))["files"]
    entries = (ManifestEntry(**raw) for raw in files.values())
    return {entry.year: replace(entry, status=FileStatus(entry.status)) for entry in entries}


def write_manifest(cache_dir: Path, entries: dict[int, ManifestEntry]) -> None:
    files = {f"{year}.pdf": asdict(entries[year]) for year in sorted(entries)}
    path = cache_dir / MANIFEST_NAME
    partial = _part_path(path)
    partial.write_text(json.dumps({"files": files}, indent=2) + "\n", encoding="utf-8")
    partial.replace(path)


def _entry_from_file(year: int, path: Path) -> ManifestEntry:
    with path.open("rb") as file:
        sha256 = hashlib.file_digest(file, "sha256").hexdigest()
    stat = path.stat()
    downloaded_at = datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="seconds")
    return ManifestEntry(
        year_pdf_url(year), year, FileStatus.DOWNLOADED, stat.st_size, sha256, downloaded_at
    )


def fetch_years(
    client: PoliteClient,
    cache_dir: Path,
    years: Iterable[int] | None,
    *,
    current_year: int,
    force: bool = False,
    dry_run: bool = False,
) -> Iterator[tuple[int, Action]]:
    """
    Download whole-year PDFs into `cache_dir` as `<year>.pdf`, recording each in the manifest.

    A file already in the cache is kept unless `force` is set. A year the issues page does
    not list is recorded as missing without a request.

    @param years: the years to fetch, or None for every year the issues page lists.
    @param current_year: sets the members-only window, which is never fetched.
    @param dry_run: read the issues page only; download and record nothing.
    @returns per year as each one finishes: the year and what was done.
    @raises RetriesExhaustedError: the issues page kept failing.
    @raises IssuesPageError: the issues page lists no years.
    @raises FetchAbortedError: several downloads in a row failed.
    """
    listed = listed_years(client.get_text(ISSUES_URL))
    if not listed:
        raise IssuesPageError(ISSUES_URL)
    manifest = read_manifest(cache_dir)
    if not dry_run:
        cache_dir.mkdir(parents=True, exist_ok=True)
        for stale in cache_dir.glob(_PDF_PART_GLOB):
            stale.unlink()
    failures = 0
    for year in listed if years is None else years:
        path = cache_dir / f"{year}.pdf"
        action = _plan(year, path, listed, current_year, force)
        if dry_run or action is Action.MEMBERS_ONLY:
            yield year, action
            continue
        if action is Action.WOULD_DOWNLOAD:
            entry = client.download(year, path)
            action = Action(entry.status)
            failures = failures + 1 if action is Action.FAILED else 0
            if entry.status is not FileStatus.DOWNLOADED and path.exists():
                entry = _recorded(year, path, manifest.get(year))
        else:
            entry = _recorded(year, path, manifest.get(year))
        if manifest.get(year) != entry:
            manifest[year] = entry
            write_manifest(cache_dir, manifest)
        yield year, action
        if failures >= MAX_CONSECUTIVE_FAILURES:
            raise FetchAbortedError(failures)


def _plan(
    year: int,
    path: Path,
    listed: Sequence[int],
    current_year: int,
    force: bool,
) -> Action:
    if is_members_only(year, current_year):
        return Action.MEMBERS_ONLY
    if not force and path.exists():
        return Action.CACHED
    return Action.WOULD_DOWNLOAD if year in listed else Action.MISSING


def _recorded(year: int, path: Path, entry: ManifestEntry | None) -> ManifestEntry:
    """The manifest entry for a year the run did not download."""
    if not path.exists():
        return ManifestEntry(year_pdf_url(year), year, FileStatus.MISSING)
    is_current = (
        entry is not None
        and entry.status is FileStatus.DOWNLOADED
        and entry.size == path.stat().st_size
    )
    return entry if is_current else _entry_from_file(year, path)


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
        description="Download public journal PDFs, one file per year, from the MOU website.",
    )
    wanted = parser.add_mutually_exclusive_group(required=True)
    wanted.add_argument(
        "years", nargs="?", type=year_range, help="a year or range: 1957, 1950-1959"
    )
    wanted.add_argument("--all", action="store_true", help="every public year (about 11 GB)")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE_DIR, help="download folder")
    parser.add_argument("--force", action="store_true", help="download again files already cached")
    parser.add_argument("--dry-run", action="store_true", help="list what would be downloaded")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    counts: Counter[Action] = Counter()
    with make_client() as http:
        results = fetch_years(
            PoliteClient(http),
            args.cache,
            None if args.all else args.years,
            current_year=datetime.now(UTC).year,
            force=args.force,
            dry_run=args.dry_run,
        )
        try:
            for year, action in results:
                logger.info("%d: %s", year, action)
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


if __name__ == "__main__":
    main()
