import pytest
from conftest import STATE_CHECKLIST_ROWS, checklist_row, write_jsonl

from loon_graphrag import state_checklist
from loon_graphrag.species_names import load_names
from loon_graphrag.state_checklist import (
    STATE_CHECKLIST,
    ChecklistEntry,
    ChecklistParseError,
    DuplicateTaxonError,
    Status,
    load_state_list,
    parse,
    pdf_text,
    read_checklist,
)

DOTS = ". . . . . . . . . . . ."
TEXT = f"""
This Checklist includes {{total}} species of birds officially recorded in Minnesota
R = Regular
                                                2
Order Anseriformes
    Family Anatidae: Whistling-Ducks, Geese, Swans, Ducks
\t\tFulvous Whistling-Duck (Dendrocygna bicolor){DOTS} AO
\t\t\t\t\tTwo records: one spring (1929) and one fall (1950).
      *I Tundra Swan (Cygnus columbianus){DOTS} R
\t\t\t\t\tMigrant throughout, but rare southwest. Two breeding records (1932, 1956), both
     involving an injured bird.

                                                                   3
\t\t* Ross’s Goose (Anser rossii) {DOTS} R

    Breeds rarely.
\t\t* American Barn Owl (Tyto furcata)){DOTS} C
\t\t\t\t\tBreeds south.
 *H Western Wood-Pewee (Contopus sordidulus) {DOTS}  ES
\t\t\t\t\tOne record.
                                            Appendix A
                           Species Removed from the Checklist
              The following species have been included on earlier authoritative
                   lists of Minnesota birds but have since been removed.
\t\t\tThayer’s Gull (Larus thayeri)
\t\t\t\t   Reclassified as a subspecies of Iceland Gull
       (L. glaucoides). Deleted in 2017.
\t\t\tBlack Phoebe (Sayornis nigricans).
\t\t\t\t   One fall sight record (1952).
                                            Appendix B
                               Species Added to the Checklist
     Limpkin (Aramus guarauna)
\t\t 30 May 2021, Washington County.
"""


def test_parse_reads_status_marks_and_annotations_across_pages():
    entries = parse(TEXT.format(total=5))
    assert [(e.name, e.status, e.evidence, e.breeding, e.breeding_note) for e in entries] == [
        ("Fulvous Whistling-Duck", Status.ACCIDENTAL, "O", False, None),
        ("Tundra Swan", Status.REGULAR, None, True, "I"),
        ("Ross’s Goose", Status.REGULAR, None, True, None),
        ("American Barn Owl", Status.CASUAL, None, True, None),
        ("Western Wood-Pewee", Status.EXTIRPATED, "S", True, "H"),
        ("Thayer’s Gull", None, None, False, None),
        ("Black Phoebe", None, None, False, None),
    ]
    assert entries[1].annotation == (
        "Migrant throughout, but rare southwest. Two breeding records (1932, 1956), both "
        "involving an injured bird."
    )
    assert entries[2].annotation == "Breeds rarely."
    assert entries[3].sci_name == "Tyto furcata"
    assert entries[5].annotation == (
        "Reclassified as a subspecies of Iceland Gull (L. glaucoides). Deleted in 2017."
    )


def test_parse_rejects_a_list_shorter_than_the_count_it_states():
    with pytest.raises(ChecklistParseError) as caught:
        parse(TEXT.format(total=6))
    assert (caught.value.stated, caught.value.found) == (6, 5)


def one_page_pdf(*lines: str) -> bytes:
    """A PDF whose one page prints each line in turn."""
    shown = " ".join(f"({line}) Tj 0 -14 Td" for line in lines)
    stream = f"BT /F1 12 Tf 72 720 Td {shown} ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    body, offsets = b"%PDF-1.4\n", []
    for number, content in enumerate(objects, start=1):
        offsets.append(len(body))
        body += b"%d 0 obj\n%s\nendobj\n" % (number, content)
    xref = len(body)
    body += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    body += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    trailer = b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
    return body + trailer % (len(objects) + 1, xref)


def test_pdf_text_gives_each_printed_line_with_single_spaces(tmp_path):
    pdf = tmp_path / "checklist.pdf"
    pdf.write_bytes(one_page_pdf("Brant (     Branta   bernicla) . . . C", "Twenty-two records."))

    assert pdf_text(pdf).splitlines() == [
        "Brant ( Branta bernicla) . . . C",
        "Twenty-two records.",
    ]


def test_main_writes_rows_that_read_back(tmp_path, monkeypatch):
    monkeypatch.setattr(state_checklist, "pdf_text", lambda pdf: TEXT.format(total=5))
    state_checklist.main(["checklist.pdf", "--reference", str(tmp_path)])
    assert list(read_checklist(tmp_path)) == parse(TEXT.format(total=5))


def test_state_list_resolves_names_and_drops_removed_species_now_listed(reference_dir):
    state = load_state_list(reference_dir, load_names(reference_dir))
    assert state.listed["American Herring Gull"] == ChecklistEntry(
        "Herring Gull", "Avis avis", Status.CASUAL, None, False, None, "About Herring Gull."
    )
    assert len(state.listed) == len([r for r in STATE_CHECKLIST_ROWS if r["status"]]) - 1
    assert state.unresolved == ("Carbonated Warbler",)
    assert set(state.removed) == {"Long-tailed Duck"}
    assert [state.status_label(name) for name in ("Snow Goose", "Long-tailed Duck", "Ou")] == [
        "A",
        "removed",
        "not listed",
    ]


def test_state_list_rejects_two_species_that_resolve_to_one_taxon(reference_dir):
    rows = [checklist_row("Herring Gull", "C"), checklist_row("American Herring Gull", "R")]
    write_jsonl(reference_dir / STATE_CHECKLIST, rows)
    with pytest.raises(DuplicateTaxonError) as caught:
        load_state_list(reference_dir, load_names(reference_dir))
    assert caught.value.taxon == "American Herring Gull"
