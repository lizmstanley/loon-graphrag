import json

import pytest
from conftest import chunk_row, write_jsonl

from loon_graphrag.species_names import load_names
from loon_graphrag.tagging import (
    DEFAULT_SETTINGS,
    MatchKind,
    Mention,
    Position,
    SameFolderError,
    TagSettings,
    TagSettingsError,
    body_position,
    chunk_mentions,
    find_names,
    load_settings,
    settings_json,
    tag_folder,
    tags,
)


@pytest.fixture
def dictionary(reference_dir):
    return load_names(reference_dir)


def found(text, dictionary):
    return [(m.written, m.species, m.group, m.match) for m in find_names(text, dictionary)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "Two Gray Jays at a feeder",
            [("Gray Jays", ("Canada Jay",), None, MatchKind.HISTORICAL)],
            id="historical-plural",
        ),
        pytest.param(
            "a Florida Gallinule nest",
            [("Florida Gallinule", ("Common Gallinule",), None, MatchKind.HISTORICAL)],
            id="historical-multi-word",
        ),
        pytest.param(
            "Eastern Wood Pewee and EASTERN WOOD-PEWEE",
            [
                ("Eastern Wood Pewee", ("Eastern Wood-Pewee",), None, MatchKind.CURRENT),
                ("EASTERN WOOD-PEWEE", ("Eastern Wood-Pewee",), None, MatchKind.CURRENT),
            ],
            id="hyphen-and-case",
        ),
        pytest.param(
            "the Black-cap- ped Chickadee",
            [("Black-cap- ped Chickadee", ("Black-capped Chickadee",), None, MatchKind.CURRENT)],
            id="line-break-hyphen",
        ),
        pytest.param(
            "flocks of Snow Geese",
            [("Snow Geese", ("Snow Goose",), None, MatchKind.CURRENT)],
            id="irregular-plural",
        ),
        pytest.param(
            "Wood Ducks and other ducks",
            [
                ("Wood Ducks", ("Wood Duck",), None, MatchKind.CURRENT),
                ("ducks", (), "Duck", MatchKind.CURRENT),
            ],
            id="species-before-group",
        ),
        pytest.param(
            "A Black-capped Chickadce at the feeder",
            [("Black-capped Chickadce", ("Black-capped Chickadee",), None, MatchKind.FUZZY)],
            id="ocr-misspelling",
        ),
        pytest.param(
            "one COLO, two BCCH",
            [
                ("COLO", ("Common Loon",), None, MatchKind.BANDING),
                ("BCCH", ("Black-capped Chickadee",), None, MatchKind.BANDING),
            ],
            id="banding-codes",
        ),
        pytest.param("COLO LAKE NOTES", [], id="banding-code-in-caps-heading"),
        pytest.param("Colo and colo", [], id="banding-code-needs-capitals"),
        pytest.param(
            "Traill's Flycatcher",
            [
                (
                    "Traill's Flycatcher",
                    ("Alder Flycatcher", "Willow Flycatcher"),
                    None,
                    MatchKind.HISTORICAL,
                )
            ],
            id="split-name",
        ),
        pytest.param("reported in The Loon 40:12", [], id="journal-title"),
        pytest.param("THE FLICKER and The LOON (Flicker, Vol. 25)", [], id="journal-title-forms"),
        pytest.param(
            "the loon dove",
            [("loon", (), "Loon", MatchKind.CURRENT)],
            id="lowercase-loon-is-a-bird",
        ),
        pytest.param(
            "a Blackburnan Warbler and a Rcd-tailed Hawk",
            [
                ("Blackburnan Warbler", ("Blackburnian Warbler",), None, MatchKind.FUZZY),
                ("Rcd-tailed Hawk", ("Red-tailed Hawk",), None, MatchKind.FUZZY),
            ],
            id="ocr-slip-before-a-group-word",
        ),
        pytest.param("seen by Jane Mallerd at dawn", [], id="surname-in-capitalized-run"),
        pytest.param("Mallerd, Jane", [], id="surname-given-name"),
        pytest.param(
            "a Mallerd on the pond",
            [("Mallerd", ("Mallard",), None, MatchKind.FUZZY)],
            id="one-word-slip",
        ),
        pytest.param(
            "a Loon and a Herring. Gull",
            [("Loon", (), "Loon", MatchKind.CURRENT), ("Gull", (), "Gull", MatchKind.CURRENT)],
            id="no-join-across-punctuation",
        ),
        pytest.param("famous", [], id="short-name-is-not-a-plural"),
        pytest.param(
            "Chickadee, Black-capped, 16, 31 Gull, Herring, 52",
            [
                ("Chickadee, Black-capped", ("Black-capped Chickadee",), None, MatchKind.CURRENT),
                ("Gull, Herring", ("American Herring Gull",), None, MatchKind.HISTORICAL),
            ],
            id="printed-index-group-first",
        ),
        pytest.param(
            "Gull, Duck, Loon",
            [
                ("Gull", (), "Gull", MatchKind.CURRENT),
                ("Duck", (), "Duck", MatchKind.CURRENT),
                ("Loon", (), "Loon", MatchKind.CURRENT),
            ],
            id="comma-list-of-groups",
        ),
    ],
)
def test_find_names(dictionary, text, expected):
    assert found(text, dictionary) == expected


@pytest.mark.parametrize(
    ("text", "is_table", "position"),
    [
        pytest.param("Saw a Merlin today.", False, Position.BODY, id="body"),
        pytest.param("Intro.\n\nMerlin — one at Duluth.", False, Position.LIST, id="line-start"),
        pytest.param("Intro.\n\n* Merlin — one", False, Position.LIST, id="bullet"),
        pytest.param("Figure 2. A Merlin on a post.", False, Position.CAPTION, id="caption"),
        pytest.param("| species |\n|---|\n| a Merlin |", True, Position.LIST, id="table"),
    ],
)
def test_body_position(text, is_table, position):
    assert body_position(text, text.index("Merlin"), is_table) is position


def test_a_heading_is_a_title_where_it_starts_and_running_after(tmp_path, dictionary):
    rows = [
        {**chunk_row("2018-4-p1-0", "Text."), "heading": "Merlin Nesting"},
        {**chunk_row("2018-4-p2-0", "More."), "heading": "Merlin Nesting"},
        {**chunk_row("2018-4-p2-1", "Other."), "heading": "Notes"},
    ]
    path = write_jsonl(tmp_path / "2018-4.jsonl", rows)
    positions = [[m.position for m in chunk.mentions] for chunk in chunk_mentions(path, dictionary)]
    assert positions == [[Position.TITLE], [Position.RUNNING_HEADING], []]


def settings(**changes) -> TagSettings:
    base = TagSettings(
        threshold=0.5,
        positions={position: 1.0 for position in Position} | {Position.RUNNING_HEADING: 0.3},
        matches={kind: 1.0 for kind in MatchKind} | {MatchKind.FUZZY: 0.4},
        lowercase=0.5,
        ambiguous=0.5,
        tune_years=frozenset({1984}),
    )
    return TagSettings(**{**base.__dict__, **changes})


def mention(position=Position.BODY, match=MatchKind.CURRENT, species=("Merlin",), written="Merlin"):
    return Mention(written, species, None, match, position, written[:1].islower())


@pytest.mark.parametrize(
    ("mentions", "confidence"),
    [
        pytest.param([mention()], 1.0, id="current-body"),
        pytest.param([mention(match=MatchKind.FUZZY)], None, id="fuzzy-under-threshold"),
        pytest.param(
            [mention(match=MatchKind.FUZZY), mention(match=MatchKind.FUZZY)],
            pytest.approx(0.64),
            id="two-mentions-combine",
        ),
        pytest.param([mention(written="merlin")], 0.5, id="lowercase"),
        pytest.param(
            [Mention("ducks", (), "Duck", MatchKind.CURRENT, Position.BODY, True)],
            None,
            id="group-has-no-species-tag",
        ),
        pytest.param(
            [mention(position=Position.RUNNING_HEADING)], None, id="running-heading-weighs-less"
        ),
    ],
)
def test_tag_confidence_weights_position_and_match(mentions, confidence):
    species_tags, _ = tags(mentions, settings())
    assert (species_tags[0].confidence if species_tags else None) == confidence


def test_a_lowercase_group_word_keeps_full_weight():
    ducks = Mention("ducks", (), "Duck", MatchKind.CURRENT, Position.BODY, True)
    _, group_tags = tags([ducks], settings(lowercase=0.0))
    assert [(t.name, t.confidence) for t in group_tags] == [("Duck", 1.0)]


def test_an_ambiguous_name_tags_each_species_at_lower_confidence():
    split = mention(species=("Alder Flycatcher", "Willow Flycatcher"), written="Traill's")
    species_tags, _ = tags([split], settings())
    assert [(t.name, t.confidence) for t in species_tags] == [
        ("Alder Flycatcher", 0.5),
        ("Willow Flycatcher", 0.5),
    ]


def test_committed_settings_load_and_round_trip(tmp_path):
    committed = load_settings(DEFAULT_SETTINGS)
    path = tmp_path / "settings.json"
    path.write_text(settings_json(committed))
    assert load_settings(path) == committed


@pytest.mark.parametrize(
    ("change", "key"),
    [
        pytest.param({"threshold": 1.5}, "threshold", id="out-of-range"),
        pytest.param({"lowercase": True}, "lowercase", id="bool"),
        pytest.param({"positions": {"title": 1.0}}, "positions.running_heading", id="missing"),
        pytest.param({"tune_years": "1984"}, "tune_years", id="years-not-a-list"),
    ],
)
def test_load_settings_rejects_bad_values(tmp_path, change, key):
    raw = json.loads(settings_json(settings())) | change
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(raw))
    with pytest.raises(TagSettingsError) as error:
        load_settings(path)
    assert error.value.key == key


def test_tag_folder_writes_every_chunk_with_its_tags(tmp_path, dictionary):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(
        chunk_dir / "1984-4.jsonl",
        [
            chunk_row("1984-4-p1-0", "A Merlin and two Gray Jays.", year=1984, printed_page=280),
            chunk_row("1984-4-p1-1", "No birds here.", year=1984, printed_page=280),
        ],
    )
    out = tmp_path / "tags"
    results = list(tag_folder(chunk_dir, out, dictionary, settings()))
    rows = [json.loads(line) for line in (out / "1984-4.jsonl").read_text().splitlines()]
    assert results == [(out / "1984-4.jsonl", 2, 2)]
    assert [[t["species"] for t in row["species"]] for row in rows] == [
        ["Canada Jay", "Merlin"],
        [],
    ]
    assert rows[0]["species"][0]["mentions"] == [
        {"name": "Gray Jays", "position": "body", "match": "historical"}
    ]
    assert rows[0]["volume"] == 56
    assert rows[0]["printed_page"] == 280


def test_tag_folder_tags_a_year_file_and_keeps_a_missing_issue(tmp_path, dictionary):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(
        chunk_dir / "1984.jsonl",
        [
            chunk_row("1984-p1-0", "A Merlin.", year=1984, issue=None, printed_page=None),
            chunk_row("1984-p5-0", "A Merlin.", year=1984, issue=2, printed_page=60),
        ],
    )
    out = tmp_path / "tags"
    results = list(tag_folder(chunk_dir, out, dictionary, settings()))
    rows = [json.loads(line) for line in (out / "1984.jsonl").read_text().splitlines()]
    assert results == [(out / "1984.jsonl", 2, 2)]
    assert [(row["chunk_id"], row["issue"]) for row in rows] == [
        ("1984-p1-0", None),
        ("1984-p5-0", 2),
    ]


def test_tag_folder_tags_a_newsletter_file_with_no_volume(tmp_path, dictionary):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    row = {
        **chunk_row("minnesota-birding-2022-11-p4-0", "A Merlin.", year=2022, issue=11),
        "publication": "newsletter",
        "journal": "Minnesota Birding",
        "volume": None,
    }
    write_jsonl(chunk_dir / "minnesota-birding-2022-11.jsonl", [row])
    out = tmp_path / "tags"
    results = list(tag_folder(chunk_dir, out, dictionary, settings()))
    [tagged] = [json.loads(line) for line in results[0][0].read_text().splitlines()]
    assert results == [(out / "minnesota-birding-2022-11.jsonl", 1, 1)]
    assert (tagged["volume"], tagged["issue"], tagged["species"][0]["species"]) == (
        None,
        11,
        "Merlin",
    )


def test_tag_folder_refuses_to_write_over_the_chunk_files(tmp_path, dictionary):
    write_jsonl(tmp_path / "1984-4.jsonl", [chunk_row("1984-4-p1-0", "A Merlin.", year=1984)])
    with pytest.raises(SameFolderError):
        list(tag_folder(tmp_path, tmp_path, dictionary, settings()))
    assert "Merlin" in (tmp_path / "1984-4.jsonl").read_text()


def test_tag_folder_without_chunk_files_raises(tmp_path, dictionary):
    with pytest.raises(FileNotFoundError):
        list(tag_folder(tmp_path, tmp_path / "tags", dictionary, settings()))
