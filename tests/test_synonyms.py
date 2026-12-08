import pytest
from conftest import write_jsonl

from loon_graphrag.synonyms import (
    CLEMENTS,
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


def test_curated_rules_skip_comments_and_hold_two_names_each():
    rules = curated_rules()
    assert "Oldsquaw, Long-tailed Duck" in rules
    assert [rule for rule in rules if rule.startswith("#") or "," not in rule] == []


def test_curated_rules_leave_out_the_journal_name():
    names = {name.strip() for rule in curated_rules() for name in rule.split(",")}
    assert "Flicker" not in names


def test_synonym_rules_keep_the_first_of_rules_differing_in_case(tmp_path):
    write_jsonl(tmp_path / CLEMENTS, [clements_row("Long-tailed Duck", "OLDSQUAW")])
    rules = synonym_rules(tmp_path)
    assert [rule for rule in rules if rule.casefold() == "oldsquaw, long-tailed duck"] == [
        "Oldsquaw, Long-tailed Duck"
    ]
    assert len(rules) == len(curated_rules())
