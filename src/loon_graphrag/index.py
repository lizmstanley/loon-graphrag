"""Load chunk files, and the seasonal report species accounts, into an OpenSearch index
with section labels, bird name synonyms, and embeddings."""

from __future__ import annotations

import argparse
import logging
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from itertools import batched
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loon_graphrag.embed import DEFAULT_MODEL, Embedder, SentenceTransformerEmbedder
from loon_graphrag.issue import Issue, Publication, issue_from_path, journal_name, volume_number
from loon_graphrag.jsonl import JsonlFieldError, Row, field, optional_field, read_rows
from loon_graphrag.pages import PageSource
from loon_graphrag.seasonal_accounts import Account, Accounts, initials_left, read_accounts
from loon_graphrag.sections import SeasonalPages, Section, load_seasonal_pages, section_of
from loon_graphrag.synonyms import synonym_rules

if TYPE_CHECKING:
    from opensearchpy import OpenSearch

logger = logging.getLogger(__name__)

DEFAULT_ALIAS = "loon-chunks"
DEFAULT_URL = "http://localhost:9200"
DEFAULT_CHUNK_DIR = Path("data/chunks")
DEFAULT_REFERENCE_DIR = Path("data/reference")
EMBED_BATCH = 64
SYNONYM_FILTER = "bird_names"
INDEX_ANALYZER = "journal_text"
SEARCH_ANALYZER = "journal_search"
PUBLICATION_FIELD = "publication"
ACCOUNT_KIND = "account"
ACCOUNT_ID_PREFIX = "account-"
INITIALS_SHOWN = 40
CHUNK_FIELDS = (
    "id",
    "journal",
    "year",
    "volume",
    "issue",
    "pdf_page",
    "printed_page",
    "page_source",
    "heading",
    "kind",
    "text",
)

type Action = dict[str, Any]

ACCOUNT_PROPERTIES: dict[str, Any] = {
    "report": {"type": "keyword"},
    "last_page": {"type": "integer"},
}
"""Fields only an account has: its report, such as `Fall 1984`, and the report's last page."""


class IndexModelError(RuntimeError):
    """index: the index holds vectors from another embedding model."""

    def __init__(self, index: str, indexed: str, embedded: str) -> None:
        super().__init__(
            f"index: {index} holds vectors from {indexed} but this run uses {embedded}; "
            "delete the index to rebuild it"
        )
        self.index = index
        self.indexed = indexed
        self.embedded = embedded


def index_body(embedder: Embedder, synonyms: Sequence[str]) -> dict[str, Any]:
    """Settings and mappings for a new chunk index."""
    return {
        "settings": {
            "index": {"number_of_shards": 1, "number_of_replicas": 0, "knn": True},
            "analysis": _analysis(synonyms),
        },
        "mappings": _mappings(embedder),
    }


def _analysis(synonyms: Sequence[str]) -> dict[str, Any]:
    """
    Synonyms apply at search time only, so a new list needs no reindex. There is no stop
    filter: before the synonym filter it breaks rules that hold a stop word, and after
    it it shifts the positions phrase queries match on.
    """
    before_synonyms = ["english_possessive_stemmer", "lowercase"]
    after_synonyms = ["english_stemmer"]
    return {
        "filter": {
            "english_possessive_stemmer": {"type": "stemmer", "language": "possessive_english"},
            "english_stemmer": {"type": "stemmer", "language": "english"},
            SYNONYM_FILTER: _synonym_filter(synonyms),
        },
        "analyzer": {
            INDEX_ANALYZER: {
                "tokenizer": "standard",
                "filter": [*before_synonyms, *after_synonyms],
            },
            SEARCH_ANALYZER: {
                "tokenizer": "standard",
                "filter": [*before_synonyms, SYNONYM_FILTER, *after_synonyms],
            },
        },
    }


def _synonym_filter(synonyms: Sequence[str]) -> dict[str, Any]:
    return {"type": "synonym_graph", "synonyms": list(synonyms)}


def _mappings(embedder: Embedder) -> dict[str, Any]:
    analyzed = {"type": "text", "analyzer": INDEX_ANALYZER, "search_analyzer": SEARCH_ANALYZER}
    keyword = {"type": "keyword"}
    integer = {"type": "integer"}
    return {
        "dynamic": "strict",
        "_meta": {"embedding_model": embedder.model_name},
        "properties": {
            "id": keyword,
            PUBLICATION_FIELD: keyword,
            "journal": keyword,
            "year": integer,
            "volume": integer,
            "issue": integer,
            "pdf_page": integer,
            "printed_page": integer,
            "page_source": keyword,
            "heading": {**analyzed, "fields": {"keyword": {**keyword, "ignore_above": 512}}},
            "kind": keyword,
            "text": analyzed,
            "section": keyword,
            **ACCOUNT_PROPERTIES,
            "embedding": {
                "type": "knn_vector",
                "dimension": embedder.dimension,
                "space_type": "cosinesimil",
                "method": {"name": "hnsw", "engine": "faiss"},
            },
        },
    }


def ensure_index(
    client: OpenSearch, alias: str, embedder: Embedder, synonyms: Sequence[str]
) -> None:
    """
    Create the index behind the alias when it is missing. When it exists, bring its
    synonym list and any missing fields up to date.

    @raises IndexModelError: the index holds vectors from another model or of another size.
    """
    if not client.indices.exists_alias(name=alias):
        body = {**index_body(embedder, synonyms), "aliases": {alias: {}}}
        client.indices.create(index=f"{alias}-v1", body=body)
        logger.info("%s: created index %s-v1", alias, alias)
        return
    [(index, mapping)] = client.indices.get_mapping(index=alias).items()
    indexed = _model_label(
        mapping["mappings"].get("_meta", {}).get("embedding_model"),
        mapping["mappings"]["properties"]["embedding"]["dimension"],
    )
    embedded = _model_label(embedder.model_name, embedder.dimension)
    if indexed != embedded:
        raise IndexModelError(index, indexed, embedded)
    settings = client.indices.get_settings(index=index)[index]["settings"]["index"]
    if settings["analysis"]["filter"][SYNONYM_FILTER]["synonyms"] != list(synonyms):
        _replace_synonyms(client, index, synonyms)
        logger.info("%s: updated %d synonym rules", index, len(synonyms))
    properties = mapping["mappings"]["properties"]
    if PUBLICATION_FIELD not in properties:
        _add_publication(client, index)
    if missing := {
        name: kind for name, kind in ACCOUNT_PROPERTIES.items() if name not in properties
    }:
        client.indices.put_mapping(index=index, body={"properties": missing})
        logger.info("%s: added fields %s", index, ", ".join(missing))


def _add_publication(client: OpenSearch, index: str) -> None:
    """
    An index built before the newsletter holds only journal documents. Adding a field
    needs no reindex, and the update keeps each document's vector, so nothing is
    embedded again. A document the update misses, as after an interruption, still reads
    as the journal: search's journal filter excludes the newsletter instead of matching
    the journal.
    """
    client.indices.put_mapping(
        index=index, body={"properties": {PUBLICATION_FIELD: {"type": "keyword"}}}
    )
    unset = {"bool": {"must_not": {"exists": {"field": PUBLICATION_FIELD}}}}
    script = {
        "source": f"ctx._source.{PUBLICATION_FIELD} = params.publication",
        "params": {"publication": Publication.JOURNAL.value},
    }
    updated = client.update_by_query(
        index=index,
        body={"query": unset, "script": script},
        conflicts="proceed",
        refresh=True,
        request_timeout=3600,
    )["updated"]
    logger.info("%s: set publication on %d journal documents", index, updated)


def indexed_model(client: OpenSearch, alias: str) -> str:
    """The embedding model the index behind the alias was built with."""
    [mapping] = client.indices.get_mapping(index=alias).values()
    return mapping["mappings"]["_meta"]["embedding_model"]


def _model_label(model_name: str | None, dimension: int) -> str:
    return f"{model_name} ({dimension} dimensions)"


def _replace_synonyms(client: OpenSearch, index: str, synonyms: Sequence[str]) -> None:
    """Analysis settings change only on a closed index."""
    analysis = {"analysis": {"filter": {SYNONYM_FILTER: _synonym_filter(synonyms)}}}
    client.indices.close(index=index)
    try:
        client.indices.put_settings(index=index, body=analysis)
    finally:
        client.indices.open(index=index, wait_for_active_shards="all")


def search_pipeline_name(alias: str) -> str:
    return f"{alias}-hybrid"


def ensure_search_pipeline(client: OpenSearch, alias: str) -> None:
    """
    Write the search pipeline that fuses a hybrid query's keyword and vector results by
    reciprocal rank fusion. A put replaces the pipeline, so a rerun keeps it current.
    """
    rrf = {"score-ranker-processor": {"combination": {"technique": "rrf"}}}
    body = {
        "description": f"Reciprocal rank fusion of keyword and vector results on {alias}",
        "phase_results_processors": [rrf],
    }
    client.search_pipeline.put(id=search_pipeline_name(alias), body=body)


def chunk_documents(path: Path, seasonal: SeasonalPages) -> Iterator[Row]:
    """
    A chunk file extracted before the newsletter has no publication field; its chunks
    are the journal's. The newsletter has no seasonal reports, so its pages are never
    labeled as one.

    @param path: a chunk file written by `loon-extract`.
    @returns each chunk's fields plus its publication and section label.
    @raises JsonlFieldError: a chunk lacks a field, its text is blank, its year or
        printed page is not an integer, or its publication is not one this tool knows.
    """
    for line, row in read_rows(path):
        missing = [name for name in CHUNK_FIELDS if name not in row]
        if missing:
            raise JsonlFieldError(path, line, missing[0])
        if not field(path, line, row, "text", str).strip():
            raise JsonlFieldError(path, line, "text")
        publication = _publication(path, line, row)
        year = field(path, line, row, "year", int)
        printed_page = optional_field(path, line, row, "printed_page", int)
        reports = seasonal if publication is Publication.JOURNAL else {}
        yield {
            **{name: row[name] for name in CHUNK_FIELDS},
            PUBLICATION_FIELD: publication.value,
            "section": section_of(year, printed_page, reports).value,
        }


def _publication(path: Path, line: int, row: Row) -> Publication:
    value = optional_field(path, line, row, PUBLICATION_FIELD, str) or Publication.JOURNAL
    try:
        return Publication(value)
    except ValueError as err:
        raise JsonlFieldError(path, line, PUBLICATION_FIELD) from err


def bulk_actions(
    alias: str, documents: Iterable[Row], embedder: Embedder, batch_size: int = EMBED_BATCH
) -> Iterator[Action]:
    """Index actions keyed by chunk id, so a rerun replaces each document in place."""
    for batch in batched(documents, batch_size, strict=False):
        vectors = embedder.embed([document["text"] for document in batch])
        for document, vector in zip(batch, vectors, strict=True):
            source = {**document, "embedding": vector}
            yield {"_op_type": "index", "_index": alias, "_id": document["id"], "_source": source}


def index_chunk_file(
    client: OpenSearch,
    alias: str,
    issue: Issue,
    path: Path,
    seasonal: SeasonalPages,
    embedder: Embedder,
) -> Counter[Section]:
    """
    Index one chunk file, then delete the documents from that file whose chunk ids it no
    longer holds, as after a re-extraction that split pages differently.

    @param issue: what the file holds, from its name.
    @returns the number of documents per section.
    @raises BulkIndexError: OpenSearch rejected a document.
    """
    from opensearchpy.helpers import bulk

    documents = list(chunk_documents(path, seasonal))
    bulk(client, bulk_actions(alias, documents, embedder), max_retries=3)
    _delete_stale(client, alias, issue, [document["id"] for document in documents])
    return Counter(Section(document["section"]) for document in documents)


def _delete_stale(client: OpenSearch, alias: str, issue: Issue, ids: Sequence[str]) -> None:
    """
    A chunk id starts with its file's name, `1957-p91-0`, `1957-3-p5-0`, or
    `minnesota-birding-2022-11-p4-0`, so the prefix keeps a year file's deletes off the
    issue files of that year and the reverse. The issue field cannot: a year file's
    chunks carry several issues or none.
    """
    stale = {
        "bool": {
            "filter": {"prefix": {"id": f"{issue.slug}-p"}},
            "must_not": {"ids": {"values": list(ids)}},
        }
    }
    deleted = client.delete_by_query(index=alias, body={"query": stale}, refresh=True)["deleted"]
    if deleted:
        logger.info("%s: deleted %d stale documents", issue.slug, deleted)


def account_document(account: Account) -> Row:
    """
    An account is cited by its report's pages, so its printed page is the report's
    first and its page source is the reference file. It has no PDF page.
    """
    report = account.report
    return {
        "id": account.account_id,
        PUBLICATION_FIELD: Publication.JOURNAL.value,
        "journal": journal_name(report.volume_year),
        "year": report.volume_year,
        "volume": volume_number(report.volume_year),
        "issue": report.issue,
        "pdf_page": None,
        "printed_page": report.first_page,
        "page_source": PageSource.REPORT.value,
        "heading": account.species,
        "kind": ACCOUNT_KIND,
        "text": f"{account.species}, {report.season} {report.year}: {account.text}",
        "section": Section.SEASONAL_REPORT.value,
        "report": f"{report.season} {report.year}",
        "last_page": report.last_page,
    }


def index_accounts(
    client: OpenSearch,
    alias: str,
    reference_dir: Path,
    embedder: Embedder,
    *,
    skip_indexed: bool = False,
) -> Accounts:
    """
    Create or update the index and its search pipeline, index every account, then
    delete the accounts the reference file no longer holds.

    @param skip_indexed: index nothing when the index already holds exactly these
        accounts' ids.
    @returns the accounts read, with what was left out and removed.
    @raises BulkIndexError: OpenSearch rejected a document.
    """
    from opensearchpy.helpers import bulk

    accounts = read_accounts(reference_dir)
    ensure_index(client, alias, embedder, synonym_rules(reference_dir))
    ensure_search_pipeline(client, alias)
    documents = [account_document(account) for account in accounts.accounts]
    ids = [document["id"] for document in documents]
    if skip_indexed and holds_exactly(client, alias, ACCOUNT_ID_PREFIX, ids):
        logger.info("%s: every account is already indexed", alias)
        return accounts
    bulk(client, bulk_actions(alias, documents, embedder), max_retries=3)
    stale = {
        "bool": {
            "filter": {"prefix": {"id": ACCOUNT_ID_PREFIX}},
            "must_not": {"ids": {"values": ids}},
        }
    }
    deleted = client.delete_by_query(index=alias, body={"query": stale}, refresh=True)["deleted"]
    if deleted:
        logger.info("%s: deleted %d stale accounts", alias, deleted)
    client.indices.refresh(index=alias)
    return accounts


def log_accounts(accounts: Accounts) -> None:
    """What was left out, and the observer names and initials removed and left."""
    for reason, rows in sorted(accounts.skipped.items()):
        logger.info("skipped %s: %d rows", reason, rows)
    for rule, count in sorted(accounts.stripped.items()):
        logger.info("removed %s: %d", rule, count)
    left = Counter[str]()
    for account in accounts.accounts:
        left.update(initials_left(account.text))
    shown = ", ".join(f"{token} {n}" for token, n in left.most_common(INITIALS_SHOWN))
    logger.info("left that look like initials: %d (%s)", left.total(), shown)
    unmatched = accounts.unmatched_counties
    shown = ", ".join(f"{name} {n}" for name, n in unmatched.most_common(INITIALS_SHOWN))
    logger.info("county names not in the county list: %d (%s)", unmatched.total(), shown)


def index_folder(
    client: OpenSearch,
    alias: str,
    chunk_dir: Path,
    reference_dir: Path,
    embedder: Embedder,
    *,
    skip_indexed: bool = False,
) -> Iterator[tuple[Path, Counter[Section]]]:
    """
    Create or update the index and its search pipeline, then index every chunk file in
    the folder.

    @param skip_indexed: leave out each file whose chunk ids are exactly the ids the index
        holds for it, so a run after an interruption or with new files embeds only the
        rest. A file extracted again with the same ids is not indexed again.
    @returns per chunk file indexed, as each one finishes: its path and documents per
        section.
    @raises FileNotFoundError: the folder holds no chunk files.
    @raises IssueFileNameError: a chunk file is not named `<year>.jsonl`,
        `<year>-<issue>.jsonl`, or `minnesota-birding-<year>-<month>.jsonl`.
    """
    paths = sorted(chunk_dir.glob("*.jsonl"))
    if not paths:
        raise FileNotFoundError(f"index: no chunk files in {chunk_dir}")
    issues = [issue_from_path(path, ".jsonl") for path in paths]
    seasonal = load_seasonal_pages(reference_dir)
    ensure_index(client, alias, embedder, synonym_rules(reference_dir))
    ensure_search_pipeline(client, alias)
    for path, issue in zip(paths, issues, strict=True):
        if skip_indexed and _is_file_indexed(client, alias, issue, path, seasonal):
            logger.info("%s: already indexed", path.stem)
            continue
        yield path, index_chunk_file(client, alias, issue, path, seasonal, embedder)
    client.indices.refresh(index=alias)


def _is_file_indexed(
    client: OpenSearch, alias: str, issue: Issue, path: Path, seasonal: SeasonalPages
) -> bool:
    ids = [document["id"] for document in chunk_documents(path, seasonal)]
    return holds_exactly(client, alias, f"{issue.slug}-p", ids)


def holds_exactly(client: OpenSearch, alias: str, prefix: str, ids: Sequence[str]) -> bool:
    """Whether the documents whose id starts with `prefix` are exactly `ids`."""
    under_prefix = {"prefix": {"id": prefix}}
    held = client.count(index=alias, body={"query": under_prefix})["count"]
    if held != len(ids):
        return False
    listed = {"bool": {"filter": [under_prefix, {"ids": {"values": list(ids)}}]}}
    return client.count(index=alias, body={"query": listed})["count"] == len(ids)


def main(argv: Sequence[str] | None = None) -> None:
    from opensearchpy import OpenSearch

    parser = argparse.ArgumentParser(
        prog="loon-index",
        description="Load journal or newsletter chunk files, or the seasonal report "
        "species accounts, into OpenSearch.",
    )
    parser.add_argument(
        "chunk_dir", type=Path, nargs="?", default=DEFAULT_CHUNK_DIR, help="folder of chunk files"
    )
    parser.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE_DIR)
    parser.add_argument("--url", default=DEFAULT_URL, help="OpenSearch URL")
    parser.add_argument("--index", default=DEFAULT_ALIAS, help="index alias")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="sentence-transformers model")
    parser.add_argument(
        "--accounts",
        action="store_true",
        help="index the seasonal report species accounts instead of chunk files",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("opensearch").setLevel(logging.WARNING)
    embedder = SentenceTransformerEmbedder(args.model)
    client = OpenSearch(hosts=[args.url], timeout=120)
    if args.accounts:
        accounts = index_accounts(client, args.index, args.reference, embedder)
        log_accounts(accounts)
        logger.info("%s: %d accounts indexed", args.index, len(accounts.accounts))
        return
    total = 0
    for path, sections in index_folder(
        client, args.index, args.chunk_dir, args.reference, embedder
    ):
        counts = ", ".join(f"{section} {sections[section]}" for section in Section)
        logger.info("%s: %d documents (%s)", path.stem, sections.total(), counts)
        total += sections.total()
    logger.info("%s: %d documents indexed with %s", args.index, total, args.model)


if __name__ == "__main__":
    main()
