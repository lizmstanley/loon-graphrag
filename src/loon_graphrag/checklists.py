"""Download the AOS and Clements checklists and write the bird name reference files:
`aou.jsonl`, `clements.jsonl`, and `families.jsonl`."""

from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

import httpx

from loon_graphrag.fetch import PoliteClient, RetriesExhaustedError, make_client
from loon_graphrag.graph import FAMILIES
from loon_graphrag.jsonl import Row
from loon_graphrag.species_names import AOU
from loon_graphrag.synonyms import CLEMENTS, CuratedName, curated_names

logger = logging.getLogger(__name__)

AOS_URL = (
    "https://checklist.americanornithology.org/taxa.csv?type=charset%3D-8%3B%3Bsubspecies%3Dno%3B"
)
# Cornell's Clements download page refuses scripted requests; its eBird API serves the
# same eBird/Clements checklist as CSV, with no key. The 2025 edition is the last whose
# families hold every AOS family: the 2026 edition folds Icteriidae into Icteridae.
CLEMENTS_URL = "https://api.ebird.org/v2/ref/taxonomy/ebird?fmt=csv&version=2025"
AOS_CACHE = "aos.csv"
CLEMENTS_CACHE = "clements.csv"
EXTRA_TAXA = "extra_taxa.tsv"
DEFAULT_REFERENCE_DIR = Path("data/reference")
DEFAULT_CACHE = Path("data/checklists")
SORT_STEP = 10_000
"""The gap between two AOS species' `rec_id`s, which their forms and hybrids fill."""

_AOS_COLUMNS = ("common_name", "order", "family", "species")
_CLEMENTS_COLUMNS = (
    "SCIENTIFIC_NAME",
    "COMMON_NAME",
    "CATEGORY",
    "TAXON_ORDER",
    "FAMILY_COM_NAME",
    "FAMILY_SCI_NAME",
)
_CLEMENTS_SPECIES = "species"


class ChecklistError(ValueError):
    """checklists: a downloaded checklist does not fit the reference files."""


class ChecklistColumnError(ChecklistError):
    """checklists: a downloaded CSV lacks a column, so it is not the checklist."""

    def __init__(self, source: str, column: str) -> None:
        super().__init__(f"checklists: {source} has no {column!r} column")
        self.source = source
        self.column = column


class UnknownFamilyError(ChecklistError):
    """checklists: an AOS family has no Clements species, so it has no English name."""

    def __init__(self, scifamily: str) -> None:
        super().__init__(f"checklists: no Clements species in the AOS family {scifamily!r}")
        self.scifamily = scifamily


class UnknownAnchorError(ChecklistError):
    """checklists: an extra taxon follows a species the AOS checklist lacks."""

    def __init__(self, name: str, after: str) -> None:
        super().__init__(f"checklists: {EXTRA_TAXA}: {name!r} follows {after!r}, no AOS species")
        self.name = name
        self.after = after


@dataclass(frozen=True)
class ExtraTaxon:
    """One row of `extra_taxa.tsv`: a form, hybrid, spuh, or slash."""

    name: str
    after: str
    scispecies: str


def extra_taxa() -> list[ExtraTaxon]:
    """The forms, hybrids, spuhs, and slashes `aou.jsonl` holds beside the AOS species."""
    text = files("loon_graphrag").joinpath(EXTRA_TAXA).read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
    reader = csv.DictReader(lines, delimiter="\t", quoting=csv.QUOTE_NONE)
    return [ExtraTaxon(row["name"], row["after"], row["scispecies"]) for row in reader]


def alpha(name: str) -> str:
    """
    The name with its last word first, as a checklist index sorts it: "Tinamou,
    Highland", "Teal, Green-winged (Eurasian)", "swan, Cygnus". A one-word name stays.
    """
    base, paren, qualifier = name.partition(" (")
    rest, space, group = base.rpartition(" ")
    inverted = f"{group}, {rest}" if space else base
    return f"{inverted}{paren}{qualifier}"


def clements_rows(clements_csv: str) -> list[Row]:
    """
    The checklist gives current names only, so `alpha` repeats `bird_name`: no row
    records an earlier name. The curated names hold those.

    @param clements_csv: the eBird/Clements checklist as the eBird API serves it.
    @returns one `clements.jsonl` row per species, in taxonomic order.
    @raises ChecklistColumnError: the CSV lacks a column the rows need.
    """
    return [
        {
            "rec_id": int(float(row["TAXON_ORDER"])),
            "bird_name": row["COMMON_NAME"],
            "family": row["FAMILY_COM_NAME"],
            "scifamily": row["FAMILY_SCI_NAME"],
            **_genus_species(row["SCIENTIFIC_NAME"]),
            "alpha": row["COMMON_NAME"],
        }
        for row in _csv_rows(clements_csv, CLEMENTS_URL, _CLEMENTS_COLUMNS)
        if row["CATEGORY"] == _CLEMENTS_SPECIES
    ]


def aou_rows(aos_csv: str, clements: Sequence[Row], extras: Sequence[ExtraTaxon]) -> list[Row]:
    """
    One row per AOS species, in checklist order, each followed by its extra taxa. A
    species' `rec_id` steps by SORT_STEP, and its extras count up from it. Its
    `clements_name` is the Clements species with the same scientific name, else its own
    name, and its English `family` is the Clements name for its scientific family.

    @param clements: rows from `clements_rows`.
    @raises ChecklistColumnError: the AOS CSV lacks a column the rows need.
    @raises UnknownFamilyError: an AOS family has no Clements species.
    @raises UnknownAnchorError: an extra taxon follows a name the AOS list lacks.
    """
    clements_name = {f"{row['genus']} {row['scispecies']}": row["bird_name"] for row in clements}
    family_name = {row["scifamily"]: row["family"] for row in clements}
    rows = _csv_rows(aos_csv, AOS_URL, _AOS_COLUMNS)
    species = [
        _aos_species(row, position * SORT_STEP, clements_name, family_name)
        for position, row in enumerate(rows, start=1)
    ]
    following = _by_anchor(extras, {row["bird_name"] for row in species})
    return [
        taxon
        for row in species
        for taxon in (
            row,
            *(
                _extra_row(extra, row, offset)
                for offset, extra in enumerate(following.get(row["bird_name"], ()), start=1)
            ),
        )
    ]


def _csv_rows(text: str, source: str, columns: Iterable[str]) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(text))
    _require_columns(reader.fieldnames, source, columns)
    return list(reader)


def _require_columns(header: Sequence[str] | None, source: str, columns: Iterable[str]) -> None:
    if missing := next((c for c in columns if c not in (header or ())), None):
        raise ChecklistColumnError(source, missing)


def _genus_species(sci_name: str) -> dict[str, str]:
    genus, _, scispecies = sci_name.partition(" ")
    return {"genus": genus, "scispecies": scispecies}


def _aos_species(
    row: Mapping[str, str],
    rec_id: int,
    clements_name: Mapping[str, str],
    family_name: Mapping[str, str],
) -> Row:
    # The AOS writes some apostrophes curly; the journal's names and the curated
    # names write them straight.
    name = row["common_name"].replace("’", "'")
    scifamily = row["family"]
    if scifamily not in family_name:
        raise UnknownFamilyError(scifamily)
    return {
        "rec_id": rec_id,
        "bird_name": name,
        "family": family_name[scifamily],
        "scifamily": scifamily,
        **_genus_species(row["species"]),
        "alpha": alpha(name),
        "clements_name": clements_name.get(row["species"], name),
        "order": row["order"],
    }


def _by_anchor(extras: Sequence[ExtraTaxon], species: set[str]) -> dict[str, list[ExtraTaxon]]:
    following: dict[str, list[ExtraTaxon]] = {}
    for extra in extras:
        if extra.after not in species:
            raise UnknownAnchorError(extra.name, extra.after)
        following.setdefault(extra.after, []).append(extra)
    return following


def _extra_row(extra: ExtraTaxon, anchor: Row, offset: int) -> Row:
    return {
        **anchor,
        "rec_id": anchor["rec_id"] + offset,
        "bird_name": extra.name,
        "scispecies": extra.scispecies,
        "alpha": alpha(extra.name),
        "clements_name": extra.name,
    }


def cached_csv(
    client: PoliteClient, url: str, path: Path, columns: Iterable[str], *, force: bool
) -> str:
    """
    The CSV at `url`, from `path` when it is there and `force` is off, else downloaded
    and saved to `path`. A download that lacks one of `columns` is not saved, so a
    sign-in or error page never replaces a good copy.

    @raises RetriesExhaustedError: every attempt hit a server or network error.
    @raises httpx.HTTPStatusError: the URL answered with a client error.
    @raises ChecklistColumnError: the download lacks one of `columns`.
    """
    if force or not path.exists():
        text = client.get_text(url)
        _require_columns(next(csv.reader(io.StringIO(text)), None), url, columns)
        _replace_text(path, text)
    return path.read_text(encoding="utf-8")


def unmatched_curated_names(curated: Iterable[CuratedName], aou: Sequence[Row]) -> list[str]:
    """
    @returns each curated name with a target that is no `aou` bird_name or
        clements_name, which tagging then leaves out.
    """
    names = {row["bird_name"] for row in aou} | {row["clements_name"] for row in aou}
    return [row.name for row in curated if any(t not in names for t in row.targets)]


def unmatched_families(families: Iterable[Row], aou: Sequence[Row]) -> list[str]:
    """@returns each `families.jsonl` family that no `aou` row has, so the graph drops it."""
    names = {row["family"] for row in aou}
    return sorted({row["family"] for row in families} - names)


def _write_jsonl(path: Path, rows: Iterable[Row]) -> None:
    _replace_text(path, "".join(json.dumps(row) + "\n" for row in rows))


def _replace_text(path: Path, text: str) -> None:
    """Writes a `.part` file and renames it, so a reader never sees half a file."""
    part = path.with_name(path.name + ".part")
    part.write_text(text, encoding="utf-8")
    part.replace(path)


def _families() -> list[Row]:
    text = files("loon_graphrag").joinpath(FAMILIES).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="loon-fetch-names",
        description="Download the AOS and Clements checklists and write the bird name files.",
    )
    parser.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE_DIR)
    parser.add_argument(
        "--cache", type=Path, default=DEFAULT_CACHE, help="download folder for the checklists"
    )
    parser.add_argument("--force", action="store_true", help="download again checklists cached")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args.cache.mkdir(parents=True, exist_ok=True)
    try:
        with make_client() as http:
            client = PoliteClient(http)
            aos_csv = cached_csv(
                client, AOS_URL, args.cache / AOS_CACHE, _AOS_COLUMNS, force=args.force
            )
            clements_csv = cached_csv(
                client,
                CLEMENTS_URL,
                args.cache / CLEMENTS_CACHE,
                _CLEMENTS_COLUMNS,
                force=args.force,
            )
        clements = clements_rows(clements_csv)
        aou = aou_rows(aos_csv, clements, extra_taxa())
    except (RetriesExhaustedError, httpx.HTTPStatusError, ChecklistError) as err:
        sys.exit(str(err))
    families = _families()
    args.reference.mkdir(parents=True, exist_ok=True)
    _write_jsonl(args.reference / AOU, aou)
    _write_jsonl(args.reference / CLEMENTS, clements)
    _write_jsonl(args.reference / FAMILIES, families)
    logger.info(
        "Wrote %d AOS taxa, %d Clements species, and %d families to %s",
        len(aou),
        len(clements),
        len(families),
        args.reference,
    )
    for name in unmatched_curated_names(curated_names(), aou):
        logger.warning("historical_names.tsv: %r names a bird the checklists lack", name)
    for family in unmatched_families(families, aou):
        logger.warning("%s: %r is no AOS family", FAMILIES, family)


if __name__ == "__main__":
    main()
