import dataclasses
import json
from collections import Counter

import pytest
from conftest import chunk_row, write_jsonl

from loon_graphrag.issue import Issue
from loon_graphrag.species_names import load_names
from loon_graphrag.state_checklist import StateList, load_state_list
from loon_graphrag.tag_scores import (
    SPECIES_PAGES,
    Predictions,
    Score,
    Truth,
    TuningStartError,
    aligned,
    load_truth,
    off_state_list,
    page_offsets,
    predict,
    read_tags,
    report,
    score,
    tags_every_name_kind,
    tune,
)
from loon_graphrag.tagging import (
    ChunkMentions,
    MatchKind,
    Mention,
    Position,
    TagSettings,
    tag_folder,
)


def index_row(species, year, first, last=None):
    return {"species": species, "year": year, "first": first, "last": last or first}


def test_load_truth_resolves_names_and_counts_what_it_leaves_out(reference_dir):
    write_jsonl(
        reference_dir / SPECIES_PAGES,
        [
            index_row("Merlin", 1984, 280, 281),
            index_row("Herring Gull", 1984, 282),
            index_row("Duck", 1984, 283),
            index_row("Merlin", 0, 5),
            index_row(" ", 1984, 5),
            index_row("Traill's Flycatcher", 1984, 6),
            index_row("Mystery Bird", 1984, 7),
        ],
    )
    truth = load_truth(reference_dir, load_names(reference_dir))
    assert truth.species == {
        (56, 280, "Merlin"),
        (56, 281, "Merlin"),
        (56, 282, "American Herring Gull"),
    }
    assert truth.groups == {(56, 283, "Duck")}
    assert (truth.year_zero_rows, truth.blank_rows) == (1, 1)
    assert truth.unresolved == Counter({"Traill's Flycatcher": 1, "Mystery Bird": 1})


def test_score_compares_only_the_given_pages():
    truth = {(56, 1, "Merlin"), (56, 1, "Mallard"), (56, 2, "Merlin"), (56, 9, "Merlin")}
    predicted = {(56, 1, "Merlin"), (56, 2, "Mallard"), (56, 2, "Merlin")}
    result = score(truth, predicted, {(56, 1), (56, 2)})
    assert result == Score(true_positives=2, false_positives=1, false_negatives=1)
    assert (result.precision, result.recall) == (pytest.approx(2 / 3), pytest.approx(2 / 3))
    assert result.f1 == pytest.approx(2 / 3)


def test_score_with_nothing_to_compare_is_zero():
    assert score(set(), set(), set()).f1 == 0.0


ISSUE = Issue(1964, 1)


def predictions(pairs, pages):
    return Predictions(
        pages={page: ISSUE for page in pages},
        species=frozenset(pairs),
        groups=frozenset(),
        unpaged_chunks=0,
        index_pages=0,
    )


def truth_of(pairs):
    return Truth(frozenset(pairs), frozenset(), 0, 0, Counter())


def test_page_offsets_find_an_issue_printed_two_pages_before_its_index():
    tagged = predictions(
        {(36, 10, "Merlin"), (36, 11, "Mallard"), (36, 12, "Wood Duck")},
        {(36, 10), (36, 11), (36, 12)},
    )
    truth = truth_of({(36, 12, "Merlin"), (36, 13, "Mallard"), (36, 14, "Wood Duck")})
    offsets = page_offsets(truth, tagged)
    assert offsets == {ISSUE: 2}
    moved = aligned(tagged, offsets)
    assert moved.species == truth.species
    assert set(moved.pages) == {(36, 12), (36, 13), (36, 14)}


def test_page_offsets_keep_zero_when_a_shift_gains_little():
    every_page = {(36, page, "Snow Goose") for page in (10, 11, 12)}
    tagged = predictions(
        {(36, 10, "Merlin"), (36, 11, "Mallard"), (36, 12, "Wood Duck"), *every_page},
        {(36, 10), (36, 11), (36, 12)},
    )
    truth = truth_of(
        {(36, 11, "Merlin"), (36, 12, "Mallard"), (36, 12, "Wood Duck"), *every_page}
        | {(36, 13, "Snow Goose")}
    )
    assert page_offsets(truth, tagged) == {ISSUE: 0}


def test_page_offsets_keep_zero_on_a_tie():
    tagged = predictions({(36, 10, "Merlin")}, {(36, 10)})
    assert page_offsets(truth_of(set()), tagged) == {ISSUE: 0}


def mention(position):
    return Mention("Merlin", ("Merlin",), None, MatchKind.CURRENT, position, False)


def chunk(year, page, position):
    return ChunkMentions(
        chunk_id=f"{year}-1-p{page}-0",
        year=year,
        volume=year - 1928,
        issue=1,
        printed_page=page,
        page_source="header",
        heading=None,
        mentions=(mention(position),),
    )


STATE = StateList(listed={}, removed={}, unresolved=(), aou_species=frozenset())
START = TagSettings(
    threshold=0.5,
    positions={position: 1.0 for position in Position},
    matches={kind: 1.0 for kind in MatchKind},
    lowercase=1.0,
    ambiguous=1.0,
    tune_years=frozenset({1984}),
)


def test_tune_reads_only_the_tuning_years():
    chunks = [
        chunk(1984, 10, Position.BODY),
        chunk(1984, 11, Position.RUNNING_HEADING),
        chunk(1985, 20, Position.RUNNING_HEADING),
    ]
    truth = truth_of({(56, 10, "Merlin"), (57, 20, "Merlin")})
    tuned = tune(chunks, truth, START)
    assert tuned.positions[Position.RUNNING_HEADING] * tuned.matches[MatchKind.CURRENT] < (
        tuned.threshold
    )
    assert tuned.positions[Position.BODY] >= tuned.threshold
    assert predict(chunks[:2], tuned).species == {(56, 10, "Merlin")}


def historical_chunk(year, page):
    old_name = Mention(
        "Gray Jay", ("Canada Jay",), None, MatchKind.HISTORICAL, Position.BODY, False
    )
    return dataclasses.replace(chunk(year, page, Position.BODY), mentions=(old_name,))


def test_tune_keeps_historical_names_tagging_when_the_index_skips_them():
    chunks = [chunk(1984, 10, Position.BODY), historical_chunk(1984, 11)]
    truth = truth_of({(56, 10, "Merlin")})
    tuned = tune(chunks, truth, START)
    assert tags_every_name_kind(tuned)
    assert (56, 11, "Canada Jay") in predict(chunks, tuned).species


def test_tune_rejects_starting_settings_that_drop_a_name_kind():
    start = dataclasses.replace(START, matches={**START.matches, MatchKind.FUZZY: 0.1})
    with pytest.raises(TuningStartError):
        tune([chunk(1984, 10, Position.BODY)], truth_of(set()), start)


def test_off_state_list_counts_tags_for_species_the_state_list_lacks(reference_dir):
    state = load_state_list(reference_dir, load_names(reference_dir))
    tagged = {
        (36, 10, "Merlin"),
        (36, 10, "Wood Duck"),
        (36, 11, "Wood Duck"),
        (36, 11, "Long-tailed Duck"),
        (36, 12, "Redpoll (Hoary)"),
        (36, 12, "Quiscalus grackle"),
    }
    assert off_state_list(tagged, state, top=5)[1:] == [
        "Tagged species not on the state list: 1 species, 2 page tags; most tagged: Wood Duck (2)",
        "Tagged species removed from the state list: Long-tailed Duck (1)",
        "State checklist names that resolve to no single species: Carbonated Warbler.",
    ]


def test_report_scores_each_split_and_names_the_offsets():
    tagged = predictions({(36, 10, "Merlin"), (36, 11, "Mallard")}, {(36, 10), (36, 11)})
    truth = truth_of({(36, 10, "Merlin"), (36, 11, "Wood Duck")})
    lines = report(truth, tagged, START, STATE, top=5)
    rows = {line.split()[0]: line.split() for line in lines[1:] if line and line[0] != " "}
    assert rows["held-out"][3:6] == ["0.500", "0.500", "0.500"]
    assert "1964-1" in rows
    assert "Index page minus printed page, per issue: 1964-1 +0." in lines
    assert "Most missed species (in the index, not tagged): Wood Duck (1)" in lines


def test_report_splits_held_out_years_by_journal_and_decade():
    # 1984 is the tuning year in START; the other three are held out.
    issues = {(8, 10): Issue(1936, 2), (29, 10): Issue(1957, 3), (36, 10): Issue(1964, 1)}
    issues[(56, 10)] = Issue(1984, 4)
    tagged = Predictions(
        pages=issues,
        species=frozenset({(8, 10, "Merlin"), (29, 10, "Mallard"), (56, 10, "Merlin")}),
        groups=frozenset(),
        unpaged_chunks=0,
        index_pages=0,
    )
    truth = truth_of({(8, 10, "Merlin"), (29, 10, "Merlin"), (36, 10, "Merlin")})
    lines = report(truth, tagged, START, STATE, top=5)
    rows = {line[:16].strip(): line[16:].split() for line in lines[1 : lines.index("")]}
    # pages, species P, R, F1, tp, fp, fn
    assert rows["held-out Flicker"][:7] == ["2", "0.500", "0.500", "0.500", "1", "1", "1"]
    assert rows["held-out Loon"][:7] == ["1", "0.000", "0.000", "0.000", "0", "0", "1"]
    assert rows["held-out 1930s"][4:7] == ["1", "0", "0"]
    assert rows["held-out 1950s"][4:7] == ["0", "1", "1"]
    assert rows["held-out 1960s"][4:7] == ["0", "0", "1"]
    assert "held-out 1980s" not in rows


def test_read_tags_reads_what_tag_folder_writes(tmp_path, reference_dir):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(
        chunk_dir / "1964-1.jsonl",
        [
            chunk_row("1964-1-p3-0", "A Merlin and Ducks.", year=1964, issue=1, printed_page=7),
            chunk_row("1964-1-p1-0", "A Mallard.", year=1964, issue=1, printed_page=None),
        ],
    )
    out = tmp_path / "tags"
    list(tag_folder(chunk_dir, out, load_names(reference_dir), START))
    read = read_tags(out)
    assert read.pages == {(36, 7): ISSUE}
    assert read.species == {(36, 7, "Merlin")}
    assert read.groups == {(36, 7, "Duck")}
    assert read.unpaged_chunks == 1
    assert json.loads((out / "1964-1.jsonl").read_text().splitlines()[1])["species"][0][
        "species"
    ] == ("Mallard")


def test_printed_volume_index_pages_are_not_scored(tmp_path, reference_dir):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    index_page = {
        **chunk_row(
            "1964-1-p9-0", "Grackle, 110 Common, 15 Merlin, 15", year=1964, issue=1, printed_page=9
        ),
        "heading": "Index to Volume 36",
    }
    write_jsonl(
        chunk_dir / "1964-1.jsonl",
        [chunk_row("1964-1-p3-0", "A Merlin.", year=1964, issue=1, printed_page=7), index_page],
    )
    out = tmp_path / "tags"
    list(tag_folder(chunk_dir, out, load_names(reference_dir), START))
    read = read_tags(out)
    assert read.pages == {(36, 7): ISSUE}
    assert read.index_pages == 1
    assert read.species == {(36, 7, "Merlin")}
    assert read.groups == frozenset()


def test_year_chunks_score_by_issue_with_unknown_issues_grouped_per_year(tmp_path, reference_dir):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(
        chunk_dir / "1964.jsonl",
        [
            chunk_row("1964-p3-0", "A Merlin.", year=1964, issue=1, printed_page=7),
            chunk_row("1964-p1-0", "A Mallard.", year=1964, issue=None, printed_page=1),
        ],
    )
    out = tmp_path / "tags"
    list(tag_folder(chunk_dir, out, load_names(reference_dir), START))
    read = read_tags(out)
    lines = report(truth_of({(36, 7, "Merlin"), (36, 1, "Mallard")}), read, START, STATE, top=5)
    labels = [line[:16].strip() for line in lines[1:]]
    assert read.pages == {(36, 7): ISSUE, (36, 1): Issue(1964)}
    assert {"1964 no issue", "1964-1"} <= set(labels)
    assert "Index page minus printed page, per issue: 1964 no issue +0, 1964-1 +0." in lines


def test_a_page_keeps_its_issue_when_a_year_file_lacks_it(tmp_path, reference_dir):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(
        chunk_dir / "1964-1.jsonl",
        [chunk_row("1964-1-p3-0", "A Merlin.", year=1964, issue=1, printed_page=7)],
    )
    write_jsonl(
        chunk_dir / "1964.jsonl",
        [chunk_row("1964-p3-0", "A Merlin.", year=1964, issue=None, printed_page=7)],
    )
    out = tmp_path / "tags"
    list(tag_folder(chunk_dir, out, load_names(reference_dir), START))
    assert read_tags(out).pages == {(36, 7): ISSUE}


def test_read_tags_without_tag_files_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        read_tags(tmp_path)
