import pytest

from loon_graphrag.extract import extract_folder, text_by_page


def test_text_by_page_splits_a_paragraph_that_runs_onto_the_next_page():
    text = "Larks sing at dawn. They rise from the stubble at noon."
    spans = [(6, 0, 19), (7, 20, len(text))]
    assert text_by_page(text, spans) == [
        (6, "Larks sing at dawn."),
        (7, "They rise from the stubble at noon."),
    ]


@pytest.mark.parametrize(
    ("before", "after", "joined", "on_first_page"),
    [
        pytest.param(
            "Larks near Wino-",
            "na sing.",
            "Larks near Winona sing.",
            "Larks near Winona",
            id="hyphen-removed",
        ),
        pytest.param(
            "Fed fresh-", "ly cut corn.", "Fed fresh-ly cut corn.", "Fed fresh-ly", id="hyphen-kept"
        ),
    ],
)
def test_text_by_page_keeps_a_word_joined_across_pages_whole(before, after, joined, on_first_page):
    start = len(before) + 1
    spans = [(6, 0, len(before)), (7, start, start + len(after))]
    assert text_by_page(joined, spans) == [
        (6, on_first_page),
        (7, joined.removeprefix(on_first_page).strip()),
    ]


def test_text_by_page_joins_regions_on_the_same_page():
    text = "Left column. Right column. Next page."
    spans = [(2, 0, 12), (2, 13, 26), (3, 27, len(text))]
    assert text_by_page(text, spans) == [(2, "Left column. Right column."), (3, "Next page.")]


def test_text_by_page_keeps_one_page_item_whole():
    assert text_by_page("Whole text", [(4, 0, 3), (4, 5, 7)]) == [(4, "Whole text")]


def test_extract_folder_rejects_a_missing_folder(tmp_path):
    with pytest.raises(NotADirectoryError, match="extract: not a folder"):
        next(extract_folder(tmp_path / "missing", tmp_path / "out"))
