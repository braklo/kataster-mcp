"""Neighbouring road parcels from one ESKN identify over the envelope (offline)."""
import json
from pathlib import Path

import httpx
import pytest
from shapely.geometry import box, mapping
from test_core import FakeTime, _mock_http
from test_siete import GEOM, GFI, zbgis_reply

from kataster_mcp.cache import Cache
from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.sources import eskn, susedia, zbgis
from kataster_mcp.sources import layers as L

FIX = Path(__file__).parent / "fixtures"
# real identify over the envelope of E 503 (871541) + 10 m, 2026-12-12; attributes trimmed to the ones used
IDENT = json.loads((FIX / "eskn_identify_envelope_e503.json").read_text(encoding="utf-8"))


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_parse_envelope_codes():
    ident = susedia.parse_envelope(IDENT)
    assert len(ident) == 28
    assert ident["871541_855.C"]["vyuzivanie"] == "22" and ident["871541_854/3.C"]["vyuzivanie"] == "22"
    assert ident["871541_793.C"]["vyuzivanie"] == "7" and ident["871541_503.E"]["vyuzivanie"] is None  # E: -1
    assert ident["871541_503.E"]["poloha_zu"] == "2"


def test_envelope_params_are_an_envelope_in_web_mercator():
    p = susedia.envelope_params((19.0, 49.0, 19.001, 49.001))
    env = json.loads(p["geometry"])
    assert p["geometryType"] == "esriGeometryEnvelope" and p["sr"] == 102100
    x0, y0 = eskn.to_3857(49.0, 19.0)
    assert env["xmin"] == pytest.approx(x0 - susedia.BUFFER_M) and env["ymin"] == pytest.approx(y0 - susedia.BUFFER_M)


def _wfs(ref, geom):
    return {"oznacenie": ref, "geometria": mapping(geom)}


PARCEL = box(19.0, 49.0, 19.001, 49.001)
OTHERS = [
    _wfs("871541_1.C", PARCEL),  # the parcel itself
    _wfs("871541_855.C", box(19.001, 49.0, 19.0015, 49.001)),  # east, shares the whole side (~111 m)
    _wfs("871541_793.C", box(18.9995, 49.0, 19.0, 49.001)),  # west, meadow
    _wfs("871541_854/3.C", box(19.001, 49.001, 19.0015, 49.0015)),  # touches a corner only
    _wfs("871541_503.E", box(19.0, 49.001, 19.001, 49.0015)),  # north, register E
]


def test_neighbours_need_a_common_boundary():
    shared = susedia.neighbours(PARCEL, "871541_1.C", OTHERS, 49.0)
    assert set(shared) == {"871541_855.C", "871541_793.C", "871541_503.E"}
    assert shared["871541_855.C"] == pytest.approx(111, abs=2)


def test_summarize_roads_e_warning_and_cut_result():
    shared = susedia.neighbours(PARCEL, "871541_1.C", OTHERS, 49.0)
    o = susedia.summarize("871541_503.E", shared, susedia.parse_envelope(IDENT))
    assert o["susedi_s_cestnou_parcelou"] is True and [r["oznacenie"] for r in o["cesty"]] == ["871541_855.C"]
    assert o["cesty"][0]["sposob_vyuzivania_kod"] == 22 and o["cesty"][0]["sposob_vyuzivania"] == susedia.ROAD_TEXT
    assert o["uplne"] is True and o["susedia_registra_e"] == 1 and o["poloha_zu_kod"] == "2"
    assert susedia.warnings(o) == [susedia.WARN_E]
    shared["871541_9999.C"] = 5.0  # a neighbour identify did not return: the result was cut
    cut = susedia.summarize("871541_503.E", shared, susedia.parse_envelope(IDENT))
    assert cut["uplne"] is False and cut["chybaju_v_identify"] == ["871541_9999.C"] and susedia.WARN_CUT in susedia.warnings(cut)


def test_parse_drift_is_reported():
    bad = {"results": [{"layerName": "KNGISOWN.KN_PARCELS_C", "attributes": {"CADASTRAL_UNIT_ID": "1"}}]}
    with pytest.raises(ValueError):
        susedia.parse_envelope(bad)


@pytest.mark.anyio
async def test_layer_makes_one_identify_and_uses_it_for_the_built_up_area(tmp_path):
    """WFS bbox C and E, one identify, ZBGIS replay; the built-up area comes from that identify, no other query."""
    gfi = iter(GFI)
    calls = []
    ring = GEOM.buffer(0.0002).difference(GEOM)  # surrounds the parcel: shares its whole boundary
    road = {"type": "Feature", "geometry": mapping(ring),
            "properties": {"nationalCadastralReference": "871541_855.C", "label": "855",
                           "areaValue": {"@uom": "m2", "value": 1}, "referencePoint": {"coordinates": [19.0012, 49.0005]}}}

    def handler(req: httpx.Request):
        host, q = req.url.host, req.url.params
        if host == "inspirews.skgeodesy.sk":
            calls.append("wfs")
            feats = [road] if q["typeNames"].startswith("cp:") else []
            return httpx.Response(200, json={"features": feats})
        if host == "kataster.skgeodesy.sk":
            calls.append("identify:" + q["geometryType"])
            return httpx.Response(200, json=IDENT)
        calls.append("zbgis")
        return zbgis_reply(req, gfi)

    t = L.Target(lat=49.17887429, lon=19.31914428, geom=GEOM, register="E", cislo="503", ku_kod="871541")
    o = await L.siete(_mock_http(PUBLIC_POLICY, handler, FakeTime()), t, store=Cache(tmp_path / "c.sqlite", private=False))
    assert calls.count("identify:esriGeometryEnvelope") == 1 and not [c for c in calls if c.startswith("identify:") and "Envelope" not in c]
    assert calls.count("wfs") == 2
    assert o["susedia"]["cesty"][0]["oznacenie"] == "871541_855.C"
    assert {z["id"] for z in o["susedia"]["zdroje"]} == {eskn.SOURCE_IDENTIFY, "ugkk_inspire_wfs"}
    assert next(z for z in o["susedia"]["zdroje"] if z["id"] == eskn.SOURCE_IDENTIFY)["oficialny"] is False
    assert "liniove_objekty" in o
    assert L.siete_warnings(o) is None or susedia.WARN_E not in L.siete_warnings(o)


@pytest.mark.anyio
async def test_road_zone_uses_the_position_from_identify():
    o = {"liniove_objekty": [{"druh": "cesta", "ochranne_pasmo": {"sirka_m": 20, "zavisi_od_zastavaneho_uzemia": True,
                                                                  "zasahuje": True, "plocha_zasahu_m2": 5.0}}]}
    nb_code = "1"

    async def built_up():
        from kataster_mcp.sources import kn_wms
        return kn_wms.zu_result(nb_code, "ESKN identify (envelope), unofficial")
    await zbgis.add_built_up(o, built_up)
    assert o["liniove_objekty"][0]["ochranne_pasmo"]["plati"] is False and o["zastavane_uzemie"]["v_zastavanom_uzemi"] is True


@pytest.mark.anyio
async def test_failed_identify_keeps_the_rest_of_the_layer(tmp_path):
    gfi = iter(GFI)

    def handler(req):
        if req.url.host in ("inspirews.skgeodesy.sk", "kataster.skgeodesy.sk"):
            return httpx.Response(503)
        return zbgis_reply(req, gfi)

    t = L.Target(lat=49.17887429, lon=19.31914428, geom=GEOM, register="E", cislo="503", ku_kod="871541")
    o = await L.siete(_mock_http(PUBLIC_POLICY, handler, FakeTime()), t, store=None)
    assert o["susedia"]["chyba"]["typ"] == "unavailable" and "liniove_objekty" in o
