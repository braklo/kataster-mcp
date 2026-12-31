"""Layer pamiatky offline: made-up areas in the field layout of the Geocloud service."""

import json
from urllib.parse import parse_qs

import httpx
import pytest
from shapely.geometry import MultiPolygon, Polygon, box, mapping

from kataster_mcp import sprava
from kataster_mcp.envelope import KatasterError
from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.server import create_server
from kataster_mcp.sources import pamiatky
from kataster_mcp.sources.layers import Target

from test_core import FIX, FakeTime, _call, _mock_http

PARCEL = box(19.0, 49.0, 19.001, 49.001)
WHOLE = box(18.9, 48.9, 19.1, 49.1)
HALF = box(19.0005, 48.9, 19.1, 49.1)
# only the names of the fields are those of the service
PROPS = {
    "pamiatkove_rezervacie": {"názov": "Pamiatková rezervácia Vymyslená", "typ_pamiat": "mestská pamiatková rezervácia", "Číslo_uz": None},
    "pamiatkove_zony": {"nazov_pz": "Pamiatková zóna Vymyslená", "typ_pz": "vidiecka", "cislo_uzpf": "999"},
    "svk_unesco": {"nazov": "Vymyslená lokalita", "zapis_rok": 1999},
    "svk_unesco_op": {"op_op_nazo": "OP Vymyslená lokalita", "op_op_enti": "Vymyslená  lokalita", "op_op_c_vy": "PÚ-00/1"},
}
FORBIDDEN = ("nie je pamiatk", "bez ochrany", "nie je chránen", "nechránen")


def _target(geom=PARCEL, **kw):
    return Target(lat=49.0005, lon=19.0005, geom=geom, vymera_m2=1000, register="C", cislo="1", ku_kod="800000", **kw)


def _answer(layer, geom=None, crs="urn:ogc:def:crs:EPSG::4326", matched=None, **props):
    features = [] if geom is None else [{"type": "Feature", "id": f"{layer}.1", "geometry": mapping(geom),
                                         "properties": {**PROPS[layer], **props}}]
    return {"type": "FeatureCollection", "features": features, "numberMatched": len(features) if matched is None else matched,
            "crs": {"type": "name", "properties": {"name": crs}} if features else None}


class Http:
    def __init__(self, geoms, **kw):
        self.geoms, self.kw, self.calls = geoms, kw, []

    async def get_json(self, url, params=None):
        assert url == pamiatky.URL
        self.calls.append(params)
        layer = params["typeNames"].removeprefix("pusr:")
        return _answer(layer, self.geoms.get(layer), **(self.kw if layer in self.geoms else {}))


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_four_layers_with_kind_name_and_share():
    http = Http({"pamiatkove_rezervacie": WHOLE, "pamiatkove_zony": HALF, "svk_unesco": WHOLE, "svk_unesco_op": WHOLE})
    out = await pamiatky.pamiatky(http, _target())
    assert out["uzemia"] == [
        {"druh": "pamiatková rezervácia", "nazov": "Pamiatková rezervácia Vymyslená", "typ": "mestská pamiatková rezervácia",
         "podiel": 1.0, "vymera_m2": 1000},
        {"druh": "pamiatková zóna", "nazov": "Pamiatková zóna Vymyslená", "typ": "vidiecka", "cislo_uzpf": "999",
         "podiel": 0.5, "vymera_m2": 500},
        {"druh": "lokalita svetového dedičstva UNESCO", "nazov": "Vymyslená lokalita", "rok_zapisu": 1999,
         "podiel": 1.0, "vymera_m2": 1000},
        {"druh": "ochranné pásmo lokality UNESCO", "nazov": "OP Vymyslená lokalita", "predmet_ochrany": "Vymyslená lokalita",
         "rozhodnutie": "PÚ-00/1", "podiel": 1.0, "vymera_m2": 1000},
    ]
    assert "vysledok" not in out
    assert [c["typeNames"] for c in http.calls] == ["pusr:pamiatkove_rezervacie", "pusr:pamiatkove_zony", "pusr:svk_unesco",
                                                    "pusr:svk_unesco_op"]


@pytest.mark.anyio
async def test_nothing_found_speaks_only_of_these_layers_and_the_rest_is_unknown():
    out = await pamiatky.pamiatky(Http({}), _target())
    assert out["uzemia"] == [] and "k času dotazu prekrytie nenašlo" in out["vysledok"]
    assert set(out["nezistene"]) == {"ochranne_pasma_pamiatok", "pamiatkove_objekty", "archeologicke_naleziska"}
    assert all(x["stav"] == "nezistene" and x["dovod"] for x in out["nezistene"].values())
    assert "pamiatky.sk" in out["navod"][0] and "krajského pamiatkového úradu" in out["navod"][1].lower()
    text = json.dumps(out, ensure_ascii=False).lower()
    assert not [w for w in FORBIDDEN if w in text]


@pytest.mark.anyio
async def test_the_rest_is_unknown_also_when_an_area_was_found():
    out = await pamiatky.pamiatky(Http({"pamiatkove_zony": WHOLE}), _target())
    assert len(out["uzemia"]) == 1 and len(out["nezistene"]) == 3 and out["navod"]


def test_request_asks_for_wgs84_and_only_the_fields_it_reads():
    layer, _kind, fields = pamiatky.LAYERS[0]
    p = pamiatky.params(layer, fields, _target())
    assert p["srsName"] == "EPSG:4326" and p["propertyName"] == "názov,typ_pamiat,Číslo_uz,geom"
    assert p["CQL_FILTER"].startswith("INTERSECTS(geom,SRID=4326;POLYGON ((19.001 49")
    point = pamiatky.params(layer, fields, Target(lat=49.5, lon=19.5))
    assert point["CQL_FILTER"] == "INTERSECTS(geom,SRID=4326;POINT (19.5 49.5))"


@pytest.mark.anyio
@pytest.mark.parametrize("kw", [
    {"crs": "urn:ogc:def:crs:EPSG::5514"},  # every share would be 0 and look like nothing found
    {"matched": 5},  # only a part of the areas came
    {"nazov_pz": None},  # an area without a name
], ids=["other-crs", "partial-answer", "no-name"])
async def test_an_unusable_answer_is_an_error_not_an_empty_result(kw):
    with pytest.raises(KatasterError) as e:
        await pamiatky.pamiatky(Http({"pamiatkove_zony": WHOLE}, **kw), _target())
    assert e.value.kind == "parser_drift" and "pamiatkove_zony" in e.value.message


@pytest.mark.anyio
async def test_renamed_field_or_missing_features_is_drift():
    class Renamed(Http):
        async def get_json(self, url, params=None):
            d = await super().get_json(url, params)
            for f in d["features"]:
                f["properties"] = {"iny_nazov": "x"}
            return d

    class Other:
        async def get_json(self, url, params=None):
            return {"error": "x"}

    for http in (Renamed({"svk_unesco": WHOLE}), Other()):
        with pytest.raises(KatasterError) as e:
            await pamiatky.pamiatky(http, _target())
        assert e.value.kind == "parser_drift"


@pytest.mark.anyio
async def test_common_boundary_is_not_an_overlap_but_a_sliver_is():
    neighbour = box(19.001, 48.9, 19.1, 49.1)
    assert (await pamiatky.pamiatky(Http({"pamiatkove_zony": neighbour}), _target()))["uzemia"] == []
    sliver = box(19.000999, 48.9, 19.1, 49.1)
    assert (await pamiatky.pamiatky(Http({"pamiatkove_zony": sliver}), _target()))["uzemia"][0]["podiel"] == 0.001


@pytest.mark.anyio
async def test_area_that_crosses_itself_is_repaired():
    bow = Polygon([(18.9, 48.9), (19.1, 49.1), (19.1, 48.9), (18.9, 49.1)])
    assert not bow.is_valid
    right = box(19.05, 48.999, 19.051, 49.001)  # inside the right wing of the bow
    out = await pamiatky.pamiatky(Http({"pamiatkove_zony": MultiPolygon([bow])}), _target(right))
    assert out["uzemia"][0]["podiel"] == 1.0


@pytest.mark.anyio
async def test_point_inside_and_outside():
    inside = Target(lat=49.0005, lon=19.0008)
    out = await pamiatky.pamiatky(Http({"pamiatkove_zony": HALF}), inside)
    assert out["uzemia"] == [{"druh": "pamiatková zóna", "nazov": "Pamiatková zóna Vymyslená", "typ": "vidiecka", "cislo_uzpf": "999"}]
    assert (await pamiatky.pamiatky(Http({"pamiatkove_zony": HALF}), Target(lat=49.0005, lon=19.0001)))["uzemia"] == []


# --- through the tool ---------------------------------------------------------------------------------------------

def _server(tmp_path, geocloud):
    e503 = json.loads((FIX / "wfs_e503.json").read_text(encoding="utf-8"))

    def handler(request: httpx.Request):
        if request.url.host == "inspirews.skgeodesy.sk":
            ok = "cp_uo" in request.url.path and "_503.E" in request.url.params.get("CQL_FILTER", "")
            return httpx.Response(200, json=e503 if ok else {"type": "FeatureCollection", "features": []})
        assert request.url.host == "gis.geocloud.gov.sk"
        return geocloud(parse_qs(request.url.query.decode())["typeNames"][0].removeprefix("pusr:"))

    return create_server(PUBLIC_POLICY, data_dir=tmp_path / "d", limits_dir=tmp_path / "l",
                         http=_mock_http(PUBLIC_POLICY, handler, FakeTime()))


@pytest.mark.anyio
async def test_outage_is_reported_and_never_cached(tmp_path):
    state = {"down": True}
    around_e503 = box(19.2, 49.1, 19.4, 49.3)

    def geocloud(layer):
        if state["down"] and layer == "svk_unesco":  # the third request fails, the first two answered
            return httpx.Response(503)
        return httpx.Response(200, json=_answer(layer, around_e503 if layer == "pamiatkove_zony" else None))

    s = _server(tmp_path, geocloud)
    args = {"ku": "871541", "cislo": "E 503", "vrstvy": ["pamiatky"]}
    out = await _call(s, "kataster_vrstvy", args)
    layer = out["data"]["vrstvy"]["pamiatky"]
    assert set(layer) == {"chyba"} and layer["chyba"]["typ"] == "unavailable" and "gis.geocloud.gov.sk" in layer["chyba"]["sprava"]
    assert any("pamiatky" in w for w in out["varovania"])
    state["down"] = False
    out = await _call(s, "kataster_vrstvy", args)
    assert out["data"]["vrstvy"]["pamiatky"]["uzemia"][0]["podiel"] == 1.0
    src = next(z for z in out["zdroje"] if z["id"] == pamiatky.SOURCE)
    assert src["cas"] and not src["z_cache"] and src["licencia"].endswith("pri kópii neuvedená")
    assert all(w in src["autor"] for w in ("Pamiatkový úrad SR", "Geocloude MŽP", "dátum aktuálnosti neuvedený", "informatívne"))
    state["down"] = True  # answered from the cache now
    assert (await _call(s, "kataster_vrstvy", args))["data"]["vrstvy"]["pamiatky"]["uzemia"]


# --- in the report ------------------------------------------------------------------------------------------------

def _items(layer):
    return [i for i in sprava.constraints({"pamiatky": layer}) if "amiatkov" in i["tema"]]


def test_report_found_not_found_and_failed():
    rest = {"tema": "Iná pamiatková ochrana", "stav": sprava.UNKNOWN}
    found = _items({"uzemia": [{"druh": "pamiatková zóna", "nazov": "Vymyslená", "podiel": 0.5},
                               {"druh": "pamiatková rezervácia", "nazov": "Iná", "podiel": 0.001}]})
    assert [(i["stav"], i["text"]) for i in found[:2]] == [
        (sprava.FOUND, "pamiatková zóna: Vymyslená, 50 % parcely"), (sprava.FOUND, "pamiatková rezervácia: Iná, menej ako 1 % parcely")]
    none = _items({"uzemia": []})
    assert none[0]["stav"] == sprava.NONE and "k času dotazu sa prekrytie nenašlo" in none[0]["text"]
    failed = _items({"chyba": {"typ": "unavailable", "sprava": "Geocloud (gis.geocloud.gov.sk) returned an error (HTTP 503). "
                                                               "The error is on the provider's side"}})
    assert failed[0]["stav"] == sprava.UNKNOWN and "gis.geocloud.gov.sk" in failed[0]["text"]
    for items in (found, none, failed):
        assert {k: items[-1][k] for k in rest} == rest and "www.pamiatky.sk" in items[-1]["text"]
        assert not [w for i in items for w in FORBIDDEN if w in i["text"].lower()]
    assert "pamiatky" in sprava.LAYERS
