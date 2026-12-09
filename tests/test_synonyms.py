import pytest
from conftest import write_jsonl

from loon_graphrag.synonyms import (
    CLEMENTS,
    ChangeKind,
    CuratedName,
    CuratedNameError,
    _curated_name,
    curated_names,
    curated_rules,
    display_name,
    reference_rules,
    synonym_rules,
)


def clements_row(bird_name: str, alpha: str) -> dict:
    return {"bird_name": bird_name, "alpha": alpha, "family": "Owls"}


@pytest.mark.parametrize(
    ("name", "display"),
    [
        pytest.param("Owl, Barn", "Barn Owl", id="family-first"),
        pytest.param("Redpoll (Common)", "Common Redpoll", id="qualified"),
        pytest.param("Long-tailed  Duck", "Long-tailed Duck", id="extra-space"),
        pytest.param("Merlin", "Merlin", id="one-word"),
    ],
)
def test_display_name(name, display):
    assert display_name(name) == display


def test_reference_rules_pair_a_renamed_bird_with_its_earlier_name(tmp_path):
    write_jsonl(
        tmp_path / CLEMENTS,
        [
            clements_row("American Barn Owl", "Owl, Barn"),
            clements_row("Snowy Owl", "Owl, Snowy"),
            clements_row("Redpoll (Common)", "Redpoll, Common"),
        ],
    )
    assert reference_rules(tmp_path) == ["Barn Owl, American Barn Owl"]


def test_curated_names_read_kind_current_and_minnesota_names():
    by_name = {row.name: row for row in curated_names()}
    assert by_name["Common Moorhen"] == CuratedName(
        "Common Moorhen",
        ChangeKind.SPLIT,
        ("Common Gallinule", "Eurasian Moorhen"),
        "Common Gallinule",
        by_name["Common Moorhen"].note,
    )
    assert by_name["Traill's Flycatcher"].targets == ("Alder Flycatcher", "Willow Flycatcher")
    assert by_name["Gray Jay"].targets == ("Canada Jay",)


@pytest.mark.parametrize(
    ("cells", "column"),
    [
        pytest.param(["Gray Jay", "renamed", "Canada Jay", ""], "columns", id="short-row"),
        pytest.param(["Gray Jay", "moved", "Canada Jay", "", ""], "kind", id="unknown-kind"),
        pytest.param(["Robin", "renamed", "A; B", "", ""], "current", id="renamed-to-two"),
        pytest.param(["Robin", "lumped", "A", "A", ""], "current", id="minnesota-not-split"),
        pytest.param(
            ["Goshawk", "split", "A; B", "C", ""], "minnesota", id="minnesota-not-current"
        ),
        pytest.param(["", "renamed", "Canada Jay", "", ""], "name", id="blank-name"),
    ],
)
def test_curated_name_rejects_malformed_rows(cells, column):
    with pytest.raises(CuratedNameError) as raised:
        _curated_name(7, cells)
    assert (raised.value.line, raised.value.column) == (7, column)


def test_curated_rules_group_names_of_one_bird():
    rules = curated_rules()
    assert "Gray Jay, Canada Jay" in rules
    assert "Florida Gallinule, Common Moorhen, Common Gallinule" in rules
    assert "Baldpate, American Widgeon, American Wigeon" in rules


def test_curated_rules_keep_lumped_forms_and_open_splits_apart():
    rules = curated_rules()
    assert "Myrtle Warbler, Yellow-rumped Warbler" in rules
    assert "Audubon's Warbler, Yellow-rumped Warbler" in rules
    assert "Traill's Flycatcher, Alder Flycatcher" in rules
    assert "Traill's Flycatcher, Willow Flycatcher" in rules


def test_curated_rules_escape_a_comma_in_a_name():
    assert r"Plegadis\, sp., Plegadis ibis" in curated_rules()


def test_curated_rules_leave_out_the_journal_name():
    names = {name.strip() for rule in curated_rules() for name in rule.split(",")}
    assert "Flicker" not in names


def test_synonym_rules_keep_the_first_of_rules_differing_in_case(tmp_path):
    write_jsonl(tmp_path / CLEMENTS, [clements_row("Canada Jay", "JAY, GRAY")])
    rules = synonym_rules(tmp_path)
    assert [rule for rule in rules if rule.casefold() == "gray jay, canada jay"] == [
        "Gray Jay, Canada Jay"
    ]
    assert len(rules) == len(curated_rules())
