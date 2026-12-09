from collections import Counter

from conftest import write_jsonl

from loon_graphrag.issue import FIRST_VOLUME_YEAR
from loon_graphrag.species_names import load_names
from loon_graphrag.state_checklist import load_state_list
from loon_graphrag.subject_scores import (
    ARTICLE_INDEX,
    IndexEntry,
    SubjectRecord,
    align,
    load_index,
    read_records,
    report,
    state_checks,
)
from loon_graphrag.subjects import RecordKind

FIRST = RecordKind.FIRST_STATE_RECORD
RARE = RecordKind.RARE_RECORD


def index_row(species, vol, page1, headline="A Note", page2=""):
    return {
        "species": species,
        "type": "N",
        "headline": headline,
        "vol": vol,
        "issue": "",
        "page1": page1,
        "page2": page2,
    }


def test_load_index_resolves_names_and_counts_the_rest(reference_dir):
    write_jsonl(
        reference_dir / ARTICLE_INDEX,
        [
            index_row("Merlin", 90, 141),
            index_row("Herring Gull", 90, 150, page2="152"),
            index_row("Traill's Flycatcher", 90, 160),
            index_row("Carbonated Warbler", 90, 170),
        ],
    )
    truth = load_index(reference_dir, load_names(reference_dir))
    assert truth.entries == (
        IndexEntry(90, 141, "A Note", "Merlin"),
        IndexEntry(90, 150, "A Note", "American Herring Gull"),
    )
    assert truth.unresolved == Counter({"Traill's Flycatcher": 1, "Carbonated Warbler": 1})


def record(first, last, *subjects, volume=90, heading="Note", is_failed=False, claims=()):
    year = volume + FIRST_VOLUME_YEAR - 1
    subjects = frozenset(subjects)
    return SubjectRecord(year, volume, first, last, heading, subjects, is_failed, frozenset(claims))


def test_an_index_entry_scores_on_the_latest_record_that_holds_its_page():
    records = [record(141, 144, "Merlin"), record(144, 145, "Mallard"), record(150, 150)]
    index = [
        IndexEntry(90, 141, "Merlins", "Merlin"),
        IndexEntry(90, 143, "Merlins again", "Merlin"),
        IndexEntry(90, 144, "Mallards", "Mallard"),
        IndexEntry(90, 146, "Lost", "Blue Jay"),
        IndexEntry(90, 151, "Another issue", "Blue Jay"),
        IndexEntry(91, 141, "Other volume", "Merlin"),
    ]
    alignment = align(index, records)
    assert alignment.truth == {(90, 141, "Merlin"), (90, 144, "Mallard")}
    assert alignment.predicted == {(90, 141, "Merlin"), (90, 144, "Mallard")}
    assert alignment.headlines[(90, 141)] == ("Merlins", "Merlins again")
    assert (alignment.uncovered, alignment.unindexed) == (1, 1)


def test_records_that_start_on_one_page_score_as_one():
    records = [record(30, 30, "Merlin", heading="A"), record(30, 31, "Mallard", heading="B")]
    index = [IndexEntry(90, 30, "A", "Merlin"), IndexEntry(90, 30, "B", "Blue Jay")]
    alignment = align(index, records)
    assert alignment.keys == {(90, 30)}
    assert alignment.predicted == {(90, 30, "Merlin"), (90, 30, "Mallard")}
    assert alignment.headings[(90, 30)] == ("A", "B")


def test_report_scores_held_out_years_apart_from_tuning_years():
    # Volume 29 is 1957, a tuning year; 30 and 41 are 1958 and 1969, held out.
    records = [
        record(10, 10, "Merlin", volume=29),
        record(10, 10, "Merlin", "Mallard", volume=30),
        record(10, 10, volume=41),
    ]
    index = [
        IndexEntry(29, 10, "N", "Merlin"),
        IndexEntry(30, 10, "N", "Merlin"),
        IndexEntry(41, 10, "Proceedings of the Records Committee", "Merlin"),
    ]
    lines = report(align(index, records), {1957}, top=5)
    rows = {line[:16].strip(): line[16:].split() for line in lines[1 : lines.index("")]}
    # articles, P, R, F1, tp, fp, fn
    assert rows["held-out years"] == ["2", "0.500", "0.500", "0.500", "1", "1", "1"]
    assert rows["tuning years"] == ["1", "1.000", "1.000", "1.000", "1", "0", "0"]
    assert rows["held-out, no RC"] == ["1", "0.500", "1.000", "0.667", "1", "1", "0"]
    assert rows["held-out Flicker"] == rows["held-out 1950s"]
    assert rows["held-out Flicker"][4:] == ["1", "1", "0"]
    assert rows["held-out Loon"][4:] == ["0", "0", "1"]
    assert rows["held-out 1950s"][0] == "1"
    assert rows["held-out 1960s"][4:] == ["0", "0", "1"]
    assert "Most missed species (in the index, not a subject): Merlin (1)" in lines
    assert "    missed: none; extra: Mallard" in lines


def test_read_records_marks_failed_articles(tmp_path):
    base = {"year": 2018, "volume": 90, "first_page": 141, "last_page": 141, "heading": "A"}
    kinds = ["first_state_record", "nesting", "rare_record"]
    write_jsonl(
        tmp_path / "2018-4.jsonl",
        [
            {
                **base,
                "status": "answered",
                "subjects": [
                    {"species": "Merlin", "record_kinds": kinds},
                    {"species": "Mallard", "record_kinds": ["nesting"]},
                ],
            },
            {**base, "status": "no_candidates", "subjects": []},
            {**base, "status": "failed", "subjects": []},
        ],
    )
    records = read_records(tmp_path)
    assert [(r.subjects, r.is_failed) for r in records] == [
        (frozenset({"Merlin", "Mallard"}), False),
        (frozenset(), False),
        (frozenset(), True),
    ]
    assert records[0].rarity_claims == {("Merlin", FIRST), ("Merlin", RARE)}
    assert records[0].year == 2018


def test_state_checks_list_claims_off_the_rare_statuses_by_period(reference_dir):
    # Volume 86 is 2014, the first base period year; 85 is 2013 and 96 is 2024.
    records = [
        record(1, 1, volume=86, claims=[("Merlin", FIRST), ("Snow Goose", FIRST)]),
        record(2, 2, volume=86, claims=[("American Herring Gull", RARE), ("Wood Duck", RARE)]),
        record(3, 3, volume=86, claims=[("Long-tailed Duck", RARE), ("Quiscalus grackle", RARE)]),
        record(4, 4, volume=85, claims=[("Merlin", RARE), ("Snow Goose", RARE)]),
        record(5, 5, volume=96, claims=[("Snow Goose", FIRST)]),
    ]
    state = load_state_list(reference_dir, load_names(reference_dir))
    assert state_checks(records, state, top=5)[1:] == [
        "Rare and first state record subjects whose species is not Casual or Accidental:",
        "  base period, 2014 to 2023: 3 of 5 claims",
        "    first_state_record: Merlin (R) 1",
        "    rare_record: Long-tailed Duck (removed) 1, Wood Duck (not listed) 1",
        "  before the base period, to 2013: 1 of 2 claims",
        "    first_state_record: none",
        "    rare_record: Merlin (R) 1",
        "  after the base period, from 2024: 0 of 1 claims",
        "    first_state_record: none",
        "    rare_record: none",
    ]


def test_a_failed_record_keeps_its_index_entries_out_of_the_article_before_it():
    records = [record(10, 11, "Merlin"), record(11, 11, is_failed=True), record(12, 12)]
    index = [IndexEntry(90, 10, "A", "Merlin"), IndexEntry(90, 11, "B", "Mallard")]
    alignment = align(index, records)
    assert alignment.keys == {(90, 10)}
    assert alignment.truth == {(90, 10, "Merlin")}
    assert (alignment.failed_species, alignment.unindexed) == (1, 1)
