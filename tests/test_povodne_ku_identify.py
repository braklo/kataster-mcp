"""An E parcel with an original k.ú.: the portal's full number has its code in front, the WFS has the bare number.
The shape of the fields was seen live 2026-12-28; the parcel, the page and the owners here are from the anonymized fixtures."""

import copy
import json

import httpx
import pytest

from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.server import create_server
from kataster_mcp.sources import eskn, wfs
from test_core import FIX, FakeTime, _call, _mock_http
from test_osoba import _err

IDENT = json.loads((FIX / "eskn_identify_e503.json").read_text(encoding="utf-8"))
E503 = json.loads((FIX / "wfs_e503.json").read_text(encoding="utf-8"))
DETAIL = (FIX / "eskn_detail_e_anon.html").read_text(encoding="utf-8")
PARCEL = wfs.parse_parcel(E503["features"][0], "E")
AREA, BBOX = PARCEL["vymera_m2"], PARCEL["bbox"]
EXTENT = ("XMIN", "YMIN", "XMAX", "YMAX")
ARGS = {"ku": "871541", "cislo": "E 503"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _ident(**fields) -> dict:
    d = copy.deepcopy(IDENT)
    rows = [r["attributes"] for r in d["results"] if r["layerName"].endswith("KN_PARCELS_E")]
    assert rows
    for a in rows:
        a.update(fields)
    return d


def _original(**fields) -> dict:
    return _ident(**{"PARCEL_NUMBER_FULL": "2-503", "ORIGINAL_CADASTRAL_UNIT_CODE": "2", "ORIGINAL_CADASTRAL_UNIT_ID": "1"} | fields)


def _moved(*names: str, by: float) -> dict:
    """The portal's extent with some sides moved by metres."""
    a = next(r["attributes"] for r in IDENT["results"] if r["layerName"].endswith("KN_PARCELS_E"))
    return {k: f"{float(a[k].replace(',', '.')) + by:.2f}".replace(".", ",") for k in names}


def _server(tmp_path, ident: dict, calls: list | None = None):
    def handler(req):
        if calls is not None:
            calls.append(req.url.path)
        if "inspirews" in str(req.url):
            ok = "cp_uo" in req.url.path and "_503.E" in req.url.params.get("CQL_FILTER", "")
            return httpx.Response(200, json=E503 if ok else {"type": "FeatureCollection", "features": []})
        if "identify" in req.url.path:
            return httpx.Response(200, json=ident)
        return httpx.Response(200, text=DETAIL, headers={"content-type": "text/html"})

    return create_server(PUBLIC_POLICY, data_dir=tmp_path / "data", limits_dir=tmp_path / "limity",
                         http=_mock_http(PUBLIC_POLICY, handler, FakeTime()))


def test_an_original_unit_changes_nothing_in_the_result():
    plain = eskn.parse_identify(IDENT, "E", "503", AREA, BBOX)
    assert plain["id"] and eskn.parse_identify(_original(), "E", "503", AREA, BBOX) == plain
    assert eskn.parse_identify(IDENT, "E", "503") == plain  # a full number that agrees needs nothing more, as before


@pytest.mark.parametrize(("fields", "area", "bbox", "taken"), [
    ({}, AREA, None, True),
    ({}, None, BBOX, True),
    ({}, None, None, False),  # nothing to compare with
    ({"DESCRIPTIVE_AREA_OF_PARCEL": "1287"}, AREA, None, False),
    ({"DESCRIPTIVE_AREA_OF_PARCEL": "1287"}, AREA, BBOX, True),  # one of the two is enough
    ({"DESCRIPTIVE_AREA_OF_PARCEL": "Null"}, AREA, None, False),
    ({"DESCRIPTIVE_AREA_OF_PARCEL": "Null"}, None, None, False),  # two unknown areas are not equal areas
    ({"DESCRIPTIVE_AREA_OF_PARCEL": "1287"} | _moved("XMIN", by=20), AREA, BBOX, False),
    ({"DESCRIPTIVE_AREA_OF_PARCEL": "1287"} | _moved("YMIN", by=20), AREA, BBOX, False),
    ({"DESCRIPTIVE_AREA_OF_PARCEL": "1287"} | _moved("XMAX", by=-20), AREA, BBOX, False),
    ({"DESCRIPTIVE_AREA_OF_PARCEL": "1287"} | _moved("YMAX", by=-20), AREA, BBOX, False),
    ({"XMIN": "Null"}, None, BBOX, False),
    (_moved("XMAX", by=-0.5), None, BBOX, True),  # rounding of the two sources
])
def test_the_area_or_the_extent_must_agree_too(fields, area, bbox, taken):
    out = eskn.parse_identify(_original(**fields), "E", "503", area, bbox)
    assert (out["id"] is not None) is taken
    assert out.get("nesuhlasi") == (None if taken else "2-503")


@pytest.mark.parametrize("fields", [
    {"PARCEL_NUMBER": "504", "PARCEL_NUMBER_FULL": "2-504"},
    {"PARCEL_NUMBER": "2-503", "PARCEL_NUMBER_FULL": "1-2-503"},  # the end of a longer number is no match
    {"PARCEL_NUMBER": "2503", "PARCEL_NUMBER_FULL": "2503"},
    {"PARCEL_NUMBER": "503/1", "PARCEL_NUMBER_FULL": "2-503/1"},
])
def test_another_number_is_never_taken(fields):
    out = eskn.parse_identify(_ident(**fields), "E", "503", AREA, BBOX)
    assert out["id"] is None and "nesuhlasi" not in out


def test_the_other_register_with_that_number_is_not_taken():
    d = _original(PARCEL_NUMBER="504", PARCEL_NUMBER_FULL="2-504")
    for r in d["results"]:
        if r["layerName"].endswith("KN_PARCELS_C"):
            r["attributes"] |= {"PARCEL_NUMBER": "503", "PARCEL_NUMBER_LABEL": "503"}
    assert eskn.parse_identify(d, "E", "503", AREA, BBOX)["id"] is None
    assert eskn.parse_identify(d, "C", "503", AREA, BBOX)["id"]


@pytest.mark.anyio
async def test_owners_of_a_parcel_with_an_original_unit(tmp_path):
    plain = await _call(_server(tmp_path / "a", IDENT), "kataster_vlastnici", ARGS)
    original = await _call(_server(tmp_path / "b", _original()), "kataster_vlastnici", ARGS)
    assert plain["data"]["vlastnici"] and plain["data"] == original["data"]


@pytest.mark.anyio
async def test_no_owners_when_only_the_number_agrees(tmp_path):
    calls = []
    other = _original(DESCRIPTIVE_AREA_OF_PARCEL="99", **_moved("XMIN", by=50))
    err = await _err(_server(tmp_path, other, calls), "kataster_vlastnici", ARGS)
    assert err["typ"] == "not_found" and "2-503" in err["sprava"] and "neither its area nor its extent" in err["sprava"]
    assert not [c for c in calls if "detail" in c]  # the page with the owners was not opened
    err = await _err(_server(tmp_path / "b", _ident(PARCEL_NUMBER="504", PARCEL_NUMBER_FULL="504")), "kataster_vlastnici", ARGS)
    assert err["typ"] == "not_found" and "does not show E 503" in err["sprava"]


@pytest.mark.anyio
async def test_built_up_area_of_a_parcel_with_an_original_unit(tmp_path):
    async def layer(name, ident):
        out = await _call(_server(tmp_path / name, ident), "kataster_vrstvy", {**ARGS, "vrstvy": ["zastavane_uzemie"]})
        return out["data"]["vrstvy"]["zastavane_uzemie"]

    plain = await layer("a", IDENT)
    assert "chyba" not in plain and await layer("b", _original()) == plain
    by_extent = await layer("c", _original(DESCRIPTIVE_AREA_OF_PARCEL="99"))
    assert by_extent == plain
    wrong = await layer("d", _original(DESCRIPTIVE_AREA_OF_PARCEL="99", **_moved("YMAX", by=-50)))
    assert wrong["chyba"]["typ"] == "not_found" and "2-503" in wrong["chyba"]["sprava"]


def test_stored_answers_follow_every_function_that_reads_them():
    from kataster_mcp.sources import layers

    assert {f.__name__ for f in eskn.PARSERS_IDENTIFY} >= {"parse_identify", "_agrees", "_number", "to_3857"}
    assert set(eskn.PARSERS_IDENTIFY) <= set(layers.ZU_PARSERS)
