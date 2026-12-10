"""Set up the archive with one command: start the services, fetch and extract a range of
years, index and graph them, choose a model, and print the MCP client config."""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from loon_graphrag import checklists, extract, fetch, graph, index
from loon_graphrag.embed import DEFAULT_MODEL, SentenceTransformerEmbedder
from loon_graphrag.issue import FIRST_VOLUME_YEAR, NEWSLETTER_SLUG, Publication
from loon_graphrag.model_settings import ENV_FILE, PROVIDER_VAR, read_env_file
from loon_graphrag.model_setup import SetupError as ModelSetupError
from loon_graphrag.model_setup import run_setup
from loon_graphrag.state_checklist import STATE_CHECKLIST

logger = logging.getLogger(__name__)

SETUP_COMMAND = "uv run --all-extras loon-setup"
REQUIRED_MODULES = ("docling", "sentence_transformers", "neo4j", "mcp")
COMPOSE_FILE = Path("docker-compose.yml")
SERVICE_WAIT_SECONDS = 300
INTERRUPTED_EXIT = 130
DEFAULT_YEARS = 10
FIRST_NEWSLETTER_YEAR = 2013
JOURNAL_PDFS = fetch.JOURNAL_ARCHIVE.default_cache
NEWSLETTER_PDFS = fetch.NEWSLETTER_ARCHIVE.default_cache
JOURNAL_CHUNKS = extract.DEFAULT_OUT_DIR
NEWSLETTER_CHUNKS = Path("data/newsletter/chunks")

# Rough costs for the plan printed up front: PDF sizes from downloaded years, extraction
# from the full-archive run, and the rest from 2013 and 2014 runs on a 12-core CPU with no
# GPU, which took 17 and 61 minutes to extract one year.
JOURNAL_MB_PER_YEAR = 12
NEWSLETTER_ISSUES_PER_YEAR = 6
NEWSLETTER_MB_PER_ISSUE = 3
JOURNAL_EXTRACT_MINUTES_PER_YEAR = 21
NEWSLETTER_EXTRACT_MINUTES_PER_ISSUE = 0.25
INDEX_MINUTES_PER_YEAR = 1
REFERENCE_PAGES = 880
ACCOUNTS_MINUTES = 25
FIXED_MINUTES = 5


class ArchiveSetupError(RuntimeError):
    """setup: a step the rest depends on cannot run; nothing after it ran."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"setup: {reason}")
        self.reason = reason


@dataclass(frozen=True)
class YearChoice:
    """
    @param years: the public years asked for, oldest first.
    @param is_all: every public year, so fetch asks the site for all it lists.
    """

    years: range
    is_all: bool

    def fetch_args(self) -> list[str]:
        return ["--all"] if self.is_all else [f"{self.years.start}-{self.years.stop - 1}"]

    @property
    def newsletter_years(self) -> range:
        return range(max(self.years.start, FIRST_NEWSLETTER_YEAR), self.years.stop)


def choose_years(years: range | None, is_all: bool, current_year: int) -> YearChoice:
    """
    The public years to set up: `years` cut to the public ones, every public year, or by
    default the last DEFAULT_YEARS of them.

    @raises ArchiveSetupError: no year asked for is public.
    """
    last = fetch.last_public_year(current_year)
    if is_all:
        return YearChoice(range(FIRST_VOLUME_YEAR, last + 1), is_all=True)
    if years is None:
        return YearChoice(range(last - DEFAULT_YEARS + 1, last + 1), is_all=False)
    public = range(max(years.start, FIRST_VOLUME_YEAR), min(years.stop, last + 1))
    if not public:
        raise ArchiveSetupError(
            f"no public year in {years.start}-{years.stop - 1}; "
            f"the public years run {FIRST_VOLUME_YEAR}-{last}"
        )
    return YearChoice(public, is_all=False)


@dataclass(frozen=True)
class Plan:
    """
    What a run still has to do, from the files already on disk.

    @param journal_extracts: journal PDFs, on disk or still to download, with no chunk file.
    @param newsletter_extracts: newsletter issues, on disk or still to download, with no
        chunk file.
    """

    reference_pages: int
    journal_downloads: int
    newsletter_downloads: int
    journal_extracts: int
    newsletter_extracts: int

    @property
    def megabytes(self) -> int:
        return (
            self.journal_downloads * JOURNAL_MB_PER_YEAR
            + self.newsletter_downloads * NEWSLETTER_ISSUES_PER_YEAR * NEWSLETTER_MB_PER_ISSUE
        )

    @property
    def minutes(self) -> int:
        requests = self.reference_pages + self.newsletter_downloads * NEWSLETTER_ISSUES_PER_YEAR
        pacing = requests * fetch.DELAY_SECONDS / 60
        extracting = (
            self.journal_extracts * JOURNAL_EXTRACT_MINUTES_PER_YEAR
            + self.newsletter_extracts * NEWSLETTER_EXTRACT_MINUTES_PER_ISSUE
        )
        indexing = self.journal_extracts * INDEX_MINUTES_PER_YEAR
        return round(pacing + extracting + indexing + ACCOUNTS_MINUTES + FIXED_MINUTES)


def plan(choice: YearChoice) -> Plan:
    """
    Counts the reference pages and the chosen years' PDFs not on disk yet, and every PDF
    on disk or still to download with no chunk file, since extraction reads whole folders.
    """
    journal = [year for year in choice.years if not (JOURNAL_PDFS / f"{year}.pdf").exists()]
    newsletter = [
        year
        for year in choice.newsletter_years
        if not any(NEWSLETTER_PDFS.glob(f"{NEWSLETTER_SLUG}-{year}-*.pdf"))
    ]
    return Plan(
        reference_pages=_reference_pages_left(),
        journal_downloads=len(journal),
        newsletter_downloads=len(newsletter),
        journal_extracts=len(journal) + _unextracted(JOURNAL_PDFS, JOURNAL_CHUNKS),
        newsletter_extracts=len(newsletter) * NEWSLETTER_ISSUES_PER_YEAR
        + _unextracted(NEWSLETTER_PDFS, NEWSLETTER_CHUNKS),
    )


def _reference_pages_left() -> int:
    """The state checklist is the last file the reference fetch writes."""
    if (fetch.REFERENCE_DIR / STATE_CHECKLIST).exists():
        return 0
    return max(0, REFERENCE_PAGES - sum(1 for _ in fetch.REFERENCE_CACHE.rglob("*.html")))


def _unextracted(pdf_dir: Path, chunk_dir: Path) -> int:
    return sum(not (chunk_dir / f"{pdf.stem}.jsonl").exists() for pdf in pdf_dir.glob("*.pdf"))


def describe_plan(choice: YearChoice, work: Plan) -> list[str]:
    first, last = choice.years.start, choice.years.stop - 1
    newsletter = choice.newsletter_years
    lines = [f"Setting up the journal for {first}-{last}."]
    if newsletter:
        lines.append(f"Setting up the newsletter for {newsletter.start}-{newsletter.stop - 1}.")
    lines += [
        f"Still to download: {_count(work.journal_downloads, 'journal year')}, "
        f"{_count(work.newsletter_downloads, 'newsletter year')}, and "
        f"{_count(work.reference_pages, 'reference page')}: about {_size(work.megabytes)}.",
        f"Still to extract: {_count(work.journal_extracts, 'journal PDF')} and "
        f"{_count(work.newsletter_extracts, 'newsletter issue')}.",
        f"This takes about {_duration(work.minutes)} on a CPU, most of it extracting text "
        "from the PDFs.",
        "You can stop it at any time with Ctrl-C: run the same command again and it picks "
        "up where it stopped. A later run with more years adds only the new ones.",
    ]
    return lines


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _size(megabytes: int) -> str:
    return f"{megabytes / 1000:.1f} GB" if megabytes >= 1000 else f"{megabytes} MB"


def _duration(minutes: int) -> str:
    if minutes < 90:
        return f"{minutes} minutes"
    return f"{minutes / 60:.0f} hours"


def missing_modules() -> list[str]:
    return [name for name in REQUIRED_MODULES if importlib.util.find_spec(name) is None]


def start_services(services: Sequence[str]) -> None:
    """
    @param services: the Compose services to start and wait for.
    @raises ArchiveSetupError: Docker is missing or not running, or a service did not
        become healthy.
    """
    try:
        subprocess.run(["docker", "info"], check=True, capture_output=True)
    except FileNotFoundError as err:
        raise ArchiveSetupError(
            "Docker is not installed; install Docker Desktop from "
            "https://www.docker.com/products/docker-desktop/ and run setup again"
        ) from err
    except subprocess.CalledProcessError as err:
        raise ArchiveSetupError(
            "Docker is not running; start Docker Desktop (or the Docker service) and run "
            "setup again"
        ) from err
    command = [
        "docker",
        "compose",
        "up",
        "--detach",
        "--wait",
        "--wait-timeout",
        str(SERVICE_WAIT_SECONDS),
        *services,
    ]
    try:
        subprocess.run(command, check=True)
    except subprocess.CalledProcessError as err:
        raise ArchiveSetupError(
            f"{' '.join(services)} did not start; see Docker's message above"
        ) from err


def choose_model(
    env_path: Path,
    is_interactive: bool,
    ask: Callable[[str], str] = input,
    say: Callable[[str], None] = print,
) -> None:
    """Runs model setup only when the user says yes, since it asks for an API key."""
    if read_env_file(env_path).get(PROVIDER_VAR):
        say(f"A model is already chosen in {env_path}; run `uv run loon-model-setup` to change it.")
        return
    say(
        "loon-ask and loon-subjects need a language model to write answers. MCP clients "
        "use their own model, so search and the MCP server work without one."
    )
    later = "Run `uv run loon-model-setup` to choose one later."
    if not is_interactive:
        say(f"No terminal to ask in, so no model was chosen. {later}")
        return
    try:
        if ask("Choose a model now? [y/N] ").strip().lower() not in ("y", "yes"):
            say(later)
            return
        run_setup(env_path, os.environ, ask=ask, say=say)
    except ModelSetupError as err:
        say(f"{err}. {later}")
    except EOFError:
        say(f"No answer, so no model was chosen. {later}")


def mcp_config(checkout: Path, server_args: Sequence[str]) -> str:
    """The config to paste into an MCP client, with this checkout's path filled in."""
    args = ["--directory", str(checkout), "run", "loon-mcp", *server_args]
    desktop = {"mcpServers": {"loon-graphrag": {"command": "uv", "args": args}}}
    return "\n".join(
        [
            "Claude Code: run",
            "",
            f"  claude mcp add loon-graphrag -- {shlex.join(['uv', *args])}",
            "",
            "Claude Desktop (claude_desktop_config.json) and Cursor (~/.cursor/mcp.json): add",
            "",
            json.dumps(desktop, indent=2),
            "",
            "Other clients: see Connect an MCP client in README.md.",
        ]
    )


def server_args(opensearch_url: str, neo4j_url: str) -> list[str]:
    """loon-mcp's options for services away from their default addresses."""
    args = [] if opensearch_url == index.DEFAULT_URL else ["--url", opensearch_url]
    return args + ([] if neo4j_url == graph.DEFAULT_URL else ["--neo4j-url", neo4j_url])


def index_archive(opensearch_url: str) -> None:
    """Embeds only the chunk files and accounts the index lacks."""
    from opensearchpy import OpenSearch

    embedder = SentenceTransformerEmbedder(DEFAULT_MODEL)
    client = OpenSearch(hosts=[opensearch_url], timeout=120)
    reference = index.DEFAULT_REFERENCE_DIR
    for chunk_dir in (JOURNAL_CHUNKS, NEWSLETTER_CHUNKS):
        if not any(chunk_dir.glob("*.jsonl")):
            continue
        for path, sections in index.index_folder(
            client, index.DEFAULT_ALIAS, chunk_dir, reference, embedder, skip_indexed=True
        ):
            logger.info("%s: %d documents", path.stem, sections.total())
    accounts = index.index_accounts(
        client, index.DEFAULT_ALIAS, reference, embedder, skip_indexed=True
    )
    logger.info("%s: %d accounts", index.DEFAULT_ALIAS, len(accounts.accounts))


def _extract(pdf_dir: Path, out_dir: Path) -> None:
    if any(pdf_dir.glob("*.pdf")):
        extract.main([str(pdf_dir), "--out", str(out_dir)])


def fetch_pdfs(choice: YearChoice, publication: Publication) -> None:
    """
    Each fetch command paces only its own requests, so a pause first keeps the site's
    gap between this command's first request and the last command's final one.
    """
    if publication is Publication.NEWSLETTER and not choice.newsletter_years:
        return
    time.sleep(fetch.DELAY_SECONDS)
    fetch.main(["--publication", publication.value, *choice.fetch_args()])


@dataclass(frozen=True)
class Step:
    """
    @param is_skippable: a failure leaves the later steps worth running, as when one PDF
        will not download or extract.
    """

    title: str
    run: Callable[[], None]
    is_skippable: bool = False


def steps(choice: YearChoice, opensearch_url: str, neo4j_url: str) -> list[Step]:
    """
    Docker starts this checkout's services only at their default addresses; a service at
    another address is the user's to start. The graph loads before the PDF downloads and
    extraction, so a wrong Neo4j password shows before the longest steps.
    """
    services = [
        name
        for name, url, default in (
            ("opensearch", opensearch_url, index.DEFAULT_URL),
            ("neo4j", neo4j_url, graph.DEFAULT_URL),
        )
        if url == default
    ]
    start = [Step("Start the services in Docker", lambda: start_services(services))]
    return [
        *(start if services else []),
        Step("Download the MOU reference data", lambda: fetch.main(["--reference", "mou"])),
        Step("Download the bird names", lambda: checklists.main([])),
        Step("Load the graph", lambda: graph.main(["--url", neo4j_url])),
        Step("Download journal PDFs", lambda: fetch_pdfs(choice, Publication.JOURNAL), True),
        Step("Download newsletter PDFs", lambda: fetch_pdfs(choice, Publication.NEWSLETTER), True),
        Step("Extract journal text", lambda: _extract(JOURNAL_PDFS, JOURNAL_CHUNKS), True),
        Step("Extract newsletter text", lambda: _extract(NEWSLETTER_PDFS, NEWSLETTER_CHUNKS), True),
        Step(
            "Index the text and the seasonal report accounts", lambda: index_archive(opensearch_url)
        ),
    ]


def run_steps(planned: Sequence[Step]) -> list[str]:
    """
    The commands report a failure by exiting, so a skippable step's exit is caught and
    recorded, and the next step runs.

    @returns each skippable step's failure, for a later run to retry.
    @raises ArchiveSetupError: Docker or a service is not available.
    @raises SystemExit: a step the rest depend on failed.
    """
    failures: list[str] = []
    for number, step in enumerate(planned, start=1):
        logger.info("\n== Step %d of %d: %s ==", number, len(planned), step.title)
        try:
            step.run()
        except SystemExit as err:
            if not step.is_skippable:
                raise
            if err.code not in (None, 0):
                failures.append(str(err.code))
    return failures


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="loon-setup",
        description="Set up the archive: start the services, download and extract a range "
        "of years, index and graph them, and print the MCP client config.",
    )
    wanted = parser.add_mutually_exclusive_group()
    wanted.add_argument(
        "--years",
        type=fetch.year_range,
        help=f"a year or range such as 1950-1959; the last {DEFAULT_YEARS} public years by default",
    )
    wanted.add_argument("--all", action="store_true", help="every public year")
    parser.add_argument("--url", default=index.DEFAULT_URL, help="OpenSearch URL")
    parser.add_argument("--neo4j-url", default=graph.DEFAULT_URL, help="Neo4j URL")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("opensearch").setLevel(logging.WARNING)
    if not COMPOSE_FILE.is_file():
        sys.exit(f"setup: no {COMPOSE_FILE} here; run setup from the loon-graphrag folder")
    if missing := missing_modules():
        sys.exit(f"setup: missing {', '.join(missing)}; run setup as `{SETUP_COMMAND}`")
    try:
        choice = choose_years(args.years, args.all, datetime.now(UTC).year)
    except ArchiveSetupError as err:
        sys.exit(str(err))
    for line in describe_plan(choice, plan(choice)):
        logger.info(line)
    try:
        failures = run_steps(steps(choice, args.url, args.neo4j_url))
        logger.info("\n== Choose a model ==")
        choose_model(ENV_FILE, sys.stdin.isatty())
    except ArchiveSetupError as err:
        sys.exit(str(err))
    except KeyboardInterrupt:
        logger.error("setup: stopped; run `%s` again to pick up where it stopped", SETUP_COMMAND)
        logging.shutdown()
        # Docling's worker threads are not daemon threads and keep extracting after Ctrl-C,
        # which would hold the process open. Every file is written whole or not at all, so
        # leaving at once loses nothing.
        os._exit(INTERRUPTED_EXIT)
    except SystemExit:
        logger.error("Setup stopped. Fix the error above, then run `%s` again.", SETUP_COMMAND)
        raise
    logger.info("\nSetup is done. To search the archive from an AI assistant:\n")
    logger.info(mcp_config(Path.cwd().resolve(), server_args(args.url, args.neo4j_url)))
    logger.info('\nOr search from here: uv run loon-search "Snowy Owl irruption"')
    if failures:
        logger.error("\nSome files failed:\n%s", "\n".join(failures))
        sys.exit(f"setup: run `{SETUP_COMMAND}` again to retry them")


if __name__ == "__main__":
    main()
