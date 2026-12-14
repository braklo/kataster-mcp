"""Comparison of two imports of the same LV (anonymized fixtures, no network)."""

import copy

import pytest

from kataster_mcp import navod
from kataster_mcp.lv import changes, parse_page
from test_core import FIX, _call
from test_osoba import _offline


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _extract() -> dict:
    return parse_page((FIX / "lv_vypis_anon.html").read_bytes())


def _newer(d: dict) -> dict:
    out = copy.deepcopy(d)
    out["hlavicka"]["Údaje platné k"] = "7.10.2026 18:00:00"
    return out


def test_identical_copies_have_no_changes():
    d = _extract()
    out = changes(d, copy.deepcopy(d))
    assert out["bez_zmien"] is True
    assert not {"vlastnici", "parcely", "stavby", "tarchy"} & out.keys()


def test_owner_left_share_changed_parcel_edited():
    old = _extract()
    new = _newer(old)
    gone = new["cast_b"]["vlastnici"].pop(1)
    new["cast_b"]["vlastnici"][0]["podiel"] = "1/1"
    new["cast_a"][0]["vymera_m2"] += 10
    new["cast_a"].append({"register": "E", "cislo": "9999", "vymera_m2": 1})
    new["cast_c"] = ["Vecné bremeno TEST-9/2026"]
    new["tarchy"] = "present"
    out = changes(old, new)
    assert out["bez_zmien"] is False
    assert [o["meno"] for o in out["vlastnici"]["ubudli"]] == [gone["meno"]]
    assert out["vlastnici"]["zmeneny_podiel"][0]["podiel"] == ["1/2", "1/1"]
    assert out["parcely"]["pribudli"] == ["E 9999"]
    assert out["parcely"]["zmenene"][0]["vymera_m2"] == [old["cast_a"][0]["vymera_m2"], new["cast_a"][0]["vymera_m2"]]
    assert out["tarchy"]["pribudli"] == ["Vecné bremeno TEST-9/2026"]
    assert out["od"]["udaje_platne_k"] == "6.10.2026 18:00:00" and out["do"]["udaje_platne_k"] == "7.10.2026 18:00:00"


def test_direction_follows_data_date_not_argument_order():
    old = _extract()
    new = _newer(old)
    new["cast_a"] = new["cast_a"][1:]
    out = changes(new, old)
    assert out["parcely"]["ubudli"] == [f"{old['cast_a'][0]['register']} {old['cast_a'][0]['cislo']}"]
    assert out["do"]["udaje_platne_k"] == "7.10.2026 18:00:00"


def test_encumbrances_not_compared_between_preview_and_extract():
    preview = parse_page((FIX / "lv_nahlad_anon.html").read_bytes())
    out = changes(preview, _extract())
    assert "tarchy" not in out and "tarchy_neporovnane" in out


@pytest.mark.anyio
async def test_second_import_reports_changes_and_watch_guide(tmp_path):
    server = _offline(tmp_path)
    original = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8")
    first = await _call(server, "kataster_lv_import", {"html": original})
    assert "zmeny" not in first["data"]
    newer = original.replace("6.10.2026 18:00:00", "7.10.2026 18:00:00").replace(">1286<", ">1290<")
    assert newer.count("7.10.2026 18:00:00") and ">1290<" in newer
    out = (await _call(server, "kataster_lv_import", {"html": newer}))["data"]
    assert out["zmeny"]["parcely"]["zmenene"][0]["vymera_m2"] == [1286, 1290]
    assert navod.WATCH_URL in " ".join(out["sledovanie_zmien"])


@pytest.mark.anyio
async def test_two_files_in_one_call_are_compared(tmp_path):
    server = _offline(tmp_path)
    original = (FIX / "lv_vypis_anon.html").read_text(encoding="utf-8")
    a, b = tmp_path / "a.html", tmp_path / "b.html"
    a.write_text(original, encoding="utf-8")
    b.write_text(original.replace("6.10.2026 18:00:00", "7.10.2026 18:00:00"), encoding="utf-8")
    out = (await _call(server, "kataster_lv_import", {"paths": [str(a), str(b)]}))["data"]
    assert out["lv"][0]["zmeny"]["bez_zmien"] is True


@pytest.mark.anyio
async def test_lv_url_carries_watch_guide(tmp_path):
    server = _offline(tmp_path)
    out = (await _call(server, "kataster_lv", {"ku": "871541", "lv": "1"}))["data"]
    assert "Sledovanie zmien na LV" in " ".join(out["sledovanie_zmien"])
