"""Offline regressions for incomplete LV documents (parts of PR #8)."""

import json
import re

import pytest

from kataster_mcp.lv import IMPORT, LV_VER, parse_page
from kataster_mcp.parsers import lv_pdf
from kataster_mcp.parsers.lv import parse_rows
from kataster_mcp.parsers.nahlad import parse_nahlad
from test_core import FIX, _call, unread_building
from test_osoba import _offline


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize("tail", [[], [["ČASŤ C: ŤARCHY"]]])
def test_extract_missing_or_empty_c_is_unknown(tail):
    parsed = parse_rows([["VÝPIS Z LISTU VLASTNÍCTVA č. 1"], *tail])
    assert parsed["tarchy"] == "unknown"


def test_extract_explicit_negative_c_is_none():
    parsed = parse_rows([["VÝPIS Z LISTU VLASTNÍCTVA č. 1"], ["ČASŤ C: ŤARCHY"], ["Bez tiarch."]])
    assert parsed["tarchy"] == "none"
    assert parsed["uplnost"]["cast_a"] == "missing"
    assert parsed["uplnost"]["cast_c"] == "read"
    assert parsed["uplnost"]["rozsah"] == "unverified"


def test_partial_extract_by_heading():
    parsed = parse_rows([["ČIASTOČNÝ VÝPIS Z LISTU VLASTNÍCTVA č. 1"], ["ČASŤ A: MAJETKOVÁ PODSTATA"],
                         ["ČASŤ B: VLASTNÍCI"], ["ČASŤ C: ŤARCHY"], ["Bez tiarch."]])
    assert parsed["uplnost"]["rozsah"] == "partial"
    assert parsed["uplnost"]["cast_a"] == "unread"


def test_word_partial_outside_heading_does_not_count():
    parsed = parse_rows([["VÝPIS Z LISTU VLASTNÍCTVA č. 1"], ["ČASŤ C: ŤARCHY"],
                         ["Vecné bremeno podľa čiastočný výpis zo zmluvy"]])
    assert parsed["uplnost"]["rozsah"] == "unverified"


def test_preview_without_c_section_is_unknown():
    parsed = parse_nahlad("<p>Náhľad listu vlastníctva č. 1</p>")
    assert parsed["tarchy"] == "unknown"
    assert parsed["uplnost"]["cast_c"] == "missing"
    assert "tarchy_poznamka" not in parsed


def test_preview_empty_c_table_is_none_per_preview():
    parsed = parse_nahlad('<p>Náhľad listu vlastníctva č. 1</p><div class="cast-c"><table></table></div>')
    assert parsed["tarchy"] == "none"
    assert "preview" in parsed["tarchy_poznamka"]


def test_preview_c_rows_are_encumbrances():
    page = ('<p>Náhľad listu vlastníctva č. 1</p><div class="cast-c"><table>'
            "<tr><td>1</td><td>Vecné bremeno</td></tr></table></div>")
    assert parse_nahlad(page)["tarchy"] == "see cast_c"


def test_preview_fixture_keeps_none_with_note():
    parsed = parse_nahlad((FIX / "lv_nahlad_anon.html").read_text(encoding="utf-8"))
    assert parsed["tarchy"] == "none" and parsed["tarchy_poznamka"]
    assert parsed["uplnost"]["cast_c"] == "unread"


@pytest.mark.anyio
async def test_import_warns_on_missing_c(tmp_path):
    original = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8")
    out = await _call(_offline(tmp_path), "kataster_lv_import", {"html": original[: original.index("ČASŤ C:")]})
    assert out["data"]["tarchy"] == "unknown"
    assert any("part C" in w for w in out["varovania"])


KEY = "871541|1926"


def _vypis() -> str:
    return (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8")


def _without_second_owner(page: str) -> str:
    head, body = page.split("ČASŤ B:", 1)
    body, count = re.subn(r"<tr>\s*<td[^>]*>2</td>.*?</tr>", "", body, flags=re.S)
    assert count == 1
    return head + "ČASŤ B:" + body


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["older", "undated", "partial", "missing_c", "fewer_parcels", "fewer_owners"])
async def test_reimport_keeps_better_stored_lv(tmp_path, change):
    server = _offline(tmp_path)
    original = _vypis()
    await _call(server, "kataster_lv_import", {"html": original})
    before = server.app_state.osoby.get(IMPORT, LV_VER, KEY, None)
    candidate = {
        "older": lambda t: t.replace("6.10.2026 18:00:00", "6.10.2025 18:00:00"),
        "undated": lambda t: t.replace("6.10.2026 18:00:00", ""),
        "partial": lambda t: t.replace("VÝPIS Z LISTU", "ČIASTOČNÝ VÝPIS Z LISTU"),
        "missing_c": lambda t: t[: t.index("ČASŤ C:")],
        "fewer_parcels": lambda t: t.replace(">503<", ">nečitateľné<"),
        "fewer_owners": _without_second_owner,
    }[change](original)
    assert candidate != original
    out = await _call(server, "kataster_lv_import", {"html": candidate})
    assert server.app_state.osoby.get(IMPORT, LV_VER, KEY, None) == before
    assert out["data"]["ulozenie"]["stav"] == "preserved_existing"
    assert any("not stored" in w for w in out["varovania"])


@pytest.mark.anyio
async def test_newer_lv_replaces_even_with_fewer_owners(tmp_path):
    server = _offline(tmp_path)
    original = _vypis()
    await _call(server, "kataster_lv_import", {"html": original})
    newer = _without_second_owner(original.replace("6.10.2026 18:00:00", "7.10.2026 18:00:00"))
    out = await _call(server, "kataster_lv_import", {"html": newer})
    stored = server.app_state.osoby.get(IMPORT, LV_VER, KEY, None)[0]["lv"]
    assert stored["hlavicka"]["Údaje platné k"] == "7.10.2026 18:00:00"
    assert out["data"]["ulozenie"]["stav"] == "stored"
    assert any("1 vlastnici" in w for w in out["varovania"])
    assert out["zdroje"][0]["cas"]


@pytest.mark.anyio
async def test_older_file_after_newer_in_one_batch(tmp_path):
    server = _offline(tmp_path)
    original = _vypis()
    older, newer = tmp_path / "a_older.html", tmp_path / "b_newer.html"
    older.write_text(original.replace("6.10.2026 18:00:00", "6.10.2025 18:00:00"), encoding="utf-8")
    newer.write_text(original, encoding="utf-8")
    await _call(server, "kataster_lv_import", {"paths": [str(newer), str(older)]})
    stored = server.app_state.osoby.get(IMPORT, LV_VER, KEY, None)[0]
    assert stored["lv"]["hlavicka"]["Údaje platné k"] == "6.10.2026 18:00:00"
    assert stored["zdroj"] == str(newer)


@pytest.mark.anyio
async def test_batch_source_points_to_selected_document(tmp_path):
    server = _offline(tmp_path)
    preview, extract = str(FIX / "lv_nahlad_anon.html"), str(FIX / "lv_vypis_anon.html")
    await _call(server, "kataster_lv_import", {"paths": [preview, extract]})
    stored = server.app_state.osoby.get(IMPORT, LV_VER, KEY, None)[0]
    assert stored["lv"]["zdroj_typ"] == "vypis_lv_html"
    assert stored["zdroj"] == extract


SKIPPED = "cast_a_neprecitane_riadky"
ODD = ["507a", "507/1/2", "1-507", "507 časť", "x", ""]  # none of them is in the form 123 or 123/4


def _page(name: str, number: str, instead: str) -> dict:
    """Fixture page with one parcel number of part A replaced."""
    page = (FIX / name).read_text(encoding="utf-8")
    start = page.index("Parcelné číslo")
    assert f">{number}<" in page[start:]
    return parse_page((page[:start] + page[start:].replace(f">{number}<", f">{instead}<", 1)).encode())


def _runs(number: str, instead: str, name: str = "lv_pdf_runs_lv1926_anon.json") -> dict:
    """PDF runs with one parcel number replaced; an empty text has no run in a PDF."""
    runs = json.loads((FIX / name).read_text(encoding="utf-8"))
    table = next(k for k, r in enumerate(runs) if r["t"] == "Parcelné číslo")  # 503 is also the district code above it
    i = next(k for k, r in enumerate(runs) if k > table and r["t"] == number)
    changed = [*runs[:i], *([{**runs[i], "t": instead}] if instead else []), *runs[i + 1:]]
    return lv_pdf.parse_runs(changed)


@pytest.mark.parametrize("odd", ODD)
@pytest.mark.parametrize("read", [
    lambda odd: _page("lv_vypis_anon.html", "507", odd), lambda odd: _page("lv_nahlad_anon.html", "507", odd),
    lambda odd: _runs("507", odd)], ids=["html", "preview", "pdf"])
def test_row_with_an_odd_parcel_number_is_counted_not_dropped_silently(read, odd):
    d = read(odd)
    assert len(d["cast_a"]) == 25 and "507" not in {r["cislo"] for r in d["cast_a"]}
    assert d["uplnost"][SKIPPED] == 1 and d["uplnost"]["cast_a"] == "read"
    if len(odd) > 1:
        assert odd not in json.dumps(d, ensure_ascii=False)  # only the count, not the text


@pytest.mark.parametrize("name", ["lv_pdf_runs_anon.json", "lv_pdf_runs_lv1926_anon.json"])
def test_odd_number_in_the_first_row_of_a_pdf_table_does_not_spoil_the_header(name):
    d, whole = _runs("503", "503a", name), _runs("503", "503", name)
    assert d["uplnost"][SKIPPED] == 1 and whole["uplnost"][SKIPPED] == 0
    assert d["cast_a"] == whole["cast_a"][1:]


@pytest.mark.parametrize("name", ["lv_vypis_anon.html", "lv_vypis_byty_anon.html", "lv_nahlad_anon.html",
                                  "lv_nahlad_byty_anon.html", "lv_nahlad_stavba_anon.html",
                                  "lv_vypis_anon_generated.pdf"])
def test_readable_documents_have_no_unread_rows(name):
    assert parse_page((FIX / name).read_bytes())["uplnost"][SKIPPED] == 0


@pytest.mark.anyio
async def test_import_reports_unread_rows_without_their_text(tmp_path):
    page = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8").replace(">507<", ">507/1/2<", 1)
    f = tmp_path / "lv.html"
    f.write_text(page, encoding="utf-8")
    s = _offline(tmp_path)
    one = await _call(s, "kataster_lv_import", {"path": str(f)})
    many = await _call(s, "kataster_lv_import", {"paths": [str(f)]})
    assert one["data"]["uplnost"][SKIPPED] == 1 and many["data"]["lv"][0]["uplnost"][SKIPPED] == 1
    for out in (one, many):
        assert any("1 row(s) of part A were not read" in w for w in out["varovania"])
        assert "507/1/2" not in str(out)


COUNTS = "parcely_podla_hlavicky"


def _count_runs(text: str) -> dict:
    runs = json.loads((FIX / "lv_pdf_runs_lv1926_anon.json").read_text(encoding="utf-8"))
    assert sum(r["t"] == "Počet parciel: 26" for r in runs) == 1
    return lv_pdf.parse_runs([{**r, "t": text} if r["t"] == "Počet parciel: 26" else r for r in runs])


def _count_page(name: str, text: str) -> dict:
    page = (FIX / name).read_text(encoding="utf-8")
    assert page.count("Počet parciel: 26") == 1
    return parse_page(page.replace("Počet parciel: 26", text).encode())


@pytest.mark.parametrize("text, told, state", [
    ("Počet parciel: 26", 26, "match"), ("Počet parciel: 27", 27, "mismatch"), ("Počet parciel: 1 026", 1026, "mismatch"),
    ("Počet parciel:", None, "unknown"), ("Počet parciel: dvadsať", None, "unknown"), ("Spolu 26", None, "unknown")])
@pytest.mark.parametrize("read", [
    lambda t: _count_page("lv_vypis_anon.html", t), lambda t: _count_page("lv_nahlad_anon.html", t), _count_runs],
    ids=["html", "preview", "pdf"])
def test_stated_number_of_parcels_against_the_rows_read(read, text, told, state):
    d = read(text)
    assert d["uplnost"][COUNTS] == {"E": {"uvedene": told, "precitane": 26, "stav": state}}
    assert d["uplnost"]["rozsah"] == "unverified"  # a match never makes the document complete


def test_stated_number_reveals_a_row_lost_for_any_reason():
    page = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8")
    row = next(r for r in re.findall(r"<tr[^>]*>(?:(?!</tr>).)*</tr>", page, re.S) if ">507<" in r)
    d = parse_page(page.replace(row, "").encode())
    assert d["uplnost"][SKIPPED] == 0  # nothing left to count, only the heading tells
    assert d["uplnost"][COUNTS]["E"] == {"uvedene": 26, "precitane": 25, "stav": "mismatch"}


def test_registers_are_counted_apart_and_two_different_numbers_are_unknown():
    head = ["Parcelné číslo", "Výmera v m²"]
    rows = [["VÝPIS Z LISTU VLASTNÍCTVA č. 1"], ["ČASŤ A: MAJETKOVÁ PODSTATA"],
            ["", 'Parcely registra „C" evidované', "Počet parciel: 1"], head, ["1", "10"],
            ["", 'Parcely registra „E" evidované', "Počet parciel: 3"], head, ["2", "20"], ["3", "30"]]
    counts = parse_rows(rows)["uplnost"][COUNTS]
    assert (counts["C"]["stav"], counts["E"]["stav"]) == ("match", "mismatch")
    again = parse_rows([*rows, ["", 'Parcely registra „E" evidované', "Počet parciel: 2"]])["uplnost"][COUNTS]
    assert again["E"] == {"uvedene": None, "precitane": 2, "stav": "unknown"}
    assert parse_rows(rows[:2])["uplnost"][COUNTS] == {}


@pytest.mark.anyio
@pytest.mark.parametrize("name", ["lv_vypis_anon.html", "lv_nahlad_anon.html"])
async def test_import_warns_only_when_the_stated_number_differs(tmp_path, name):
    page = (FIX / name).read_text(encoding="utf-8")
    s = _offline(tmp_path)
    for told, warned in ((26, False), (30, True)):
        out = await _call(s, "kataster_lv_import", {"html": page.replace("Počet parciel: 26", f"Počet parciel: {told}")})
        assert any("states 30 parcel(s) of register E, 26 read" in w for w in out["varovania"]) is warned


BUILDINGS = "stavby_neprecitane_riadky"
ODD_UNDER = ["1/1, 1/2", "1/1\n1/2", "1-1", ""]  # several parcels in one cell, or another form


def _more_buildings_page(name: str, instead: str) -> dict:
    page = (FIX / name).read_text(encoding="utf-8")
    parcel = parse_page(page.encode())["stavby"][0]["parcela"]
    return parse_page(unread_building(page, parcel, instead.replace("\n", "<br>")).encode())


def _more_buildings_runs(instead: str) -> dict:
    runs = json.loads((FIX / "lv_pdf_runs_byty_anon.json").read_text(encoding="utf-8"))
    note = next(i for i, r in enumerate(runs) if r["t"].startswith("Právny vzťah k pozemku"))
    row = [i for i, r in enumerate(runs) if r["p"] == runs[note]["p"] and r["y"] == 575.0]
    assert [runs[i]["t"] for i in row][:2] == ["1183", "390/30"] and row[-1] == note - 1
    extra = [{**runs[i], "y": 552.0} for i in row]
    extra[1]["t"] = " ".join(instead.split())  # one run; an empty cell has none
    text = re.sub(r"č\. \d+\.$", "č. 9999.", runs[note]["t"])
    assert text != runs[note]["t"]
    extra = [r for r in extra if r["t"]] + [{**runs[note], "y": 547.0, "t": text}]
    return lv_pdf.parse_runs([*runs[: note + 1], *extra, *runs[note + 1:]])


@pytest.mark.parametrize("instead", ODD_UNDER)
@pytest.mark.parametrize("read, name", [
    (_more_buildings_page, "lv_vypis_byty_anon.html"), (_more_buildings_page, "lv_nahlad_byty_anon.html"),
    (_more_buildings_page, "lv_nahlad_stavba_anon.html"), (None, "lv_pdf_runs_byty_anon.json")],
    ids=["html", "preview", "preview house", "pdf"])
def test_unread_building_is_counted_and_its_land_lv_is_not_given_to_the_one_above(read, name, instead):
    if read:
        d, plain = read(name, instead), parse_page((FIX / name).read_bytes())
    else:
        d, plain = _more_buildings_runs(instead), lv_pdf.parse_runs(json.loads((FIX / name).read_text(encoding="utf-8")))
    assert plain["uplnost"][BUILDINGS] == 0 and plain["stavby"][0]["lv_pozemku"] != "9999"
    assert d["uplnost"][BUILDINGS] == 1 and d["uplnost"][SKIPPED] == 0
    note = plain["stavby"][0].pop("ine_udaje", None)  # in an extract it now stands below the building that was not read
    assert d["stavby"] == plain["stavby"]  # the readable building keeps its own land LV
    assert d["uplnost"].get("nezaradene_riadky") == (1 if note else None)
    assert "9999" not in json.dumps(d["stavby"]) and "stavby_neprecitane" not in d


def test_building_after_an_unread_one_gets_its_own_land_lv():
    def note(lv: int) -> list[str]:
        return ["", f"Právny vzťah k pozemku pod stavbou je evidovaný na liste vlastníctva č. {lv}."]

    d = parse_rows([["VÝPIS Z LISTU VLASTNÍCTVA č. 1"], ["ČASŤ A: MAJETKOVÁ PODSTATA"], ["Stavby"],
                    ["Súpisné číslo", "Na pozemku parcelné číslo", "Druh stavby"],
                    ["1", "1/1, 1/2", "10"], note(11), ["2", "2/2", "10"], note(22), ["3", "x", "10"], note(33)])
    assert [(b["supisne_cislo"], b["lv_pozemku"]) for b in d["stavby"]] == [("2", "22")]
    assert d["uplnost"][BUILDINGS] == 2


STATED = "stavby_podla_hlavicky"
WITH_BUILDING = ["lv_vypis_byty_anon.html", "lv_nahlad_byty_anon.html", "lv_nahlad_stavba_anon.html",
                 "lv_pdf_runs_byty_anon.json"]


def _stating(name: str, text: str) -> dict:
    """The LV of a fixture with one building and another text in place of its 'Počet stavieb: 1'."""
    raw = (FIX / name).read_text(encoding="utf-8")
    assert raw.count("Počet stavieb: 1") == 1
    raw = raw.replace("Počet stavieb: 1", text)
    return lv_pdf.parse_runs(json.loads(raw)) if name.endswith(".json") else parse_page(raw.encode())


@pytest.mark.parametrize("text, told, state", [
    ("Počet stavieb: 1", 1, "match"), ("Počet stavieb: 3", 3, "mismatch"), ("Počet stavieb: 1 001", 1001, "mismatch"),
    ("Počet stavieb:", None, "unknown"), ("Počet stavieb: jedna", None, "unknown")])
@pytest.mark.parametrize("name", WITH_BUILDING)
def test_stated_number_of_buildings_against_the_rows_read(name, text, told, state):
    d = _stating(name, text)
    assert d["uplnost"][STATED] == {"uvedene": told, "precitane": 1, "stav": state}
    assert d["uplnost"]["rozsah"] == _stating(name, "Počet stavieb: 1")["uplnost"]["rozsah"]  # proves nothing more


@pytest.mark.parametrize("name", WITH_BUILDING)
def test_number_of_buildings_not_given_is_none(name):
    assert _stating(name, "")["uplnost"][STATED] is None


@pytest.mark.parametrize("name", ["lv_vypis_anon.html", "lv_nahlad_anon.html"])
def test_lv_without_buildings_states_no_number_of_them(name):
    assert parse_page((FIX / name).read_bytes())["uplnost"][STATED] is None


def test_two_different_numbers_of_buildings_are_unknown():
    rows = [["VÝPIS Z LISTU VLASTNÍCTVA č. 1"], ["ČASŤ A: MAJETKOVÁ PODSTATA"], ["", "Stavby", "Počet stavieb: 1"],
            ["Súpisné číslo", "Na pozemku parcelné číslo"], ["1", "1/1"]]
    assert parse_rows(rows)["uplnost"][STATED]["stav"] == "match"
    again = parse_rows([*rows, ["", "Stavby", "Počet stavieb: 2"]])["uplnost"][STATED]
    assert again == {"uvedene": None, "precitane": 1, "stav": "unknown"}


@pytest.mark.parametrize("heading", [["", "Stavby", "Počet stavieb: 1"], ["Stavby", "Počet stavieb: 1"]], ids=["html", "pdf"])
@pytest.mark.parametrize("first, read", [("Súpisné číslo", 1), ("Číslo stavby", 0)])
def test_buildings_after_parcels_are_never_taken_for_parcels(heading, first, read):
    d = parse_rows([["VÝPIS Z LISTU VLASTNÍCTVA č. 1"], ["ČASŤ A: MAJETKOVÁ PODSTATA"],
                    ["", 'Parcely registra „C" evidované', "Počet parciel: 1"], ["Parcelné číslo", "Výmera v m²", "Druh pozemku"],
                    ["5/1", "10", "x"], heading, [first, "Na pozemku parcelné číslo", "Druh stavby"], ["45", "5/1", "10"]])
    assert [p["cislo"] for p in d["cast_a"]] == ["5/1"] and d["uplnost"][SKIPPED] == 0
    assert len(d["stavby"]) == read and d["uplnost"][STATED]["precitane"] == read
