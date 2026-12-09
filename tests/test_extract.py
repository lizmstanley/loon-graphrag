import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from loon_graphrag import extract
from loon_graphrag.extract import ExtractFailed, extract_folder, pending_pdfs, text_by_page
from loon_graphrag.issue import issue_from_path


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


def _pdfs(*names):
    return [(Path(name), issue_from_path(Path(name))) for name in names]


def test_pending_pdfs_leaves_out_pdfs_whose_chunk_file_exists(tmp_path):
    (tmp_path / "1957-3.jsonl").write_text("")
    pending = pending_pdfs(_pdfs("1935.pdf", "1957-3.pdf", "1957-4.pdf"), tmp_path, is_forced=False)
    assert [path.name for path, _ in pending] == ["1935.pdf", "1957-4.pdf"]


def test_pending_pdfs_keeps_every_pdf_when_forced(tmp_path):
    (tmp_path / "1957-3.jsonl").write_text("")
    pending = pending_pdfs(_pdfs("1957-3.pdf", "1957-4.pdf"), tmp_path, is_forced=True)
    assert [path.name for path, _ in pending] == ["1957-3.pdf", "1957-4.pdf"]


def test_extract_folder_skips_a_folder_already_extracted_without_loading_docling(
    tmp_path, monkeypatch, caplog
):
    pdf_dir, out_dir = tmp_path / "pdfs", tmp_path / "chunks"
    pdf_dir.mkdir()
    out_dir.mkdir()
    for slug in ("1935", "1957-3"):
        (pdf_dir / f"{slug}.pdf").write_bytes(b"")
        (out_dir / f"{slug}.jsonl").write_text("")

    def no_converter():
        raise AssertionError("Docling loaded with nothing to extract")

    monkeypatch.setattr(extract, "_converter", no_converter)
    with caplog.at_level(logging.INFO):
        assert list(extract_folder(pdf_dir, out_dir)) == []
    assert "Skipping 2 of 2 PDFs" in caplog.text


@pytest.mark.parametrize("status", ["FAILURE", "SKIPPED"], ids=["failure", "skipped"])
def test_extract_folder_reports_a_pdf_docling_cannot_convert(tmp_path, monkeypatch, status):
    base_models = pytest.importorskip("docling.datamodel.base_models")
    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    (pdf_dir / "1957-3.pdf").write_bytes(b"")

    class FailingConverter:
        def convert(self, path, raises_on_error):
            assert raises_on_error is False
            error = SimpleNamespace(error_message=f"cannot read {path.name}")
            return SimpleNamespace(status=base_models.ConversionStatus[status], errors=[error])

    monkeypatch.setattr(extract, "_converter", FailingConverter)
    results = list(extract_folder(pdf_dir, tmp_path / "chunks"))
    assert results == [ExtractFailed(pdf_dir / "1957-3.pdf", "cannot read 1957-3.pdf")]
    assert not (tmp_path / "chunks" / "1957-3.jsonl").exists()
