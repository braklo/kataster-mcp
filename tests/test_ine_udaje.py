"""Labelled rows below a parcel, a building, a unit or an owner ('Iné údaje', 'Titul nadobudnutia', 'Poznámky', 'Právny
vzťah k pozemku'): the label may repeat and in the PDF its text may wrap. Synthetic: the anonymised extracts have every
such row once, the texts here are invented."""

import inspect
import json
from pathlib import Path

import pytest

from kataster_mcp.lv import LV_FUNCS
from kataster_mcp.parsers import lv, lv_pdf, nahlad
from test_osoba import _offline
from test_plomba import _import

FIX = Path(__file__).parent / "fixtures"
HTML = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8")
FLATS = (FIX / "lv_vypis_byty_anon.html").read_text(encoding="utf-8")
RUNS = json.loads((FIX / "lv_pdf_runs_lv1926_anon.json").read_text(encoding="utf-8"))
FLAT_RUNS = json.loads((FIX / "lv_pdf_runs_byty_anon.json").read_text(encoding="utf-8"))
NOTE = "Iné údaje: Bez zápisu"
FIRST, SECOND = "Fiktívna poznámka A", "Fiktívna poznámka B"
A, B = "ČASŤ A", "ČASŤ B"
UNPLACED = "nezaradene_riadky"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _rows(section: str, *texts: str, nth: int = 0, page: str = HTML) -> list[list[str]]:
    """Rows of the HTML extract with the nth note of the section replaced by these rows."""
    rows = lv.rows_of(page)
    start = next(i for i, r in enumerate(rows) if r[0].startswith(section))
    at = [i for i, r in enumerate(rows) if i > start and r == [NOTE]][nth]
    return [*rows[:at], *([t] for t in texts), *rows[at + 1:]]


def _notes(d: dict) -> tuple[list, list]:
    return [p.get("ine_udaje") for p in d["cast_a"]], [o.get("ine_udaje") for o in d["cast_b"]["vlastnici"]]


def _pdf(section: str, *lines: tuple[str, float] | str, nth: int = 0, runs: list[dict] = RUNS) -> dict:
    """The PDF with the nth note of the section replaced by these lines; (text, x) for a line that starts elsewhere."""
    start = next(i for i, r in enumerate(runs) if r["t"].startswith(section))
    at = [i for i, r in enumerate(runs) if i > start and r["t"] == NOTE][nth]
    new = [{**runs[at], "t": ln[0] if isinstance(ln, tuple) else ln, "x": ln[1] if isinstance(ln, tuple) else runs[at]["x"],
            "y": round(runs[at]["y"] - 2 * k, 1)} for k, ln in enumerate(lines)]
    return lv_pdf.parse_runs([*runs[:at], *new, *runs[at + 1:]])


TWO = [f"Iné údaje: {FIRST}", f"Iné údaje: {SECOND}"]


@pytest.mark.parametrize("texts, kept", [
    (TWO, f"{FIRST}\n{SECOND}"),
    (TWO[::-1], f"{SECOND}\n{FIRST}"),
    ([NOTE, *TWO], f"Bez zápisu\n{FIRST}\n{SECOND}"),
    ([TWO[0], TWO[0]], f"{FIRST}\n{FIRST}"),
    ([TWO[0]], FIRST),
    ([f"Iné údaje:\n{FIRST}: x\n{SECOND}"], f"{FIRST}: x\n{SECOND}"),  # one row with two lines, as before
    (["Iné údaje:", TWO[1]], SECOND),
    ([TWO[0], "Iné údaje:"], FIRST + "\n"),
], ids=["two", "order", "three", "same twice", "one", "lines in one row", "first empty", "second empty"])
@pytest.mark.parametrize("section, nth", [(A, 0), (A, 25), (B, 0), (B, 1)])
def test_every_row_is_kept_in_the_html_extract(section, nth, texts, kept):
    parcels, owners = _notes(lv.parse_rows(_rows(section, *texts, nth=nth)))
    here, other = (parcels, owners) if section == A else (owners, parcels)
    assert here[nth] == kept
    assert {*here[:nth], *here[nth + 1:], *other} == {"Bez zápisu"}


@pytest.mark.parametrize("section, nth", [(A, 0), (A, 25), (B, 0), (B, 1)])
@pytest.mark.parametrize("lines", [
    TWO,
    ["Iné údaje: Fiktívna", "poznámka A", "Iné údaje: Fiktívna", "poznámka B"],  # both wrap
    ["Iné údaje:", FIRST, TWO[1]]], ids=["two", "wrapped", "label alone"])
def test_pdf_gives_the_same_as_html(section, nth, lines):
    assert _notes(_pdf(section, *lines, nth=nth)) == _notes(lv.parse_rows(_rows(section, *TWO, nth=nth)))


def test_untouched_extracts_stay_the_same():
    d = lv.parse_lv(HTML)
    assert _notes(d) == _notes(lv_pdf.parse_runs(RUNS)) == (["Bez zápisu"] * 26, ["Bez zápisu"] * 2)


def test_order_number_inside_a_long_note():
    """The order number is centred in the block of the owner, so with a long note it lands between its lines."""
    at = [i for i, r in enumerate(RUNS) if r["t"] == "2" and r["x"] < 100][-1]
    last = [i for i, r in enumerate(RUNS) if r["t"] == NOTE][-1]
    runs = [*RUNS[:at], *RUNS[at + 1:last], {**RUNS[last], "t": "Iné údaje: Fiktívna"}, {**RUNS[last], "t": "2", "x": 57.3, "y": 81.0},
            {**RUNS[last], "t": "poznámka", "y": 77.0}, {**RUNS[last], "t": "2024", "y": 73.0}, *RUNS[last + 1:]]
    d = lv_pdf.parse_runs(runs)
    owner = d["cast_b"]["vlastnici"][-1]
    assert (owner["poradie"], owner["ine_udaje"], owner["poznamka"]) == (2, "Fiktívna poznámka 2024", "Bez zápisu")
    assert "poznamka_pdf" not in d


def test_note_that_goes_on_on_the_next_page():
    at = next(i for i, r in enumerate(RUNS) if r["t"] == NOTE and RUNS[i - 1]["p"] == r["p"] - 1)  # first of its page
    d = lv_pdf.parse_runs([*RUNS[:at], {**RUNS[at], "t": "Iné údaje: Fiktívna", "p": RUNS[at - 1]["p"], "y": 38.0},
                           {**RUNS[at], "t": "poznámka"}, *RUNS[at + 1:]])
    parcels, _ = _notes(d)
    assert parcels.count("Fiktívna poznámka") == 1 and len(parcels) == 26 and d["uplnost"]["cast_a_neprecitane_riadky"] == 0


@pytest.mark.parametrize("line", [("Text vedľa", 60.0), "Legenda", "Počet niečoho: 1", "Plomba vyznačená na základe V-1/2000 (Zmluva)"], ids=str)
def test_line_that_is_not_part_of_the_note(line):
    parcels, _ = _notes(_pdf(A, f"Iné údaje: {FIRST}", line, nth=25))
    assert parcels[25] == FIRST


def _below(rows: list[list[str]], label: str, *texts: str, nth: int = 0, section: str = B) -> list[list[str]]:
    """These rows below the nth row of the section that starts with the label."""
    start = next(i for i, r in enumerate(rows) if r[0].startswith(section))
    at = [i for i, r in enumerate(rows) if i > start and " ".join(r).startswith(label)][nth]
    return [*rows[:at + 1], *([t] for t in texts), *rows[at + 1:]]


def _below_pdf(runs: list[dict], label: str, *texts: str, nth: int = 0) -> dict:
    """The same for the PDF, only for a label with its text on one line."""
    at = [i for i, r in enumerate(runs) if r["t"].startswith(label) and r["t"] != label + ":"][nth]
    return lv_pdf.parse_runs([*runs[:at + 1], *({**runs[at], "t": t, "y": round(runs[at]["y"] - 2 * k, 1)}
                                               for k, t in enumerate(texts, 1)), *runs[at + 1:]])


@pytest.mark.parametrize("label, field", [("Titul nadobudnutia", "titul_nadobudnutia"), ("Poznámky", "poznamka")])
def test_repeated_title_and_notes_of_an_owner(label, field):
    more = [f"{label}: {FIRST}", f"{label}: {SECOND}"]
    html = lv.parse_rows(_below(lv.rows_of(HTML), label, *more))
    at = "Poznámky" if field == "poznamka" else "Iné údaje"  # the PDF has the text of the title on lines of its own
    pdf = _below_pdf(RUNS, at, *more, nth=0 if field == "poznamka" else 26)
    for d, plain in ((html, lv.parse_lv(HTML)), (pdf, lv_pdf.parse_runs(RUNS))):
        first, second = plain["cast_b"]["vlastnici"]
        assert d["cast_b"]["vlastnici"] == [{**first, field: f"{first[field]}\n{FIRST}\n{SECOND}"}, second]


def test_wrapped_notes_of_an_owner_in_the_pdf():
    d = _below_pdf(RUNS, "Poznámky", "a jej pokračovanie")
    assert [o["poznamka"] for o in d["cast_b"]["vlastnici"]] == ["Bez zápisu a jej pokračovanie", "Bez zápisu"]


def test_repeated_title_in_the_preview():
    page = (FIX / "lv_nahlad_anon.html").read_text(encoding="utf-8")
    start = page.rfind("<tr", 0, page.index("Titul nadobudnutia"))
    end = page.index("</tr>", start) + len("</tr>")
    d = nahlad.parse_nahlad(page[:end] + page[start:end].replace("TEST-1", "TEST-9") + page[end:])
    first, second = (o["titul_nadobudnutia"] for o in d["cast_b"]["vlastnici"])
    assert first == f"{second}\n{second.replace('TEST-1', 'TEST-9')}"


SPOUSES = ("titul_nadobudnutia", "ine_udaje", "poznamka")


def _pairs(d: dict) -> list[list[dict]]:
    owners = d["cast_b"]["vlastnici"]
    return [[a, b] for a, b in zip(owners, owners[1:]) if a.get("bsm") and b.get("bsm") and a["poradie"] == b["poradie"]]


@pytest.mark.parametrize("d, fields, pairs", [
    (lv.parse_lv(FLATS), SPOUSES, 2), (lv_pdf.parse_runs(FLAT_RUNS), SPOUSES, 2),
    *((nahlad.parse_nahlad((FIX / f"lv_nahlad_{n}_anon.html").read_text(encoding="utf-8")), SPOUSES[:1], k)
      for n, k in (("byty", 2), ("stavba", 1)))], ids=["html", "pdf", "preview", "preview house"])
def test_both_spouses_have_what_stands_below_their_entry(d, fields, pairs):
    assert len(_pairs(d)) == pairs
    for one, other in _pairs(d):
        assert one["meno"] != other["meno"] and all(one[f] and one[f] == other[f] for f in fields)


def test_repeated_rows_of_spouses_go_to_them_only():
    rows = lv.rows_of(FLATS)
    entry = next(i for i, r in enumerate(rows) if lv._owner_row(r) and r[0] == "138")
    note = next(i for i, r in enumerate(rows) if i > entry and r == [NOTE])
    owners = lv.parse_rows([*rows[:note + 1], [TWO[0]], *rows[note + 1:]])["cast_b"]["vlastnici"]
    assert {o["poradie"] for o in owners if o["ine_udaje"] != "Bez zápisu"} == {138}
    assert [o["ine_udaje"] for o in owners if o["poradie"] == 138] == [f"Bez zápisu\n{FIRST}"] * 2


def test_seal_below_spouses_stays_one():
    rows = lv.rows_of(FLATS)
    entry = next(i for i, r in enumerate(rows) if lv._owner_row(r) and r[0] == "138")
    d = lv.parse_rows([*rows[:entry + 1], ["Plomba vyznačená na základe V-1/2000 (Zmluva)"], *rows[entry + 1:]])
    assert [(s["tyka_sa"]["druh"], s["tyka_sa"]["poradie"]) for s in d["plomby"]] == [("vlastnik", 138)]


@pytest.mark.parametrize("read", [lambda *t, **k: lv.parse_rows(_below(lv.rows_of(FLATS), "Iné údaje", *t, **k)),
                                  lambda *t, nth=0, section=B: _below_pdf(FLAT_RUNS, "Iné údaje", *t, nth=nth + (section == B))],
                         ids=["html", "pdf"])
def test_note_of_a_building_and_of_a_unit(read):
    plain = read()
    assert [b["ine_udaje"] for b in plain["stavby"]] == ["Bez zápisu"]
    assert [u["ine_udaje"] for u in plain["jednotky"]] == ["Bez zápisu"] * 5 and plain["uplnost"][UNPLACED] == 0
    d = read(*TWO, section=A)
    assert d["stavby"] == [{**plain["stavby"][0], "ine_udaje": f"Bez zápisu\n{FIRST}\n{SECOND}"}]
    assert {**d, "stavby": None} == {**plain, "stavby": None}
    d = read(*TWO)
    assert d["jednotky"] == [{**plain["jednotky"][0], "ine_udaje": f"Bez zápisu\n{FIRST}\n{SECOND}"}, *plain["jednotky"][1:]]
    assert {**d, "jednotky": None} == {**plain, "jednotky": None}


def test_no_field_without_the_row():
    d = lv.parse_rows([r for r in lv.rows_of(FLATS) if r != [NOTE]])
    assert not any("ine_udaje" in x for x in [*d["stavby"], *d["jednotky"], *d["cast_a"], *d["cast_b"]["vlastnici"]])
    assert len(d["jednotky"]) == 5 and d["uplnost"][UNPLACED] == 0


def test_repeated_legal_relation_to_the_land():
    label = "Právny vzťah k pozemku"
    other = f"{label} parcelné číslo 1/2 pod stavbou s.č. 1 je evidovaný na liste vlastníctva č. 77."
    for d, plain in ((lv.parse_rows(_below(lv.rows_of(FLATS), label, other, section=A)), lv.parse_lv(FLATS)),
                     (_below_pdf(FLAT_RUNS, label, other), lv_pdf.parse_runs(FLAT_RUNS))):
        assert d["stavby"][0]["pravny_vztah_k_pozemku"] == f"{plain['stavby'][0]['pravny_vztah_k_pozemku']}\n{other}"
        assert d["stavby"][0]["lv_pozemku"] == f"{plain['stavby'][0]['lv_pozemku']}, 77"
        assert "\n" not in plain["stavby"][0]["pravny_vztah_k_pozemku"]


def test_every_other_number_of_the_land_lv_is_kept_once():
    def note(number: str) -> list[str]:
        return [f"Právny vzťah k pozemku je evidovaný na liste vlastníctva č. {number}."]

    d = lv.parse_rows([["VÝPIS Z LISTU VLASTNÍCTVA č. 1"], ["ČASŤ A: MAJETKOVÁ PODSTATA"], ["Stavby"],
                       ["Súpisné číslo", "Na pozemku parcelné číslo", "Druh stavby"],
                       ["1", "1/1", "10"], *(note(n) for n in ("77", "5", "1 077", "77")), ["2", "2/2", "10"], note("5")])
    assert [b["lv_pozemku"] for b in d["stavby"]] == ["77, 5, 1077", "5"]


@pytest.mark.parametrize("label", ["Titul nadobudnutia", "Poznámky"])
@pytest.mark.parametrize("under, page", [("Správca", FLATS), ("Súpisné číslo", FLATS), ("Nájomca", HTML)],
                         ids=["administrator", "unit", "tenant"])
def test_title_or_notes_that_belong_to_no_owner_are_counted(label, under, page):
    rows, row = lv.rows_of(page), f"{label}: {FIRST}"
    d, plain = lv.parse_rows(_below(rows, under, row)), lv.parse_rows(rows)
    assert _below(rows, under, row) != rows and (d["uplnost"].pop(UNPLACED), plain["uplnost"].pop(UNPLACED)) == (1, 0)
    assert d == plain


def test_wrapped_legal_relation_in_the_pdf():
    """The number of the LV of the land closes the sentence, so a line break would take it away."""
    at = next(i for i, r in enumerate(FLAT_RUNS) if r["t"].startswith("Právny vzťah"))
    run, plain = FLAT_RUNS[at], lv_pdf.parse_runs(FLAT_RUNS)
    head, tail = run["t"].split(" je evidovaný ")
    d = lv_pdf.parse_runs([*FLAT_RUNS[:at], {**run, "t": head}, {**run, "t": f"je evidovaný {tail}", "y": run["y"] - 9},
                           *FLAT_RUNS[at + 1:]])
    assert d == plain and plain["stavby"][0]["lv_pozemku"].isdigit()


def _odd_parcel() -> list[list[str]]:
    rows = _rows(A, NOTE)
    at = next(i for i, r in enumerate(rows) if r == [NOTE])
    return [*rows[:at + 1], ["4/a", *rows[at - 1][1:]], [TWO[0]], *rows[at + 1:]]


def _odd_building() -> list[list[str]]:
    rows = lv.rows_of(FLATS)
    at = next(i for i, r in enumerate(rows) if r[0].startswith("Právny vzťah"))
    return [*rows[:at + 2], [rows[at - 1][0], "1-1", *rows[at - 1][2:]], [TWO[0]], *rows[at + 2:]]


@pytest.mark.parametrize("rows", [
    _odd_parcel(), _odd_building(), _below(lv.rows_of(FLATS), "Správca", TWO[0]), _below(lv.rows_of(HTML), "Správca", TWO[0]),
    [r for row in lv.rows_of(HTML) for r in ([row, [TWO[0]]] if row[0].startswith(B) else [row])],
    [r for row in lv.rows_of(HTML) for r in ([row, [TWO[0]]] if row == ["Legenda"] else [row])]],
    ids=["parcel not read", "building not read", "unit administrator", "administrator", "before the owners", "legend"])
def test_row_that_belongs_to_nothing_is_counted_and_given_to_no_other(rows):
    assert [TWO[0]] in rows
    d, plain = lv.parse_rows(rows), lv.parse_rows([r for r in rows if r != [TWO[0]]])
    assert (d["uplnost"].pop(UNPLACED), plain["uplnost"].pop(UNPLACED)) == (1, 0)
    assert d == plain


@pytest.mark.anyio
async def test_import_says_that_a_row_was_left_out(tmp_path):
    end = HTML.index("</p>", HTML.rindex("Správca")) + len("</p>")
    page = HTML[:end] + f"<p>{TWO[0]}</p>" + HTML[end:]
    for text, count in ((page, 1), (HTML, 0)):
        out = await _import(_offline(tmp_path), text)
        said = [w for w in out["varovania"] if "'Iné údaje'" in w]
        assert out["data"]["uplnost"][UNPLACED] == count == len(said) and FIRST not in json.dumps(out, ensure_ascii=False)
        if count:
            assert said == ["LV 1926: 1 row(s) 'Iné údaje', 'Titul nadobudnutia' or 'Poznámky' could not be assigned to a "
                            "parcel, a building, a unit or an owner and are not in the result; see the document."]


def test_preview_does_not_read_the_row_below_a_building():
    """No preview with such a row was seen, so its layout is not guessed; the answer only says that the row is there."""
    page = (FIX / "lv_nahlad_stavba_anon.html").read_text(encoding="utf-8")
    end = page.index("</tr>", page.index("Právny vzťah")) + len("</tr>")
    d = nahlad.parse_nahlad(page[:end] + f"<tr><td>{TWO[0]}</td></tr>" + page[end:])
    assert d.pop("ine_udaje_neprecitane") is True
    assert d == nahlad.parse_nahlad(page) and UNPLACED not in d["uplnost"]


def test_cache_version_covers_every_function_the_parsers_call():
    """A function left out of PARSERS would change the result and leave the version of stored imports as it was."""
    for module in (lv, lv_pdf, nahlad):
        called = {name for f in module.PARSERS if inspect.isfunction(f) for name in _names(f.__code__)}
        own = {name for name in called if inspect.isfunction(getattr(module, name, None))}
        listed = {f.__name__ for f in LV_FUNCS if inspect.isfunction(f)}
        assert own - listed == set(), module.__name__


def _names(code) -> set[str]:
    return set(code.co_names).union(*(_names(c) for c in code.co_consts if inspect.iscode(c)))
