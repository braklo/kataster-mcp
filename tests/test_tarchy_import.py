"""`tarchy` of an imported LV and the comparison of two imports: a seal or 'Bez zápisu.' in part C is not an encumbrance.
Every entry, company and proceeding is invented; the extracts are the anonymised fixtures with part C replaced."""

import pytest

from kataster_mcp import cli
from kataster_mcp.lv import IMPORT, LV_VER, changes, parse_page
from test_core import _call
from test_osoba import _offline
from test_plomba import HTML, PREVIEW, SEAL
from test_tarchy import ENTRY, _preview_with, _with_c

NONE, OTHER = "Bez tiarch.", "Bez zápisu."
ENTRY_2 = "Záložné právo TEST-8/2001 v prospech FIKTÍVNA BANKA a.s."
STATES = [
    (HTML, "none", None), (_with_c(SEAL, NONE), "none", None), (_with_c(NONE, SEAL), "none", None),
    (_with_c(NONE, OTHER), "none", None), (_with_c(SEAL, ENTRY), "see cast_c", None), (_with_c(ENTRY), "see cast_c", None),
    (_with_c(SEAL), "unknown", "neither"), (_with_c(OTHER), "unknown", "neither"), (_with_c(), "unknown", "missing or empty"),
    (PREVIEW, "none", None), (_preview_with(ENTRY), "see cast_c", None), (_preview_with("Plomba FIKTÍVNY text"), "see cast_c", None)]


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _pair(old: str, new: str) -> dict:
    """The comparison of two pages, the second one with newer data."""
    a, b = parse_page(old.encode()), parse_page(new.encode())
    b["hlavicka"]["Údaje platné k"] = "7.10.2026 18:00:00"
    return changes(a, b)


def _part_c_warnings(out: dict) -> list[str]:
    return [w for w in out["varovania"] if "absence of encumbrances" in w]


@pytest.mark.anyio
@pytest.mark.parametrize("page, state, warning", STATES, ids=[
    "none", "seal and none", "none and seal", "none and no entry", "seal and entry", "entry", "only a seal", "only no entry",
    "empty", "preview none", "preview entry", "preview seal"])
async def test_import_and_summary_and_cli_show_the_same_state(tmp_path, page, state, warning):
    file = tmp_path / "lv.html"
    file.write_text(page, encoding="utf-8")
    server = _offline(tmp_path)
    one = await _call(server, "kataster_lv_import", {"path": str(file)})
    many = await _call(server, "kataster_lv_import", {"paths": [str(file)]})
    assert one["data"]["tarchy"] == state and many["data"]["lv"][0]["tarchy"] == state
    for out in (one, many, cli.inspect_file(file, True), cli.inspect_file(file, False)):
        assert (out["data"] if "tarchy" in out["data"] else out["data"]["lv"][0])["tarchy"] == state
        notes = _part_c_warnings(out)
        assert len(notes) == (1 if warning else 0) and all(warning in w and "TEST" not in w for w in notes)


@pytest.mark.anyio
async def test_the_stored_import_keeps_the_value_of_the_parser(tmp_path):
    page = _with_c(SEAL, NONE)
    server = _offline(tmp_path)
    out = (await _call(server, "kataster_lv_import", {"html": page}))["data"]
    osoby = server.app_state.osoby
    key = osoby.db.execute("SELECT kluc FROM cache WHERE zdroj=?", (IMPORT,)).fetchone()[0]
    stored = osoby.get(IMPORT, LV_VER, key, None)[0]["lv"]
    assert out["tarchy"] == "none" and stored["tarchy"] == parse_page(page.encode())["tarchy"] == "see cast_c"
    assert out["cast_c"] == stored["cast_c"] and len(out["cast_c"]) == 2  # the seal stays in the text of part C
    assert len(out["plomby"]) == 1


@pytest.mark.parametrize("old, new, kind", [
    ((NONE,), (SEAL, NONE), "pribudli"), ((SEAL, NONE), (NONE,), "ubudli"),
    ((ENTRY,), (SEAL, ENTRY), "pribudli"), ((SEAL, ENTRY), (ENTRY,), "ubudli")])
def test_a_seal_that_came_or_went_is_not_a_change_of_encumbrances(old, new, kind):
    out = _pair(_with_c(*old), _with_c(*new))
    assert out["bez_zmien"] is False and set(out["plomby"]) - {"poznamka"} == {kind}
    assert "tarchy" not in out and "tarchy_neporovnane" not in out


@pytest.mark.parametrize("old, new, expected", [
    ((NONE,), (ENTRY,), {"pribudli": [ENTRY]}), ((ENTRY,), (NONE,), {"ubudli": [ENTRY]}),
    ((SEAL, NONE), (SEAL, ENTRY), {"pribudli": [ENTRY]}), ((SEAL, ENTRY), (SEAL,), {"ubudli": [ENTRY]}),
    ((SEAL,), (SEAL, ENTRY), {"pribudli": [ENTRY]}), ((OTHER,), (ENTRY,), {"pribudli": [ENTRY]}),
    ((ENTRY,), (ENTRY_2,), {"pribudli": [ENTRY_2], "ubudli": [ENTRY]})])
def test_a_real_change_of_encumbrances_is_shown_next_to_a_seal(old, new, expected):
    out = _pair(_with_c(*old), _with_c(*new))
    assert out["tarchy"] == expected and out["bez_zmien"] is False and "tarchy_neporovnane" not in out


@pytest.mark.parametrize("old, new", [
    ((SEAL, NONE), (SEAL,)), ((SEAL,), (SEAL, NONE)), ((NONE,), (OTHER,)), ((OTHER,), (OTHER,))])
def test_nothing_said_about_encumbrances_is_not_no_change(old, new):
    out = _pair(_with_c(*old), _with_c(*new))
    assert out["bez_zmien"] is None and "neither an encumbrance" in out["tarchy_neporovnane"] and "tarchy" not in out


def test_a_missing_part_c_is_still_not_compared():
    out = _pair(_with_c(ENTRY), _with_c())
    assert out["bez_zmien"] is None and "missing or unreadable" in out["tarchy_neporovnane"] and "tarchy" not in out


def test_the_same_part_c_with_a_seal_has_no_changes():
    out = _pair(_with_c(SEAL, NONE), _with_c(SEAL, "Bez tiarch"))
    assert out["bez_zmien"] is True and not {"tarchy", "tarchy_neporovnane", "plomby"} & out.keys()
