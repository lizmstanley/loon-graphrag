import pytest

from loon_graphrag.species_names import NameKind, banding_code, load_names, normalize


@pytest.mark.parametrize(
    ("name", "code"),
    [
        pytest.param("Sora", "SORA", id="one-word"),
        pytest.param("Common Loon", "COLO", id="two-words"),
        pytest.param("Black-capped Chickadee", "BCCH", id="hyphen-splits"),
        pytest.param("Black-and-white Warbler", "BAWW", id="four-words"),
        pytest.param("Wilson's Snipe", "WISN", id="apostrophe"),
        pytest.param("Ou", None, id="too-short"),
    ],
)
def test_banding_code(name, code):
    assert banding_code(name) == code


def test_normalize_ignores_case_spacing_hyphens_and_apostrophes():
    assert {normalize(n) for n in ["Wood-Pewee", "Wood Pewee", "WOODPEWEE", "Wood Pewee’"]} == {
        "woodpewee"
    }
    assert normalize("Ross's Goose") == normalize("Ross' Goose") == "rossgoose"


def species(dictionary, name):
    entry = dictionary.names.get(normalize(name))
    return entry and (entry.species, entry.kind)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("Common Loon", (("Common Loon",), NameKind.CURRENT), id="current"),
        pytest.param("Gray Jay", (("Canada Jay",), NameKind.RENAMED), id="curated-renamed"),
        pytest.param(
            "Common Moorhen",
            (("Common Gallinule",), NameKind.SPLIT),
            id="curated-beats-current-name-of-another-bird",
        ),
        pytest.param(
            "Traill's Flycatcher",
            (("Alder Flycatcher", "Willow Flycatcher"), NameKind.SPLIT),
            id="split",
        ),
        pytest.param("Redpoll (Hoary)", (("Redpoll",), NameKind.CURRENT), id="form-to-species"),
        pytest.param(
            "Herring Gull",
            (("American Herring Gull",), NameKind.SPLIT),
            id="curated-beats-clements-name",
        ),
        pytest.param(
            "Eurasian Moorhen", (("Common Moorhen",), NameKind.CLEMENTS), id="old-world-bird"
        ),
        pytest.param(
            "Common Barn Owl",
            (("American Barn Owl",), NameKind.HISTORICAL),
            id="clements-earlier",
        ),
        pytest.param("Ou", None, id="too-short"),
        pytest.param("Hoary Redpoll", (("Redpoll",), NameKind.LUMPED), id="curated-lumped"),
        pytest.param(
            "Eastern Wood Pewee",
            (("Eastern Wood-Pewee",), NameKind.CURRENT),
            id="respelling-stays-current",
        ),
    ],
)
def test_names_resolve_to_current_species(reference_dir, name, expected):
    assert species(load_names(reference_dir), name) == expected


def test_groups_come_from_the_index_heading_and_never_shadow_a_species(reference_dir):
    dictionary = load_names(reference_dir)
    assert dictionary.groups[normalize("Duck")] == "Duck"
    assert dictionary.groups[normalize("Gull")] == "Gull"
    assert normalize("Wood-Pewee") not in dictionary.groups
    assert normalize("Redpoll") not in dictionary.groups
    assert normalize("Redpoll") in dictionary.names
    assert dictionary.groups[normalize("grackle")] == "Grackle"


def test_banding_codes_two_species_share_are_left_out(reference_dir):
    banding = load_names(reference_dir).banding
    assert banding["COLO"] == "Common Loon"
    assert banding["BCCH"] == "Black-capped Chickadee"
    assert "BLWA" not in banding


def test_max_words_counts_hyphenated_parts(reference_dir):
    assert load_names(reference_dir).max_words >= 3


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        pytest.param("Chickadce", None, id="under-the-length-for-fuzzy"),
        pytest.param("Blackcapped Chickadce", ("Black-capped Chickadee",), id="substitution"),
        pytest.param("Blackcaped Chickadee", ("Black-capped Chickadee",), id="deletion"),
        pytest.param("Blackcappped Chickadee", ("Black-capped Chickadee",), id="insertion"),
        pytest.param("Blackburnan Warblers", None, id="two-edits"),
        pytest.param("Blackpoll Warbler", ("Blackpoll Warbler",), id="exact-key"),
    ],
)
def test_fuzzy_allows_one_edit(reference_dir, written, expected):
    entry = load_names(reference_dir).fuzzy(normalize(written))
    assert (entry.species if entry else None) == expected
