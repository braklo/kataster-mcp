"""Seals (plomba) in the LV extract. Every proceeding number and owner is invented; the wording and the place of a seal
in the PDF follow published extracts, the HTML variants are synthetic (no HTML extract with a seal was available)."""

import copy
import json
import re

import pytest

from kataster_mcp import sprava
from kataster_mcp.cache import PERSONAL_TTL
from kataster_mcp.lv import IMPORT, LV_VER, changes, older_extract, parse_page
from kataster_mcp.parsers import lv as lv_html
from kataster_mcp.parsers import lv_pdf
from test_core import FIX, _call
from test_osoba import _offline
from test_sprava import _report, _server

SEAL = "Plomba vyznačená na základe V-1/2000 (Kúpna zmluva)"
SEAL_LV = "Plomba na list vlastníctva vyznačená na základe X-2/2000 (Oprava chyby)"
HTML = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8")
RUNS = json.loads((FIX / "lv_pdf_runs_lv1926_anon.json").read_text(encoding="utf-8"))
COMPANY = "FIKTÍVNA FIRMA s.r.o., Testovacia 1/1, Nikde, PSČ 000 00, SR, IČO: 00000001"
PERSON = "FIKTÍVNY Vlastník, Testovacia 1/1, Nikde, PSČ 000 00, SR, Dátum narodenia: 01.01.1900"
PARCEL = {"druh": "parcela", "register": "E", "cislo": "507"}
SEAL_FIELDS = ("plomby", "plomby_stav", "plomby_poznamka")


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _seal(about: dict, number: str = "V-1/2000", doc: str | None = "Kúpna zmluva") -> dict:
    return {"tyka_sa": about, "stav": "read", "konanie": number, "register": number[0], "druh_listiny": doc}


def _rest(d: dict) -> dict:
    return {k: v for k, v in d.items() if k not in SEAL_FIELDS}


# --- the row itself

@pytest.mark.parametrize("text, number, doc", [
    (SEAL, "V-1/2000", "Kúpna zmluva"),
    ("Plomba vyznačená na základe Z-12345/2000 (Osvedčenie (notárska zápisnica) o dedičstve)", "Z-12345/2000",
     "Osvedčenie (notárska zápisnica) o dedičstve"),
    ("PLOMBA VYZNAČENÁ NA ZÁKLADE V - 1/2000", "V-1/2000", None),  # the older layout, without the kind of document
    ("Plomba vyznačená\nna základe V-1/2000 (Kúpna\nzmluva)", "V-1/2000", "Kúpna zmluva")])
def test_seal_row_is_taken_apart(text, number, doc):
    assert lv_html.read_seal(text) == {"stav": "read", "konanie": number, "register": number[0], "druh_listiny": doc}


@pytest.mark.parametrize("text", ["Plomba", "Plomba V-1/2000", "Plomba vyznačená na základe V-1/2000 (Kúpna zmluva",
                                  "Plomba vyznačená na základe V-1/2000 (Zmluva (a) a V-2/2000 (b)",
                                  "Plomba vyznačená na základe V-1/2000, V-2/2000", "Zrušená plomba V-1/2000"])
def test_other_wording_is_kept_as_unread(text):
    assert lv_html.read_seal(text) == {"stav": "unread", "text": text}


# --- PDF

def _after(text: str, *lines: str, runs: list[dict] = RUNS, dy: float = 1.0) -> list[dict]:
    """The runs with lines put under the line that holds text (its last line, when it wraps)."""
    i = next(k for k, r in enumerate(runs) if r["t"] == text)
    while runs[i + 1]["y"] == runs[i]["y"] or runs[i + 1]["t"] == "Pokračovanie fiktívneho textu":
        i += 1
    at = runs[i]
    x = 40.0 if text != PERSON and text != COMPANY else 87.5
    new = [{"p": at["p"], "y": at["y"] - 2 * (n + 1), "x": x, "t": t} for n, t in enumerate(lines)]
    return [*runs[: i + 1], *new, *runs[i + 1:]]


def _company() -> list[dict]:
    """The first owner is a company; its text does not wrap."""
    i = next(k for k, r in enumerate(RUNS) if r["t"] == PERSON)
    assert RUNS[i + 2]["t"] == "Pokračovanie fiktívneho textu"
    return [*RUNS[:i], {**RUNS[i], "t": COMPANY}, RUNS[i + 1], *RUNS[i + 3:]]


@pytest.mark.parametrize("lines, seals", [
    ([SEAL], [_seal({"druh": "vlastnik", "poradie": 1})]),
    ([SEAL, "Plomba vyznačená na základe Z-3/2000 (Osvedčenie, dedičské)"],
     [_seal({"druh": "vlastnik", "poradie": 1}), _seal({"druh": "vlastnik", "poradie": 1}, "Z-3/2000",
                                                      "Osvedčenie, dedičské")]),
    (["Plomba vyznačená na základe V-1/2000 (Kúpna", "zmluva)"], [_seal({"druh": "vlastnik", "poradie": 1})]),
    (["Plomba vyznačená na základe V-1/2000", "(Kúpna zmluva)"], [_seal({"druh": "vlastnik", "poradie": 1})]),
    (["Plomba vyznačená na základe", "V-1/2000 (Kúpna zmluva)"], [_seal({"druh": "vlastnik", "poradie": 1})]),
], ids=["one", "two", "wrapped-inside", "wrapped-before-bracket", "wrapped-before-number"])
def test_pdf_seal_under_an_owner_leaves_the_owner_clean(lines, seals):
    runs = _company()
    d, clean = lv_pdf.parse_runs(_after(COMPANY, *lines, runs=runs)), lv_pdf.parse_runs(runs)
    owner = d["cast_b"]["vlastnici"][0]
    assert owner["ico"] == "00000001" and owner["adresa"] == "Testovacia 1/1, Nikde, PSČ 000 00, SR"
    assert d["plomby"] == seals and d["plomby_stav"] == "found" and "plomby_poznamka" not in d
    assert _rest(d) == _rest(clean)


def test_pdf_wrapped_owner_text_is_still_joined():
    d, clean = lv_pdf.parse_runs(_after(PERSON, SEAL)), lv_pdf.parse_runs(RUNS)
    assert d["cast_b"]["vlastnici"][0]["text"].endswith("Pokračovanie fiktívneho textu")
    assert _rest(d) == _rest(clean) and d["plomby"] == [_seal({"druh": "vlastnik", "poradie": 1})]


def test_pdf_order_number_between_the_lines_of_a_seal():
    """The order number is centred in the block of the owner, so it may fall between two lines of the seal."""
    runs = _after(COMPANY, "Plomba vyznačená na základe V-1/2000 (Kúpna", "1", "zmluva)",
                  runs=[r for r in _company() if not (r["t"] == "1" and r["x"] == 57.3 and r["p"] == 1)])
    runs = [{**r, "x": 57.3} if r["t"] == "1" and r["x"] == 87.5 else r for r in runs]
    d = lv_pdf.parse_runs(runs)
    assert "poznamka_pdf" not in d and [o["poradie"] for o in d["cast_b"]["vlastnici"]] == [1, 2]
    assert d["plomby"] == [_seal({"druh": "vlastnik", "poradie": 1})]


def test_pdf_seal_under_a_parcel_is_not_lost():
    d = lv_pdf.parse_runs(_after("507", SEAL))
    assert d["plomby"] == [_seal(PARCEL)] and _rest(d) == _rest(lv_pdf.parse_runs(RUNS))
    assert d["cast_a"][1]["ine_udaje"] == "Bez zápisu"


def test_pdf_seal_of_the_whole_lv():
    d = lv_pdf.parse_runs(_after("VÝPIS Z LISTU VLASTNÍCTVA č. 1926", SEAL_LV))
    assert d["plomby"] == [_seal({"druh": "lv"}, "X-2/2000", "Oprava chyby")]
    assert _rest(d) == _rest(lv_pdf.parse_runs(RUNS))


def test_pdf_unread_seal_keeps_its_text_and_the_rows_around():
    d = lv_pdf.parse_runs(_after("507", "Plomba podľa návrhu z roku 2000", runs=_after(COMPANY, "Plomba bez čísla",
                                                                                   runs=_company())))
    assert d["plomby"] == [{"tyka_sa": PARCEL, "stav": "unread", "text": "Plomba podľa návrhu z roku 2000"},
                           {"tyka_sa": {"druh": "vlastnik", "poradie": 1}, "stav": "unread", "text": "Plomba bez čísla"}]
    assert d["plomby_stav"] == "unread" and "2 row(s)" in d["plomby_poznamka"]
    assert _rest(d) == _rest(lv_pdf.parse_runs(_company()))


def test_pdf_seal_without_a_number_takes_only_a_few_lines():
    """Nothing says where such a seal ends; the rows after it must not all disappear in it."""
    lines = [f"Fiktívny riadok {n}" for n in range(1, 11)]
    d = lv_pdf.parse_runs(_after("ČASŤ C: ŤARCHY", "Plomba bez čísla", *lines))
    [seal] = d["plomby"]
    assert seal["stav"] == "unread" and seal["text"] == " ".join(["Plomba bez čísla", *lines[:5]])
    assert d["cast_c"][:6] == [seal["text"], *lines[5:]]
    assert d["cast_c"][6:] == lv_pdf.parse_runs(RUNS)["cast_c"]


def test_pdf_owner_called_plomba_is_an_owner():
    runs = [{**r, "t": r["t"].replace("FIKTÍVNY Vlastník", "PLOMBA Fiktívny")} for r in RUNS]
    d = lv_pdf.parse_runs(runs)
    assert d["cast_b"]["vlastnici"][0]["meno"] == "PLOMBA Fiktívny" and d["plomby"] == []


# --- block of flats: a seal of an owner names the unit, a seal of the unit itself is not attributed

def _flats(text: str, before: str) -> dict:
    runs = json.loads((FIX / "lv_pdf_runs_byty_anon.json").read_text(encoding="utf-8"))
    b = next(k for k, r in enumerate(runs) if r["t"].startswith("ČASŤ B"))
    i = next(k for k, r in enumerate(runs) if k > b and r["t"].startswith(before))
    return lv_pdf.parse_runs([*runs[:i], {**runs[i], "y": runs[i]["y"] + 2, "t": text}, *runs[i:]])


def test_seal_in_a_block_of_flats():
    owner, unit = _flats(SEAL, "Titul nadobudnutia"), _flats(SEAL, "Iné údaje")
    clean = lv_pdf.parse_runs(json.loads((FIX / "lv_pdf_runs_byty_anon.json").read_text(encoding="utf-8")))
    first = clean["cast_b"]["vlastnici"][0]
    assert owner["plomby"] == [_seal({"druh": "vlastnik", "poradie": first["poradie"], "jednotka": first["jednotka"]})]
    assert unit["plomby"] == [_seal({"druh": "unknown", "cast": "B"})]
    assert _rest(owner) == _rest(clean) and _rest(unit) == _rest(clean)


def test_seal_under_a_building_is_not_attributed_to_a_parcel():
    page = (FIX / "lv_vypis_byty_anon.html").read_text(encoding="utf-8")
    i = page.index("</tr>", page.index(">390/30<")) + len("</tr>")
    d = parse_page(f'{page[:i]}<tr><td colspan="6">{SEAL}</td></tr>{page[i:]}'.encode())
    assert d["plomby"] == [_seal({"druh": "unknown", "cast": "A"})]
    assert _rest(d) == _rest(parse_page(page.encode()))


# --- HTML (synthetic places of the same rows)

def _row(after: str, html: str) -> str:
    i = HTML.index("</tr>", HTML.index(after)) + len("</tr>")
    return HTML[:i] + html + HTML[i:]


OWNER_CELL = "Dátum narodenia: 01.01.1900</td>"
HTML_SEALS = {
    "row under a parcel": (_row(">507<", f'<tr><td colspan="6" class="red12Bold">{SEAL}</td></tr>'), PARCEL),
    "full-width row": (_row(">507<", f"<tr><td>{SEAL}</td>{'<td></td>' * 5}</tr>"), PARCEL),
    "row under an owner": (_row(OWNER_CELL, f'<tr><td colspan="2">{SEAL}</td></tr>'), {"druh": "vlastnik", "poradie": 1}),
    "inside the cell of an owner": (HTML.replace(OWNER_CELL, f'{OWNER_CELL[:-5]}<div class="red12Bold">{SEAL}</div></td>'),
                                    {"druh": "vlastnik", "poradie": 1}),
    "paragraph above part A": (HTML.replace("ČASŤ A:", f"</p><p>{SEAL}</p><p>ČASŤ A:"), {"druh": "lv"}),
    "div outside the tables": (HTML.replace("<p class=\"black12Bold\"", f"<div><b>Plomba</b>{SEAL[6:]}</div><p", 1),
                               {"druh": "lv"}),
}


@pytest.mark.parametrize("place", HTML_SEALS)
def test_html_seal_in_every_place(place):
    page, about = HTML_SEALS[place]
    assert page != HTML
    d = parse_page(page.encode())
    assert d["plomby"] == [_seal(about)] and _rest(d) == _rest(parse_page(HTML.encode()))


def test_html_two_seals_in_one_cell():
    d = parse_page(_row(">507<", f'<tr><td colspan="6"><div>{SEAL}</div><div>{SEAL_LV}</div></td></tr>').encode())
    assert d["plomby"] == [_seal(PARCEL), _seal({"druh": "lv"}, "X-2/2000", "Oprava chyby")]


def test_word_inside_another_row_is_reported_and_the_row_stays():
    page = HTML.replace("Poznámky: Bez zápisu", "Poznámky: Zrušená plomba V-1/2000", 1)
    d = parse_page(page.encode())
    assert d["cast_b"]["vlastnici"][0]["poznamka"] == "Zrušená plomba V-1/2000"
    assert d["plomby"] == [{"tyka_sa": {"druh": "vlastnik", "poradie": 1}, "stav": "unread",
                            "text": "Poznámky: Zrušená plomba V-1/2000"}]


def test_seal_after_an_unread_parcel_is_not_given_to_the_parcel_above():
    page = _row(">507<", f'<tr><td colspan="6">{SEAL}</td></tr>').replace(">507<", ">507/1/2<", 1)
    assert parse_page(page.encode())["plomby"] == [_seal({"druh": "unknown", "cast": "A"})]


# --- what the server says

@pytest.mark.parametrize("name", ["lv_vypis_anon.html", "lv_vypis_byty_anon.html", "lv_vypis_anon_generated.pdf"])
def test_extract_without_a_seal_speaks_only_of_this_document(name):
    d = parse_page((FIX / name).read_bytes())
    assert d["plomby"] == [] and d["plomby_stav"] == "not_found"
    assert d["hlavicka"]["Údaje platné k"] in d["plomby_poznamka"] and "in this extract" in d["plomby_poznamka"]


@pytest.mark.parametrize("name", ["lv_nahlad_anon.html", "lv_nahlad_byty_anon.html", "lv_nahlad_stavba_anon.html"])
def test_preview_does_not_say_whether_there_is_a_seal(name):
    d = parse_page((FIX / name).read_bytes())
    assert d["plomby"] is None and d["plomby_stav"] == "unknown" and "not read" in d["plomby_poznamka"]


@pytest.mark.anyio
async def test_import_shows_and_stores_the_seals(tmp_path):
    page = _row(OWNER_CELL, "<tr><td colspan=\"2\">Plomba FIKTÍVNY text</td></tr>")
    page = page.replace("ČASŤ A:", f"</p><p>{SEAL_LV}</p><p>ČASŤ A:")
    (tmp_path / "lv").mkdir()
    f = tmp_path / "lv" / "vypis.html"
    f.write_text(page, encoding="utf-8")
    s = _offline(tmp_path)
    one = await _call(s, "kataster_lv_import", {"path": str(f)})
    many = await _call(s, "kataster_lv_import", {"path": str(f.parent)})
    stored = s.app_state.osoby.get(IMPORT, LV_VER, "871541|1926", None)[0]["lv"]
    unread = {"tyka_sa": {"druh": "vlastnik", "poradie": 1}, "stav": "unread"}
    whole = _seal({"druh": "lv"}, "X-2/2000", "Oprava chyby")
    assert one["data"]["plomby"] == stored["plomby"] == [whole, {**unread, "text": "Plomba FIKTÍVNY text"}]
    assert many["data"]["lv"][0]["plomby"] == [whole, unread] and many["data"]["lv"][0]["plomby_stav"] == "found"
    for out in (one, many):
        assert any("X-2/2000 (the whole LV)" in w for w in out["varovania"])
        assert any("1 row(s) mention a seal" in w for w in out["varovania"])


@pytest.mark.anyio
async def test_import_without_a_seal_does_not_warn(tmp_path):
    out = await _call(_offline(tmp_path), "kataster_lv_import", {"html": HTML})
    assert out["data"]["plomby_stav"] == "not_found" and not re.search("plomba", " ".join(out["varovania"]))


@pytest.mark.anyio
async def test_company_with_a_seal_in_the_pdf_is_found_by_ico(tmp_path, monkeypatch):
    runs = _after(COMPANY, SEAL, runs=_company())
    monkeypatch.setattr(lv_pdf, "pdf_runs", lambda data: runs)
    f = tmp_path / "vypis.pdf"
    f.write_bytes(b"%PDF-1.4 (runs come from the fixture)")
    s = _offline(tmp_path)
    await _call(s, "kataster_lv_import", {"path": str(f)})
    out = await _call(s, "kataster_osoba_prehlad", {"ico": "00000001"})
    assert len(out["data"]["osoby"]) == 1 and out["data"]["osoby"][0]["lv"][0]["lv"] == "1926"


# --- warnings of the other tools

UNREAD = "Plomba FIKTÍVNY text"
DATE = "6.10.2026 18:00:00"
PREVIEW = (FIX / "lv_nahlad_anon.html").read_text(encoding="utf-8")


def _sealed(*lines: str, after: str = ">507<", page: str = HTML) -> str:
    i = page.index("</tr>", page.index(after, page.index("ČASŤ A"))) + len("</tr>")
    return page[:i] + "".join(f'<tr><td colspan="6">{t}</td></tr>' for t in lines) + page[i:]


def _about_seals(out: dict) -> list[str]:
    return [w for w in out["varovania"] if "plomba" in w]


@pytest.mark.anyio
async def test_overview_names_the_seals_of_the_persons_lvs(tmp_path):
    s = _offline(tmp_path)
    args = {"priezvisko": "Vlastník", "meno": "Fiktívny"}
    somebody_else = _sealed(SEAL).replace("1926", "1927").replace("FIKTÍVNY Vlastník", "SKÚŠOBNÝ Iný")
    for page in (HTML, somebody_else):
        await _call(s, "kataster_lv_import", {"html": page})
    assert _about_seals(await _call(s, "kataster_osoba_prehlad", args)) == []  # no preview, no seal of this person

    page = _sealed(SEAL, UNREAD, after=OWNER_CELL).replace("ČASŤ A:", f"</p><p>{SEAL_LV}</p><p>ČASŤ A:")
    await _call(s, "kataster_lv_import", {"html": page.replace("1926", "1928")})
    await _call(s, "kataster_lv_import", {"html": _sealed(UNREAD).replace("1926", "1929")})
    out = await _call(s, "kataster_osoba_prehlad", args)
    assert _about_seals(out) == [
        f"LV 1928 (k.ú. 871541): seal (plomba) marked, a land registry proceeding was pending as of the date of data ({DATE}): "
        "X-2/2000 (the whole LV); V-1/2000 (owner no. 1).",
        "LV 1928 (k.ú. 871541): 1 row(s) mention a seal (plomba) but were not read; check them in the document.",
        "LV 1929 (k.ú. 871541): 1 row(s) mention a seal (plomba) but were not read; check them in the document."]
    assert UNREAD not in json.dumps(out, ensure_ascii=False)


@pytest.mark.anyio
async def test_overview_counts_the_previews_in_one_warning(tmp_path):
    s = _offline(tmp_path)
    args = {"priezvisko": "Vlastník", "meno": "Fiktívny"}
    somebody_else = PREVIEW.replace("1926", "1927").replace("FIKTÍVNY Vlastník", "SKÚŠOBNÝ Iný")
    for page in (HTML.replace("1926", "1925"), somebody_else):
        await _call(s, "kataster_lv_import", {"html": page})
    assert _about_seals(await _call(s, "kataster_osoba_prehlad", args)) == []

    for number, count in (("1928", 1), ("1929", 2)):
        await _call(s, "kataster_lv_import", {"html": PREVIEW.replace("1926", number)})
        [warning] = _about_seals(await _call(s, "kataster_osoba_prehlad", args))
        assert warning.startswith(f"{count} LV(s) in this overview were imported as an LV preview")
        assert "extract" in warning


@pytest.mark.anyio
@pytest.mark.parametrize("page, said", [
    (HTML, []),
    (_sealed(SEAL), ["V-1/2000 (parcel E 507)", "may change the data the annex was compared with"]),
    (_sealed(SEAL, UNREAD), ["V-1/2000 (parcel E 507)", "1 row(s) mention", "may change the data the annex was compared with"]),
    (_sealed(UNREAD), ["1 row(s) mention", "could not be verified"]),
    (PREVIEW, ["could not be verified: the stored LV preview"]),
], ids=["not found", "found", "found and unread", "unread", "preview"])
async def test_annex_check_warns_and_keeps_the_states(tmp_path, page, said):
    s = _offline(tmp_path)
    await _call(s, "kataster_lv_import", {"html": page})
    out = await _call(s, "kataster_kontrola_prilohy", {"ku": "871541", "lv": "1926", "riadky": [
        {"riadok": 1, "register": "E", "cislo": "507", "vymera_m2": 4720},
        {"riadok": 2, "register": "E", "cislo": "503", "vymera_m2": 1},
        {"riadok": 3, "register": "E", "cislo": "503"}]})
    assert out["data"]["pocty"] == {"zhoda": 1, "rozdiel": 1, "neoverene": 1, "spolu": 3}
    warnings = _about_seals(out)
    assert len(warnings) == len(said) and all(part in w for part, w in zip(said, warnings))
    assert UNREAD not in json.dumps(out, ensure_ascii=False)


# --- comparison of two imports of the same LV

NEWER = "7.10.2026 18:00:00"
OWNER_1 = {"druh": "vlastnik", "poradie": 1}


def _compare(old: str, new: str, edit=None) -> dict:
    """old -> new, the second one with a newer date of data; edit changes the parsed newer LV."""
    a, b = parse_page(old.encode()), parse_page(new.replace(DATE, NEWER).encode())
    if edit:
        edit(b)
    out = changes(a, b)
    assert out["do"]["udaje_platne_k"] == NEWER and changes(b, a) == out  # whatever the order of the arguments
    return out


def _diff(about: dict, number: str = "V-1/2000", doc="Kúpna zmluva", **extra) -> dict:
    return {"konanie": number, "register": number[0], "druh_listiny": doc, "tyka_sa": about, **extra}


def test_new_seal_is_a_change():
    out = _compare(HTML, _sealed(SEAL))
    assert out["bez_zmien"] is False and out["plomby"] == {"pribudli": [_diff(PARCEL)]}
    assert "plomby_neporovnane" not in out


def test_seal_that_is_gone_says_nothing_about_the_proceeding():
    out = _compare(_sealed(SEAL), HTML)
    assert out["bez_zmien"] is False and out["plomby"]["ubudli"] == [_diff(PARCEL)] and "pribudli" not in out["plomby"]
    assert "no longer in the newer extract" in out["plomby"]["poznamka"]
    assert "does not say how the proceeding ended" in out["plomby"]["poznamka"]


def test_changed_kind_of_document_is_a_changed_seal():
    out = _compare(_sealed(SEAL), _sealed(SEAL.replace("Kúpna", "Darovacia")))
    assert out["bez_zmien"] is False
    assert out["plomby"] == {"zmenene": [_diff(PARCEL, doc=["Kúpna zmluva", "Darovacia zmluva"])]}


def test_same_proceeding_on_another_parcel_is_another_seal():
    out = _compare(_sealed(SEAL), _sealed(SEAL, after=">503<"))
    assert out["bez_zmien"] is False and out["plomby"]["ubudli"] == [_diff(PARCEL)]
    assert out["plomby"]["pribudli"] == [_diff({**PARCEL, "cislo": "503"})]


def test_two_documents_of_one_proceeding_are_told_apart():
    deed, pledge = SEAL, SEAL.replace("Kúpna", "Záložná")
    out = _compare(_sealed(deed, pledge), _sealed(pledge))
    assert out["plomby"]["ubudli"] == [_diff(PARCEL)] and "zmenene" not in out["plomby"]
    assert _compare(_sealed(deed, pledge), _sealed(pledge, deed))["bez_zmien"] is True


@pytest.mark.parametrize("page", [HTML, _sealed(SEAL), _sealed(SEAL, SEAL_LV, after=OWNER_CELL)],
                         ids=["none", "parcel", "owner and LV"])
def test_same_seals_are_no_change(page):
    out = _compare(page, page)
    assert out["bez_zmien"] is True and not {"plomby", "plomby_neporovnane"} & out.keys()


def test_owner_with_another_order_number_keeps_the_seal():
    """One proceeding was marked under both owners; the first one left and the second one is now number 1."""
    old = parse_page(_sealed(SEAL, after=OWNER_CELL).encode())
    old["plomby"].append(_seal({**OWNER_1, "poradie": 2}))
    new = copy.deepcopy(old)
    new["cast_b"]["vlastnici"] = [{**new["cast_b"]["vlastnici"][1], "poradie": 1}]
    new["plomby"] = [_seal(OWNER_1)]
    out = changes(old, new)
    assert out["plomby"]["ubudli"] == [_diff(OWNER_1)] and not {"pribudli", "zmenene"} & out["plomby"].keys()
    del old["cast_b"]["vlastnici"][0], old["plomby"][0]
    assert changes(old, new)["bez_zmien"] is True  # only the number differs


def test_seal_that_moved_to_another_owner_is_a_change():
    """The owners only swapped their order numbers, the seal is still under number 1: it concerns another person."""
    def swap(d: dict) -> None:
        first, last = d["cast_b"]["vlastnici"]
        first["poradie"], last["poradie"] = last["poradie"], first["poradie"]
    out = _compare(_sealed(SEAL, after=OWNER_CELL), _sealed(SEAL, after=OWNER_CELL), swap)
    assert "vlastnici" not in out and out["bez_zmien"] is False
    assert out["plomby"]["ubudli"] == out["plomby"]["pribudli"] == [_diff(OWNER_1)]


def test_person_listed_twice_is_told_apart_by_the_order_number():
    def twice(d: dict, sealed: int) -> dict:
        first = d["cast_b"]["vlastnici"][0]
        d["cast_b"]["vlastnici"] = [first, {**first, "poradie": 2}]
        d["plomby"][0]["tyka_sa"]["poradie"] = sealed
        return d

    def lv(sealed: int) -> dict:
        return twice(parse_page(_sealed(SEAL, after=OWNER_CELL).encode()), sealed)
    assert changes(lv(1), lv(1))["bez_zmien"] is True
    out = changes(lv(1), lv(2))
    note = out["plomby"]["pribudli"][0].get("poznamka", "")
    assert out["bez_zmien"] is None and "paired by the order number" in note
    assert out["plomby"]["pribudli"] == [_diff({**OWNER_1, "poradie": 2}, poznamka=note)]


@pytest.mark.parametrize("old, new, which", [
    (PREVIEW, HTML, "older document"), (_sealed(SEAL), PREVIEW, "newer document"),
    (PREVIEW, PREVIEW, "older and newer document")], ids=["older", "newer", "both"])
def test_preview_cannot_be_compared_and_is_not_without_changes(old, new, which):
    out = _compare(old, new)
    assert out["bez_zmien"] is None and "plomby" not in out
    assert "not compared" in out["plomby_neporovnane"] and which in out["plomby_neporovnane"]


def test_other_changes_are_reported_next_to_a_preview():
    def edit(d: dict) -> None:
        d["cast_a"][0]["vymera_m2"] += 1
    out = _compare(PREVIEW, PREVIEW, edit)
    assert out["bez_zmien"] is False and "plomby_neporovnane" in out


@pytest.mark.parametrize("old, new, counts, seals, same", [
    ([UNREAD], [UNREAD], (1, 1), {}, None),
    ([], [UNREAD], (0, 1), {}, None),
    ([SEAL, UNREAD], [SEAL], (1, 0), {}, None),
    ([SEAL], [UNREAD], (0, 1), {"ubudli": [_diff(PARCEL, neiste=True)]}, None),  # the unread row may be this seal
    ([UNREAD], [SEAL], (1, 0), {"pribudli": [_diff(PARCEL, neiste=True)]}, None),
    ([], [SEAL, UNREAD], (0, 1), {"pribudli": [_diff(PARCEL)]}, False),  # the older one was read whole: it is new
    ([SEAL, UNREAD], [], (1, 0), {"ubudli": [_diff(PARCEL)]}, False),
], ids=["both", "only newer", "read ones agree", "gone or unread", "new or unread", "new", "gone"])
def test_unread_rows_make_the_comparison_partial(old, new, counts, seals, same):
    out = _compare(_sealed(*old), _sealed(*new))
    assert out["bez_zmien"] is same
    assert {k: v for k, v in out.get("plomby", {}).items() if k != "poznamka"} == seals
    assert f"{counts[0]} row(s) of the older and {counts[1]} of the newer" in out["plomby_neporovnane"]
    assert ("no longer in" in out.get("plomby", {}).get("poznamka", "")) == (seals.get("ubudli") == [_diff(PARCEL)])
    assert UNREAD not in json.dumps(out, ensure_ascii=False)


def _part(page: str, *parcels: str) -> str:
    """Synthetic partial extract: the heading and only the given parcels (no real one was available)."""
    a, c = page.index("<tr", page.index("Parcelné číslo")), page.index("ČASŤ B:")
    head, rows = page[:a], re.split(r"(?=<tr)", page[a:c])
    keep, on = [], True
    for row in rows:
        number = re.search(r">(\d+(?:/\d+)?)<", row)
        if number and "vymera" not in row and "Iné údaje" not in row and row.count("<td") > 3:
            on = number.group(1) in parcels
        elif "Legenda" in row:
            on = True
        keep.append(row if on else "")
    out = (head + "".join(keep) + page[c:]).replace("VÝPIS Z LISTU", "ČIASTOČNÝ VÝPIS Z LISTU")
    d = parse_page(out.encode())
    assert [r["cislo"] for r in d["cast_a"]] == list(parcels) and d["uplnost"]["rozsah"] == "partial"
    return out


def test_seal_of_a_parcel_outside_a_partial_extract_is_not_gone():
    both = _sealed(SEAL, page=_sealed(SEAL.replace("V-1", "Z-3"), after=">503<"))
    out = _compare(both, _part(both, "503"))
    assert out["bez_zmien"] is None and "plomby" not in out
    assert out["mimo_porovnania"]["plomby"] == {"len_v_starsom": {"pocet": 1, "zoznam": [_diff(PARCEL)]}}
    out = _compare(_part(both, "503"), both)
    assert out["bez_zmien"] is None and out["mimo_porovnania"]["plomby"].keys() == {"len_v_novsom"}


def test_seal_of_a_parcel_in_both_documents_is_compared():
    out = _compare(_sealed(SEAL), _part(HTML, "507"))
    assert out["bez_zmien"] is False and out["plomby"]["ubudli"] == [_diff(PARCEL)]
    assert "plomby" not in out["mimo_porovnania"]


def test_other_seals_missing_from_a_partial_extract_are_not_gone():
    """The whole LV: not known whether a partial extract shows it. An owner in both documents is compared."""
    page = _sealed(SEAL, after=OWNER_CELL).replace("ČASŤ A:", f"</p><p>{SEAL_LV}</p><p>ČASŤ A:")
    whole = _diff({"druh": "lv"}, "X-2/2000", "Oprava chyby")
    out = _compare(page, _part(HTML, "507"))
    assert out["plomby"]["ubudli"] == [_diff(OWNER_1)]
    assert out["mimo_porovnania"]["plomby"] == {"len_v_starsom": {"pocet": 1, "zoznam": [whole]}}
    out = _compare(HTML, _part(page, "507"))  # shown by the partial one, not by the other: they are new
    assert out["bez_zmien"] is False and out["plomby"] == {"pribudli": [whole, _diff(OWNER_1)]}
    assert "plomby" not in out["mimo_porovnania"]


@pytest.mark.anyio
async def test_second_import_compares_the_seals_without_names(tmp_path):
    s = _offline(tmp_path)
    await _call(s, "kataster_lv_import", {"html": HTML})
    newer = _sealed(SEAL, UNREAD, after=OWNER_CELL).replace(DATE, NEWER)
    (tmp_path / "lv").mkdir()
    (tmp_path / "lv" / "novy.html").write_text(newer, encoding="utf-8")
    [lv] = (await _call(s, "kataster_lv_import", {"path": str(tmp_path / "lv")}))["data"]["lv"]
    assert lv["zmeny"]["bez_zmien"] is False and lv["zmeny"]["plomby"] == {"pribudli": [_diff(OWNER_1)]}
    assert "FIKTÍVNY" not in json.dumps(lv, ensure_ascii=False)


# --- a newer preview replaces an extract with a seal

LATER = "8.10.2026 18:00:00"
OLDER = "starsi_vypis"
ARGS = {"priezvisko": "Vlastník", "meno": "Fiktívny"}


def _at(page: str, date: str) -> str:
    assert DATE in page
    return page.replace(DATE, date)


def _older(*seals: tuple[str, dict], unread: int = 0, date: str | None = DATE, part_c: str = "none") -> dict:
    return {"udaje_platne_k": date, "plomby": [{"konanie": n, "tyka_sa": about} for n, about in seals],
            "neprecitane_riadky": unread, "tarchy": part_c}


def _note(data: dict) -> dict | None:
    """The note without its fixed sentence, which must not pass the seal off as the current state."""
    assert data["plomby"] is None and data["plomby_stav"] == "unknown"
    note = data.get(OLDER)
    if note is None:
        return None
    assert "older extract, not the current state" in note["poznamka"]
    return {k: v for k, v in note.items() if k != "poznamka"}


async def _import(s, *pages: str) -> dict:
    for page in pages:
        out = await _call(s, "kataster_lv_import", {"html": page})
    return out


def _stored(s, ver: str = LV_VER) -> dict:
    return s.app_state.osoby.get(IMPORT, ver, "871541|1926", None)[0]["lv"]


@pytest.mark.anyio
@pytest.mark.parametrize("extract, note, said", [
    (_sealed(SEAL), _older(("V-1/2000", PARCEL)), "had a seal (plomba): V-1/2000 (parcel E 507) and said 'Bez tiarch.' in part C."),
    (_sealed(SEAL, UNREAD, after=OWNER_CELL), _older(("V-1/2000", OWNER_1), unread=1),
     "had a seal (plomba): V-1/2000 (owner no. 1 in that extract), mentioned a seal (plomba) in 1 row(s)"),
    (_sealed(UNREAD), _older(unread=1), "mentioned a seal (plomba) in 1 row(s) that were not read and said 'Bez tiarch.'"),
    (HTML, _older(), "said 'Bez tiarch.' in part C. Not the current state"),
], ids=["parcel", "owner and unread", "unread", "not found"])
async def test_preview_keeps_a_note_about_the_extract_it_replaced(tmp_path, extract, note, said):
    s = _offline(tmp_path)
    out = await _import(s, extract, _at(PREVIEW, NEWER))
    assert out["data"]["ulozenie"]["stav"] == "stored"
    assert _note(out["data"]) == _note(_stored(s)) == note
    overview = await _call(s, "kataster_osoba_prehlad", ARGS)
    annex = await _call(s, "kataster_kontrola_prilohy", {"ku": "871541", "lv": "1926", "riadky": [
        {"riadok": 1, "register": "E", "cislo": "507", "vymera_m2": 4720}]})
    assert annex["data"]["pocty"]["zhoda"] == 1
    for name, result in (("LV 1926", out), ("LV 1926 (k.ú. 871541)", overview), ("LV 1926", annex)):
        warnings = [w for w in result["varovania"] if "an older extract" in w]
        [w] = warnings
        assert w.startswith(f"{name}: an older extract (data as of {DATE}) ") and said in w and "Not the current state" in w
        assert ("does not tell whether the proceeding is still pending" in w) == (extract != HTML)
    assert any("could not be verified" in w for w in annex["varovania"])
    assert any(w.startswith("1 LV(s) in this overview were imported as an LV preview") for w in overview["varovania"])
    assert UNREAD not in json.dumps([out, overview, annex, _stored(s)], ensure_ascii=False)


@pytest.mark.anyio
async def test_next_preview_hands_the_note_over_and_an_extract_ends_it(tmp_path):
    s = _offline(tmp_path)
    await _import(s, _sealed(SEAL), _at(PREVIEW, NEWER), _at(PREVIEW, LATER))
    assert _stored(s)["hlavicka"]["Údaje platné k"] == LATER
    assert _note(_stored(s)) == _older(("V-1/2000", PARCEL))  # the date of the extract, not of the first preview
    await _import(s, _at(HTML, "9.10.2026 18:00:00"))
    assert OLDER not in _stored(s) and _stored(s)["plomby_stav"] == "not_found"
    await _import(s, _at(PREVIEW, "10.10.2026 18:00:00"))
    assert _note(_stored(s)) == _older(date="9.10.2026 18:00:00")  # the newest extract showed no seal


@pytest.mark.anyio
async def test_note_is_deleted_with_the_lv(tmp_path):
    s = _offline(tmp_path)
    await _import(s, _sealed(SEAL), _at(PREVIEW, NEWER))
    db = s.app_state.osoby.db
    db.execute("UPDATE cache SET ulozene = ulozene - ?", (PERSONAL_TTL + 1,))
    s.app_state.osoby.purge()
    assert db.execute("SELECT COUNT(*) FROM cache").fetchone() == (0,)
    out = await _import(s, _at(PREVIEW, LATER))
    assert OLDER not in out["data"] and OLDER not in _stored(s)


@pytest.mark.anyio
async def test_expired_extract_leaves_no_note(tmp_path):
    """Too old, but not deleted yet: it must not come back through the note."""
    s = _offline(tmp_path)
    await _import(s, _sealed(SEAL))
    with s.app_state.osoby.db as db:
        db.execute("UPDATE cache SET ulozene = ulozene - ?", (PERSONAL_TTL + 1,))
    assert OLDER not in (await _import(s, _at(PREVIEW, NEWER)))["data"]


@pytest.mark.anyio
@pytest.mark.parametrize("names", [("a", "b", "c"), ("c", "b", "a")], ids=["older first", "newer first"])
async def test_files_of_one_import_leave_the_same_note(tmp_path, names):
    s = _offline(tmp_path)
    (tmp_path / "lv").mkdir()
    pages = (_at(_sealed(SEAL.replace("V-1", "V-9")), "5.10.2026 18:00:00"), _sealed(SEAL), _at(PREVIEW, NEWER))
    for name, page in zip(names, pages):
        (tmp_path / "lv" / f"{name}.html").write_text(page, encoding="utf-8")
    [lv] = (await _call(s, "kataster_lv_import", {"path": str(tmp_path / "lv")}))["data"]["lv"]
    assert lv["zdroj_typ"] == "nahlad_lv" and _note(lv) == _note(_stored(s)) == _older(("V-1/2000", PARCEL))


def test_newest_older_extract_decides():
    preview = parse_page(_at(PREVIEW, LATER).encode())
    sealed, clean = parse_page(_sealed(SEAL).encode()), parse_page(_at(HTML, NEWER).encode())
    assert older_extract(preview, [clean, sealed])["plomby"] == [] and older_extract(preview, [clean])["tarchy"] == "none"
    clean["uplnost"]["rozsah"] = "partial"  # it lists only selected parcels: no proof that the seal is gone
    assert older_extract(preview, [clean, sealed])["plomby"] == [{"konanie": "V-1/2000", "tyka_sa": PARCEL}]
    assert older_extract(preview, [parse_page(_at(_sealed(SEAL), "9.10.2026 18:00:00").encode())]) is None  # not older


@pytest.mark.anyio
async def test_extract_without_a_date_leaves_a_note_without_a_date(tmp_path):
    s = _offline(tmp_path)
    out = await _import(s, _at(_sealed(SEAL), ""), _at(PREVIEW, NEWER))
    assert not _note(out["data"])["udaje_platne_k"]
    assert any("(data as of an unknown date) had a seal" in w for w in out["varovania"])


@pytest.mark.anyio
async def test_rejected_preview_gets_no_note(tmp_path):
    """The stored extract stays and speaks for itself."""
    s = _offline(tmp_path)
    out = await _import(s, _sealed(SEAL), PREVIEW)
    assert out["data"]["ulozenie"]["stav"] == "preserved_existing" and OLDER not in out["data"]
    assert _stored(s)["plomby_stav"] == "found"


# --- the item in the parcel report

E503 = {"register": "E", "cislo": "503", "ku_kod": "871541"}
UNDER_503 = ">503<"
NOT_FOUND = "vo výpise k 6.10.2026 nenájdená"


def _items(*pages: str, lv_no: str | None = None) -> list[tuple[str, str]]:
    docs = [(parse_page(p.encode()), {}, 0.0) for p in pages]
    items = sprava.seals(E503, docs, lv_no)
    assert all(i["tema"] == "Plomba" and i["zdroj"] for i in items)
    assert all(("navod" in i) == ("Stiahni výpis" in i["text"]) for i in items)
    assert "bez plomby" not in json.dumps(items, ensure_ascii=False).lower()
    assert {i["stav"] for i in items} & {sprava.NONE} == set()
    codes = {"found": sprava.FOUND, "unread": sprava.UNKNOWN, "unknown": sprava.UNKNOWN}
    assert all(i["stav"] == codes.get(i["stav_kod"], NOT_FOUND) for i in items)
    return [(i["stav"], i["text"]) for i in items]


def test_report_reads_seals_only_from_the_extract():
    [(state, text)] = _items(HTML)
    assert state == NOT_FOUND and text.startswith(f"V tomto výpise LV 1926 k dátumu {DATE} sa plomba nenašla")
    [(state, text)] = _items(PREVIEW)
    assert state == sprava.UNKNOWN and "len ako náhľad" in text
    [(state, text)] = _items()
    assert state == sprava.UNKNOWN and "nie je importovaný" in text


def test_report_state_of_an_extract_without_a_date():
    d = parse_page(HTML.encode())
    del d["hlavicka"]["Údaje platné k"]
    [item] = sprava.seals(E503, [(d, {}, 0.0)], None)
    assert item["stav"] == "vo výpise nenájdená" and item["stav_kod"] == "not_found"
    assert "k neuvedenému dátumu" in item["text"]


def test_report_guide_leads_to_the_extract():
    guide = sprava.seals(E503, [], "1926")[0]["navod"]
    assert "prfNumber=1926&cadastralUnitCode=871541&outputType=html" in guide[0]
    assert sprava.seals(E503, [(parse_page(PREVIEW.encode()), {}, 0.0)], None)[0]["navod"] == guide
    unknown = sprava.seals(E503, [], None)[0]["navod"]
    assert "kataster_vlastnici" in unknown[0] and "kataster_lv " in unknown[1] and unknown[2:] == guide[1:]
    assert any("kataster_lv_import" in step for step in guide) and "kataster_sprava" in guide[-1]


def test_report_does_not_use_the_extract_of_another_lv():
    """The parcel may have moved to another LV since the import."""
    [(state, text)] = _items(HTML, lv_no="2000")
    assert state == sprava.UNKNOWN and "Výpis LV 2000 nie je importovaný" in text
    assert _items(HTML, HTML.replace("1926", "2000"), lv_no="2000")[0][1].startswith("V tomto výpise LV 2000 ")


def test_report_tells_the_seals_of_this_parcel_from_the_others():
    page = _sealed(SEAL, after=OWNER_CELL).replace("ČASŤ A:", f"</p><p>{SEAL_LV}</p><p>ČASŤ A:")
    both = _sealed(SEAL.replace("V-1", "Z-3"), page=_sealed(SEAL.replace("V-1", "V-4"), after=UNDER_503, page=page))
    [(state, text)] = _items(both)
    assert state == sprava.FOUND and f"k dátumu {DATE}" in text
    assert "X-2/2000 (celý LV); V-4/2000 (táto parcela); V-1/2000 (vlastník č. 1)." in text
    assert "Z-3" not in text and text.endswith("Plomby pri iných parcelách LV: 1.")
    [(state, text)] = _items(_sealed(SEAL))
    assert state == sprava.FOUND and "pri iných parcelách (počet: 1)" in text and "V-1" not in text


def test_report_shortens_a_long_list_of_seals():
    page = _sealed(*(SEAL.replace("V-1/", f"V-{n}/") for n in range(1, 9)), after=UNDER_503)
    [(_, text)] = _items(page)
    assert "V-5/2000" in text and "V-6/2000" not in text and "a ďalšie (počet: 3)" in text


def _replaced(extract: str, date: str | None = DATE) -> str:
    """Text of the item for a preview that replaced the extract."""
    preview, old = parse_page(_at(PREVIEW, NEWER).encode()), parse_page(extract.encode())
    old["hlavicka"]["Údaje platné k"] = date
    preview[OLDER] = older_extract(preview, [old])
    [item] = sprava.seals(E503, [(preview, {}, 0.0)], None)
    assert item["stav"] == sprava.UNKNOWN and item["stav_kod"] == "unknown" and "navod" in item
    assert item["text"].startswith("LV 1926 je importovaný len ako náhľad, z neho sa plomba nečíta.")
    assert "FIKTÍVNY" not in item["text"]
    return item["text"]


def test_report_mentions_the_seal_of_the_older_extract():
    two = _sealed(SEAL, after=UNDER_503, page=_sealed(SEAL.replace("V-1", "Z-3")))
    assert (" Starší výpis k 6.10.2026 mal plombu: V-1/2000 (táto parcela), pri iných parcelách (počet: 1). "
            "Stiahni výpis") in _replaced(two)
    assert "Z-3" not in _replaced(two)
    text = _replaced(_sealed(SEAL, UNREAD, after=OWNER_CELL), date=None)
    assert ("Starší výpis k neuvedenému dátumu mal plombu: V-1/2000 (vlastník č. 1) a spomínal ju v neprečítaných "
            "riadkoch (počet: 1).") in text
    assert "Starší výpis k 6.10.2026 spomínal plombu v neprečítaných riadkoch (počet: 1)." in _replaced(_sealed(UNREAD))
    assert "Starší výpis" not in _replaced(HTML)


def test_report_does_not_copy_an_unread_row():
    [(state, text)] = _items(_sealed(UNREAD, after=OWNER_CELL))
    assert state == sprava.UNKNOWN and "(počet: 1)" in text and "FIKTÍVNY" not in text
    assert [state for state, _ in _items(_sealed(SEAL, UNREAD, after=OWNER_CELL))] == [sprava.FOUND, sprava.UNKNOWN]


@pytest.mark.anyio
@pytest.mark.parametrize("page, state, part", [
    (None, sprava.UNKNOWN, "nie je importovaný"), (PREVIEW, sprava.UNKNOWN, "len ako náhľad"),
    (HTML, NOT_FOUND, "sa plomba nenašla"), (_sealed(SEAL, after=UNDER_503), sprava.FOUND, "V-1/2000 (táto parcela)")],
    ids=["no import", "preview", "not found", "found"])
async def test_report_shows_the_seal_without_a_new_request(tmp_path, page, state, part):
    calls: list[str] = []
    s, real = _server(tmp_path, calls)
    if page:
        s.app_state.osoby.put(IMPORT, LV_VER, "871541|1926", {"zdroj": "x", "subory": ["x"], "lv": parse_page(page.encode())})
    for form in ("html", "markdown"):
        out = await _report(s, real, {"ku": "871541", "cislo": "E 503", "format": form})
        [item] = [i for i in out["data"]["zistene_obmedzenia"] if i["tema"] == "Plomba"]
        assert item["stav"] == state and part in item["text"]
        written = open(out["data"]["subor"], encoding="utf-8").read()
        assert item["text"] in written
        assert (f"<td>Plomba</td><td>{state}</td>" if form == "html" else f"| Plomba | {state} |") in written
        assert ("Plomba" in out["data"]["nezistene"]) == ("navod" in item) == (state == sprava.UNKNOWN)
        assert any(z["id"] == IMPORT for z in out["zdroje"]) == bool(page)
    assert set(calls) == {"kataster_parcela", "kataster_vrstvy", "kataster_mapa"}
