"""Encumbrances (ťarchy) in the parcel report: the drawn line of the cadastral map joined with part C of an imported LV.
Every entry, company and proceeding is invented; the extracts are the anonymised fixtures with part C replaced."""

import json

import pytest

from kataster_mcp import sprava
from kataster_mcp.lv import IMPORT, LV_VER, parse_page, part_c_state
from test_plomba import HTML, PREVIEW, SEAL
from test_sprava import FIXT, PARCEL, _report, _server

NO_C = '<p class="black10" style="text-align: left;margin-bottom: 10px;">  Bez tiarch.</p>'
EMPTY_TABLE = "<tbody></tbody></table>\n\t\t\t\t\t\t\t\t</ul>"
ENTRY = "Vecné bremeno TEST-9/2000 v prospech FIKTÍVNA FIRMA s.r.o."
TODAY = ("V katastrálnej mape nie je zakreslená ťarcha; nezakreslené ťarchy (napr. záložné právo) ukazuje len LV, časť C.")
MAP, WITH_LV = "katastrálna mapa (neoficiálny odhad)", "kat. mapa (neoficiálny odhad)"
CLEAR, DRAWN = {"zakreslena_tarcha": False}, {"zakreslena_tarcha": True}
DOWN = {"chyba": {"typ": "unavailable", "sprava": "KN WMS (kataster.skgeodesy.sk) did not answer."}}
NOT_DRAWN, IS_DRAWN = "V mape nie je zakreslená ťarcha.", "V mape je zakreslená ťarcha cez parcelu."


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _with_c(*lines: str) -> str:
    assert HTML.count(NO_C) == 1
    return HTML.replace(NO_C, "".join(f"<p>{t}</p>" for t in lines))


def _preview_with(*lines: str) -> str:
    assert PREVIEW.count(EMPTY_TABLE) == 1
    rows = "".join(f"<tr><td>FIKTÍVNY</td><td>{t}</td></tr>" for t in lines)
    return PREVIEW.replace(EMPTY_TABLE, EMPTY_TABLE.replace("<tbody>", "<tbody>" + rows))


def _docs(*pages: str) -> list[tuple[dict, dict, float]]:
    return [(parse_page(p.encode()), {}, 0.0) for p in pages]


def _item(layer: dict | None, *pages: str, lv_no: str | None = None) -> tuple[str, str, str]:
    item = sprava.encumbrances(layer, _docs(*pages), lv_no)
    said = json.dumps(item, ensure_ascii=False)
    assert item["tema"] == "Ťarchy" and "TEST-9" not in said and "FIKTÍVN" not in said and "V-1/" not in said
    return item["stav"], item["text"], item["zdroj"]


# --- part C of the LV

@pytest.mark.parametrize("page, state", [
    (HTML, "none"), (_with_c(ENTRY), "see cast_c"), (_with_c(), "unknown"), (_with_c("Bez zápisu."), "unknown"),
    (_with_c(SEAL, "Bez tiarch."), "none"), (_with_c("Plomba FIKTÍVNY text", "Bez tiarch"), "none"), (_with_c(SEAL), "unknown"),
    (_with_c(SEAL, ENTRY), "see cast_c"), (_with_c("Bez tiarch.", ENTRY), "see cast_c"),
    (_with_c(f"{ENTRY} Plomba je len slovo v zápise."), "see cast_c"),
    (PREVIEW, "none"), (_preview_with(ENTRY), "see cast_c"), (PREVIEW.replace('class="cast-c"', 'class="cast-x"'), "unknown")],
    ids=["none", "entry", "empty", "other wording", "seal and none", "unread seal and none", "only a seal", "seal and entry",
         "none and entry", "seal inside an entry", "preview none", "preview entry", "preview without part C"])
def test_state_of_part_c(page, state):
    assert part_c_state(parse_page(page.encode())) == state


def test_state_of_an_lv_without_the_field():
    assert part_c_state({}) == "unknown"


# --- the item

def test_without_an_import_the_item_is_as_before():
    assert _item(CLEAR) == (sprava.NONE, TODAY, MAP)
    assert _item(DRAWN) == (sprava.FOUND, "V katastrálnej mape je zakreslená ťarcha cez parcelu; obsah je len na LV "
                                          "(časť C).", MAP)
    assert sprava.encumbrances(DOWN) == {
        "tema": "Ťarchy", "stav": sprava.UNKNOWN, "zdroj": MAP, "chyba": DOWN["chyba"]["sprava"],
        "text": "Zdroj neodpovedal (kataster.skgeodesy.sk), pravdepodobne výpadok u poskytovateľa."}
    assert sprava.encumbrances(None)["stav"] == sprava.UNKNOWN


def test_extract_with_entries_is_found_even_when_nothing_is_drawn():
    text = "Výpis LV 1926 k 6.10.2026 má v časti C zápisy; môžu patriť aj iným parcelám alebo vlastníkom. "
    assert _item(CLEAR, _with_c(ENTRY)) == (sprava.FOUND, text + NOT_DRAWN, f"LV 1926; {WITH_LV}")
    assert _item(DRAWN, _with_c(ENTRY)) == (
        sprava.FOUND, text + IS_DRAWN, f"LV 1926; {WITH_LV}")


def test_extract_that_says_none():
    said = "Výpis LV 1926 k 6.10.2026 uvádza „Bez tiarch.“ "
    assert _item(CLEAR, HTML)[:2] == (sprava.NONE, said + NOT_DRAWN)
    assert _item(DRAWN, HTML)[:2] == (sprava.FOUND, said + IS_DRAWN)


@pytest.mark.parametrize("page, part", [
    (PREVIEW, "Náhľad LV 1926 k 6.10.2026 nemá v časti C zápis; výslovne „Bez tiarch.“ uvádza len výpis."),
    (_with_c(), "Výpis LV 1926 k 6.10.2026 stav tiarch neukázal (časť C chýba alebo je nejasná)."),
    (_with_c(SEAL), "Výpis LV 1926 k 6.10.2026 stav tiarch neukázal (časť C chýba alebo je nejasná).")],
    ids=["preview", "empty part C", "only a seal"])
def test_unclear_part_c_claims_no_more_than_the_map(page, part):
    state, text, _ = _item(CLEAR, page)
    assert state == _item(CLEAR)[0] and text == f"{part} {NOT_DRAWN}"
    assert "uvádza „Bez tiarch.“" not in text
    assert _item(DRAWN, page)[0] == sprava.FOUND


def test_preview_with_entries():
    state, text, _ = _item(CLEAR, _preview_with(ENTRY))
    assert state == sprava.FOUND and text.startswith("Náhľad LV 1926 k 6.10.2026 má v časti C zápisy;")


def test_failed_map_is_told_and_is_never_no_record():
    for page, state in ((_with_c(ENTRY), sprava.FOUND), (HTML, sprava.UNKNOWN), (PREVIEW, sprava.UNKNOWN), (_with_c(), sprava.UNKNOWN)):
        item = sprava.encumbrances(DOWN, _docs(page))
        assert item["stav"] == state and item["chyba"] == DOWN["chyba"]["sprava"]
        assert item["text"].startswith(("Výpis LV 1926", "Náhľad LV 1926"))
        assert item["text"].endswith(" Mapa: Zdroj neodpovedal.")
    assert _item(None, HTML)[:2] == (sprava.UNKNOWN, "Výpis LV 1926 k 6.10.2026 uvádza „Bez tiarch.“ Mapa: Vrstva nebola "
                                                     "dostupná.")


def test_partial_extract_is_named():
    [doc] = _docs(HTML)
    doc[0]["uplnost"]["rozsah"] = "partial"
    assert sprava.encumbrances(CLEAR, [doc])["text"].startswith("Čiastočný výpis LV 1926 k 6.10.2026 uvádza „Bez tiarch.“")


def test_extract_without_a_date():
    [doc] = _docs(HTML)
    del doc[0]["hlavicka"]["Údaje platné k"]
    assert sprava.encumbrances(CLEAR, [doc])["text"].startswith("Výpis LV 1926 k neuvedenému dátumu uvádza")


def test_import_of_another_lv_is_not_used():
    """The owners say the parcel is on another LV: it may have moved since the import."""
    assert _item(CLEAR, _with_c(ENTRY), lv_no="2000") == (sprava.NONE, TODAY, MAP)
    state, text, src = _item(CLEAR, _with_c(ENTRY), HTML.replace("1926", "2000"), lv_no="2000")
    assert state == sprava.NONE and text.startswith("Výpis LV 2000 k 6.10.2026 uvádza") and "1926" not in text + src


def test_two_imported_lvs_stay_in_one_item():
    state, text, src = _item(CLEAR, HTML, _with_c(ENTRY).replace("1926", "2000"))
    assert state == sprava.FOUND and src == f"LV 1926, LV 2000; {WITH_LV}"
    assert "Výpis LV 1926 k 6.10.2026 uvádza „Bez tiarch.“ Výpis LV 2000 k 6.10.2026 má v časti C" in text


# --- the whole report

@pytest.mark.anyio
@pytest.mark.parametrize("page, state, part", [
    (None, sprava.NONE, TODAY), (HTML, sprava.NONE, "Výpis LV 1926 k 6.10.2026 uvádza „Bez tiarch.“"),
    (_with_c(ENTRY), sprava.FOUND, "Výpis LV 1926 k 6.10.2026 má v časti C zápisy"),
    (PREVIEW, sprava.NONE, "nemá v časti C zápis")], ids=["no import", "none", "entry", "preview"])
async def test_report_joins_the_lv_in_the_same_row(tmp_path, page, state, part):
    calls: list[str] = []
    s, real = _server(tmp_path, calls)
    if page:
        s.app_state.osoby.put(IMPORT, LV_VER, "871541|1926", {"zdroj": "x", "subory": ["x"], "lv": parse_page(page.encode())})
    for form in ("html", "markdown"):
        out = await _report(s, real, {"ku": "871541", "cislo": "E 503", "format": form})
        items = out["data"]["zistene_obmedzenia"]
        [item] = [i for i in items if i["tema"] == "Ťarchy"]
        assert item["stav"] == state and part in item["text"] and set(item) == {"tema", "stav", "text", "zdroj"}
        assert [i["tema"] for i in items if i["tema"] != "Plomba"] == [i["tema"] for i in sprava.constraints(FIXT["vrstvy"])]
        written = open(out["data"]["subor"], encoding="utf-8").read()
        assert item["text"] in written and "TEST-9" not in written and "FIKTÍVN" not in written
        assert (f"<td>Ťarchy</td><td>{state}</td>" if form == "html" else f"| Ťarchy | {state} |") in written
    assert set(calls) == {"kataster_parcela", "kataster_vrstvy", "kataster_mapa"}


@pytest.mark.anyio
async def test_report_ignores_an_lv_that_does_not_list_the_parcel(tmp_path):
    """A partial extract says nothing about a parcel it does not have."""
    s, real = _server(tmp_path, [])
    lv = parse_page(_with_c(ENTRY).encode())
    lv["uplnost"]["rozsah"] = "partial"
    lv["cast_a"] = [r for r in lv["cast_a"] if (r["register"], r["cislo"]) != ("E", PARCEL["cislo"])]
    s.app_state.osoby.put(IMPORT, LV_VER, "871541|1926", {"zdroj": "x", "subory": ["x"], "lv": lv})
    out = await _report(s, real, {"ku": "871541", "cislo": "E 503"})
    [item] = [i for i in out["data"]["zistene_obmedzenia"] if i["tema"] == "Ťarchy"]
    assert (item["stav"], item["text"]) == (sprava.NONE, TODAY)


@pytest.mark.anyio
async def test_report_with_owners_uses_the_lv_they_are_on(tmp_path):
    s, real = _server(tmp_path, [])  # the faked owners are on LV 1926
    s.app_state.osoby.put(IMPORT, LV_VER, "871541|2000", {"zdroj": "x", "subory": ["x"], "lv": parse_page(
        _with_c(ENTRY).replace("1926", "2000").encode())})
    out = await _report(s, real, {"ku": "871541", "cislo": "E 503", "vlastnici": True})
    [item] = [i for i in out["data"]["zistene_obmedzenia"] if i["tema"] == "Ťarchy"]
    assert (item["stav"], item["text"]) == (sprava.NONE, TODAY)
