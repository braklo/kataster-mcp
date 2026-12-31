"""kataster_kontrola_prilohy: annex rows against an imported LV (anonymized fixtures, no network)."""

import copy
import json

import pytest

from kataster_mcp import priloha
from kataster_mcp.lv import IMPORT, LV_VER, parse_page
from kataster_mcp.priloha import AnnexRow, area, compare
from test_core import FIX, _call
from test_osoba import _err, _offline

KU = "871541"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _extract() -> dict:
    return parse_page((FIX / "lv_vypis_anon.html").read_bytes())


def _one(data: dict, **row) -> dict:
    """The only detail of one row, or {} for a match."""
    counts, details, _ = compare([AnnexRow(**{"riadok": 7, **row})], data)
    assert counts["spolu"] == 1 and sum(counts[k] for k in ("zhoda", "rozdiel", "neoverene")) == 1
    if not details:
        assert counts["zhoda"] == 1
        return {}
    assert counts[details[0]["stav"]] == 1
    return details[0]


def test_match_and_different_area():
    d = _extract()
    assert _one(d, register="E", cislo="503", vymera_m2=1286) == {}
    assert _one(d, register="e", cislo=503, vymera_m2="1286") == {}
    assert _one(d, cislo="E 518 / 1", vymera_m2=1563.0) == {}
    assert _one(d, register="E", cislo="503", vymera_m2=1287) == {
        "riadok": 7, "parcela": "E 503", "stav": "rozdiel", "pole": "vymera_m2", "priloha": 1287, "lv": 1286}


def test_whole_number_and_register_are_the_key():
    d = _extract()
    whole = _one(d, register="E", cislo="518", vymera_m2=1563)
    assert whole["stav"] == "rozdiel" and whole["pole"] == "parcela" and whole["dovod"] == priloha.ABSENT
    other = _one(d, register="C", cislo="503", vymera_m2=1286)
    assert (other["stav"], other["parcela"], other["lv"]) == ("rozdiel", "C 503", None)
    assert other["dovod"].startswith(priloha.ABSENT) and "registra E" in other["dovod"]


def _partial(d):
    d["uplnost"]["rozsah"] = "partial"


def _cut(d):
    d["uplnost"]["cast_b"] = "missing"


def _no_a(d):
    d["uplnost"]["cast_a"] = "unread"


def _preview(d):
    d["zdroj_typ"] = "nahlad_lv"


@pytest.mark.parametrize("change, reason", [
    (_partial, priloha.ABSENT_PARTIAL), (_cut, priloha.ABSENT_CUT), (_no_a, priloha.ABSENT_CUT),
    (_preview, priloha.ABSENT_PREVIEW)])
def test_absent_parcel_is_unverified_when_the_document_cannot_tell(change, reason):
    d = _extract()
    change(d)
    out = _one(d, register="C", cislo="12/3", vymera_m2=291)
    assert (out["stav"], out["pole"], out["priloha"], out["dovod"]) == ("neoverene", "parcela", "C 12/3", reason)
    assert _one(d, register="E", cislo="503", vymera_m2=1286) == {}  # a listed parcel is still compared
    assert _one(d, register="C", cislo="503", vymera_m2=1)["stav"] == "neoverene"  # other register: same state


def test_unread_rows_of_part_a_never_prove_absence():
    page = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8")
    d = parse_page(page.replace(">507<", ">507a<", 1).encode())
    out = _one(d, register="E", cislo="507", vymera_m2=4720)
    assert (out["stav"], out["dovod"]) == ("neoverene", priloha.ABSENT_SKIPPED.format(n=1))
    assert _one(d, register="E", cislo="503", vymera_m2=1286) == {}
    assert _one(d, register="E", cislo="503", vymera_m2=1)["stav"] == "rozdiel"  # a listed parcel is compared as usual


def test_all_rows_unread_is_not_called_a_truncated_document():
    d = _extract()
    d["cast_a"] = []
    d["uplnost"].update(cast_a="unread", cast_a_neprecitane_riadky=26)
    assert _one(d, register="E", cislo="503", vymera_m2=1286)["dovod"] == priloha.ABSENT_SKIPPED.format(n=26)


def test_another_stated_number_of_parcels_never_proves_absence():
    page = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8")
    d = parse_page(page.replace("Počet parciel: 26", "Počet parciel: 27").encode())
    out = _one(d, register="E", cislo="9999", vymera_m2=1)
    assert out["stav"] == "neoverene"
    assert out["dovod"] == priloha.ABSENT_COUNT.format(counts="register E: uvedené 27, prečítané 26")
    assert _one(d, register="E", cislo="503", vymera_m2=1286) == {}


def test_unreadable_stated_number_never_proves_absence():
    page = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8")
    d = parse_page(page.replace("Počet parciel: 26", "").encode())
    for register in ("E", "C"):  # one register without the number is enough
        out = _one(d, register=register, cislo="9999", vymera_m2=1)
        assert (out["stav"], out["dovod"]) == ("neoverene", priloha.ABSENT_NO_COUNT.format(regs="E"))
    assert _one(d, register="E", cislo="503", vymera_m2=1286) == {}


def test_register_without_a_heading_is_not_an_unknown_number():
    d = _extract()
    assert set(d["uplnost"]["parcely_podla_hlavicky"]) == {"E"}
    assert _one(d, register="C", cislo="9999", vymera_m2=1)["stav"] == "rozdiel"


def test_matching_number_does_not_lift_the_other_limits():
    d = _extract()
    assert d["uplnost"]["parcely_podla_hlavicky"]["E"]["stav"] == "match"
    preview = parse_page((FIX / "lv_nahlad_anon.html").read_bytes())
    assert preview["uplnost"]["parcely_podla_hlavicky"]["E"]["stav"] == "match"
    assert _one(preview, register="E", cislo="9999", vymera_m2=1)["dovod"] == priloha.ABSENT_PREVIEW
    _partial(d)
    assert _one(d, register="E", cislo="9999", vymera_m2=1)["dovod"] == priloha.ABSENT_PARTIAL


@pytest.mark.parametrize("key", ["cast_a_neprecitane_riadky", "parcely_podla_hlavicky"])
def test_missing_count_is_unknown_not_zero(key):
    d = _extract()
    del d["uplnost"][key]
    out = _one(d, register="E", cislo="9999", vymera_m2=1)
    assert (out["stav"], out["dovod"]) == ("neoverene", priloha.ABSENT_UNKNOWN)


def test_truncated_page_never_proves_absence():
    page = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8")
    d = parse_page(page[:page.index("ČASŤ B")].encode())
    kept = {r["cislo"] for r in d["cast_a"]}
    assert "503" in kept
    assert _one(d, register="E", cislo="9999", vymera_m2=1)["dovod"] == priloha.ABSENT_CUT


@pytest.mark.parametrize("value, expected", [
    (291, 291), (291.0, 291), (" 291 ", 291), (0, 0), (291.5, None), ("291 m²", None), ("", None), (None, None),
    (-1, None), (True, None), (float("nan"), None), (float("inf"), None), ("²", None)])
def test_area(value, expected):
    assert area(value) == expected


def test_missing_area_is_unverified_on_either_side():
    d = _extract()
    out = _one(d, register="E", cislo="503")
    assert (out["stav"], out["pole"], out["priloha"], out["lv"]) == ("neoverene", "vymera_m2", None, 1286)
    d["cast_a"][0]["vymera_m2"] = "1 286"
    out = _one(d, register="E", cislo="503", vymera_m2=1286)
    assert (out["stav"], out["priloha"], out["lv"]) == ("neoverene", 1286, None)


@pytest.mark.parametrize("row", [
    {"register": "E", "cislo": "Vzorová Jana 503"}, {"register": "X", "cislo": "503"}, {"register": "C", "cislo": "E 503"},
    {"register": "E"}, {"cislo": "503"}, {}])
def test_unreadable_row_does_not_fail_the_call_and_is_not_repeated(row):
    counts, details, _ = compare([AnnexRow(riadok=1, vymera_m2=1286, **row),
                                  AnnexRow(riadok=2, register="E", cislo="503", vymera_m2=1286)], _extract())
    assert counts == {"zhoda": 1, "rozdiel": 0, "neoverene": 1, "spolu": 2}
    assert details[0]["riadok"] == 1 and details[0]["dovod"] and "parcela" not in details[0]
    assert "Vzorov" not in json.dumps(details, ensure_ascii=False)


def _merged(units: list[str], legend: dict | None = None) -> dict:
    """E 503 once per original k.ú., areas 1286, 1287, ..."""
    d = _extract()
    first = d["cast_a"][0]
    d["cast_a"][:1] = [{**first, "povodne_ku": u, "vymera_m2": 1286 + i} for i, u in enumerate(units)]
    if legend:
        d["legenda"]["povodne_ku"] = legend
    return d


def test_same_number_twice_needs_the_original_unit():
    d = _merged(["Horná Ves", "Dolná Ves"])
    out = _one(d, register="E", cislo="503", vymera_m2=1286)
    assert (out["stav"], out["pole"]) == ("neoverene", "povodne_ku")
    assert "Dolná Ves, Horná Ves" in out["dovod"]
    assert _one(d, register="E", cislo="503", vymera_m2=1287, povodne_ku="dolna ves") == {}
    assert _one(d, register="E", cislo="503", vymera_m2=1286, povodne_ku="Dolná Ves")["lv"] == 1287


def test_original_unit_by_code_or_name():
    d = _merged(["Horná Ves", "2"], {"1": "Horná Ves", "2": "Dolná Ves"})
    for wanted in ("2", "Dolná Ves"):
        assert _one(d, register="E", cislo="503", vymera_m2=1287, povodne_ku=wanted) == {}
    assert _one(d, register="E", cislo="503", vymera_m2=1286, povodne_ku="1") == {}


def test_original_unit_not_on_lv_or_not_unique_is_unverified():
    out = _one(_extract(), register="E", cislo="503", vymera_m2=1286, povodne_ku="Horná Ves")
    assert (out["stav"], out["pole"], out["priloha"], out["lv"]) == ("neoverene", "povodne_ku", "Horná Ves", "neuvedené")
    out = _one(_merged(["Horná Ves", "Horná Ves"]), register="E", cislo="503", vymera_m2=1286, povodne_ku="Horná Ves")
    assert out["stav"] == "neoverene" and "2×" in out["dovod"]


def test_unconfirmed_unit_of_the_only_parcel_still_compares_the_area():
    for data, on_lv in ((_extract(), "neuvedené"), (_merged(["Dolná Ves"]), "Dolná Ves")):
        row = {"register": "E", "cislo": "503", "povodne_ku": "Horná Ves"}
        same = _one(data, **row, vymera_m2=1286)
        assert (same["stav"], same["pole"], same["priloha"], same["lv"]) == ("neoverene", "povodne_ku", "Horná Ves", on_lv)
        assert same["dovod"].startswith("Výmera sedí") and "nedalo overiť" in same["dovod"]
        other = _one(data, **row, vymera_m2=1287)
        assert (other["stav"], other["pole"], other["priloha"], other["lv"]) == ("rozdiel", "vymera_m2", 1287, 1286)
        assert "nedalo overiť" in other["dovod"] and on_lv in other["dovod"]
        none = _one(data, **row)
        assert (none["stav"], none["pole"]) == ("neoverene", "povodne_ku")
        assert none["dovod"].startswith("Výmera sa nedala porovnať")


def test_unconfirmed_unit_of_several_parcels_does_not_compare_the_area():
    out = _one(_merged(["Horná Ves", "Dolná Ves"]), register="E", cislo="503", vymera_m2=1, povodne_ku="Iná Ves")
    assert (out["stav"], out["pole"], out["lv"]) == ("neoverene", "povodne_ku", "Dolná Ves, Horná Ves")
    assert "Výmera" not in out["dovod"]


def test_unit_stated_only_on_the_lv_does_not_matter_for_a_single_parcel():
    assert _one(_merged(["Horná Ves"]), register="E", cislo="503", vymera_m2=1286) == {}


def test_repeated_rows_are_compared_separately_with_a_warning():
    rows = [AnnexRow(riadok=r, register="E", cislo="503", vymera_m2=a) for r, a in ((3, 1286), ("str. 2", 1280))]
    counts, details, notes = compare(rows, _extract())
    assert (counts["zhoda"], counts["rozdiel"]) == (1, 1) and details[0]["riadok"] == "str. 2"
    assert len(notes) == 1 and "riadok 3, str. 2" in notes[0]


def test_unusable_place_is_replaced_by_the_order():
    rows = [AnnexRow(register="C", cislo="1", vymera_m2=1), AnnexRow(riadok="x" * 41, register="C", cislo="2", vymera_m2=1)]
    _, details, notes = compare(rows, _extract())
    assert [d["riadok"] for d in details] == ["položka 1", "položka 2"] and any("položka N" in n for n in notes)


@pytest.mark.anyio
async def test_tool_reads_the_import_and_returns_no_personal_data(tmp_path):
    s = _offline(tmp_path)
    src = tmp_path / "LV Vzorová.html"
    src.write_bytes((FIX / "lv_vypis_anon.html").read_bytes())
    owners = (await _call(s, "kataster_lv_import", {"path": str(src)}))["data"]["cast_b"]["vlastnici"]
    db = tmp_path / "data" / "osoby.sqlite"
    before = db.read_bytes()
    out = await _call(s, "kataster_kontrola_prilohy", {"ku": "Vyšný Kubín", "lv": "1926", "riadky": [
        {"riadok": 1, "register": "E", "cislo": "503", "vymera_m2": 1286},
        {"riadok": 2, "register": "E", "cislo": "507", "vymera_m2": 4702},
        {"riadok": 3, "register": "C", "cislo": "12/3", "vymera_m2": 291, "vlastnik": "Vzorová Jana"}]})
    d = out["data"]
    assert d["pocty"] == {"zhoda": 1, "rozdiel": 2, "neoverene": 0, "spolu": 3}
    assert d["podrobnosti"][0] == {"riadok": 2, "parcela": "E 507", "stav": "rozdiel", "pole": "vymera_m2",
                                   "priloha": 4702, "lv": 4720}
    assert (d["udaje_platne_k"], d["zdroj_typ"]) == ("6.10.2026 18:00:00", "vypis_lv_html")
    assert d["rozsah_vypisu"] == "bez označenia čiastočný" and d["poznamka"] == priloha.NOTE and "navod" not in d
    assert any("several LVs" in w for w in out["varovania"])
    assert out["zdroje"][0]["z_cache"] is True
    text = json.dumps(out, ensure_ascii=False)
    assert "Vzorov" not in text and str(tmp_path) not in text
    assert owners and not any(o["meno"] in text for o in owners)
    assert "E 518/1" not in text  # other parcels of the LV are not reported
    assert db.read_bytes() == before


@pytest.mark.anyio
async def test_preview_guides_to_the_extract(tmp_path):
    s = _offline(tmp_path)
    await _call(s, "kataster_lv_import", {"path": str(FIX / "lv_nahlad_anon.html")})
    out = await _call(s, "kataster_kontrola_prilohy", {"ku": KU, "lv": "1926", "riadky": [
        {"riadok": 1, "register": "E", "cislo": "9999", "vymera_m2": 1}]})
    assert out["data"]["pocty"]["neoverene"] == 1 and out["data"]["navod"]


@pytest.mark.anyio
async def test_unread_rows_send_the_user_to_the_extract_not_to_a_new_download(tmp_path):
    s = _offline(tmp_path)
    page = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8").replace(">507<", ">507a<", 1)
    await _call(s, "kataster_lv_import", {"html": page})
    out = await _call(s, "kataster_kontrola_prilohy", {"ku": KU, "lv": "1926", "riadky": [
        {"riadok": 1, "register": "E", "cislo": "507", "vymera_m2": 4720}]})
    assert out["data"]["pocty"]["neoverene"] == 1 and "navod" not in out["data"]
    assert "507a" not in json.dumps(out, ensure_ascii=False)


def test_lv_read_by_an_earlier_parser_is_not_used(tmp_path):
    from kataster_mcp.cache import Cache
    from kataster_mcp.envelope import KatasterError

    class App:
        osoby = Cache(tmp_path / "osoby.sqlite", private=True)

    App.osoby.put(IMPORT, "earlier", f"{KU}|1926", {"zdroj": "x", "subory": ["x"], "lv": _extract()})
    with pytest.raises(KatasterError) as e:
        priloha.stored_lv(App, {"kod": KU, "nazov": "Vyšný Kubín"}, "1926", "https://example.org")
    assert e.value.kind == "not_found" and "earlier version" in e.value.message and e.value.navod


@pytest.mark.anyio
async def test_errors(tmp_path):
    s = _offline(tmp_path)
    row = {"riadok": 1, "register": "E", "cislo": "503", "vymera_m2": 1286}
    args = {"ku": KU, "lv": "1926", "riadky": [row]}
    err = await _err(s, "kataster_kontrola_prilohy", args)
    assert err["typ"] == "not_found" and "kataster_lv_import" in " ".join(err["navod"])
    for bad in ({"riadky": []}, {"riadky": [row] * 501}, {"lv": "19a"}):
        assert (await _err(s, "kataster_kontrola_prilohy", {**args, **bad}))["typ"] == "invalid_input"


@pytest.mark.anyio
async def test_limit_is_inclusive(tmp_path):
    s = _offline(tmp_path)
    await _call(s, "kataster_lv_import", {"path": str(FIX / "lv_vypis_anon.html")})
    row = {"riadok": 1, "register": "E", "cislo": "503", "vymera_m2": 1286}
    out = await _call(s, "kataster_kontrola_prilohy", {"ku": KU, "lv": "1926", "riadky": [row] * 500})
    assert out["data"]["pocty"]["zhoda"] == 500


def test_preview_with_a_shared_unit_name_is_not_matched_to_a_code(tmp_path):
    from kataster_mcp.cache import Cache
    from kataster_mcp.envelope import KatasterError

    class App:
        osoby = Cache(tmp_path / "osoby.sqlite", private=True)

    data = copy.deepcopy(_extract())
    App.osoby.put(IMPORT, LV_VER, "Senica|5", {"zdroj": "x", "subory": ["x"], "lv": data})
    with pytest.raises(KatasterError) as e:
        priloha.stored_lv(App, {"kod": "856011", "nazov": "Senica"}, "5", "https://example.org")
    assert e.value.kind == "ambiguous" and e.value.navod
