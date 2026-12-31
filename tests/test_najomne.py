"""Layer hodnota: official land value and the lowest yearly rent counted from it."""
import json
from pathlib import Path

import httpx
import pytest
from shapely.geometry import box

from kataster_mcp import vrstvy
from kataster_mcp.cache import parser_version
from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.server import create_server
from kataster_mcp.sources import layers as L
from kataster_mcp.sources import najomne

from test_core import FakeTime, _call, _mock_http

FIX = Path(__file__).parent / "fixtures"
PARCEL = box(19.0, 49.0, 19.01, 49.01)
RENT = {"najnizsie_najomne_eur_rok", "najnizsie_najomne_poznamka"}
SKK = 30.126  # the decree has the rates in Sk


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _band(rate, start, end):
    """A soil band over the part of the parcel from start to end (0-1 of its width)."""
    b = box(19.0 + 0.01 * start, 48.9, 19.0 + 0.01 * end, 49.1)
    return {"layerId": 76, "attributes": {"EUR_4": rate}, "geometry": {"rings": [[list(c) for c in b.exterior.coords][::-1]]}}


def _value(*bands, area=20000, geom=PARCEL):
    return L.parse_value({"results": list(bands)}, L.Target(lat=49.005, lon=19.005, geom=geom, vymera_m2=area))


def test_rent_is_three_percent_of_the_value():
    # 0964443 and 0964543: 1,95 and 1,80 Sk/m² for farmland in annex 1 of the decree
    out = _value(_band("0,0647", 0, 0.75), _band("0,0597", 0.75, 1))
    assert [r["vymera_m2"] for r in out["pasma"]] == [15000, 5000]
    assert out["hodnota_pozemku_eur"] == 1269.0
    assert out["najnizsie_najomne_eur_rok"] == 38.07
    from_decree = (15000 * 1.95 + 5000 * 1.80) / SKK * 0.03
    assert out["najnizsie_najomne_eur_rok"] == pytest.approx(from_decree, rel=0.002)


def test_rent_only_for_the_part_with_a_rate():
    out = _value(_band("0,1", 0, 0.5))
    assert out["hodnota_pozemku_eur"] == 1000.0 and out["najnizsie_najomne_eur_rok"] == 30.0


@pytest.mark.parametrize("missing", ["Null", None, ""])
def test_no_rent_when_a_band_has_no_rate(missing):
    out = _value(_band("0,1", 0, 0.5), _band(missing, 0.5, 1))
    assert out["hodnota_pozemku_eur"] == 1000.0  # as before
    assert not RENT & set(out)
    assert not RENT & set(_value(_band(missing, 0, 1)))


def test_no_rent_without_an_area_or_a_band():
    for out in (_value(), _value(_band("0,1", 0, 1), area=None), _value(_band("0,1", 0, 1), geom=None)):
        assert not (RENT | {"hodnota_pozemku_eur"}) & set(out)


def test_small_rent_is_still_given():
    out = _value(_band("0,0647", 0, 1), area=100)  # below two euros a free use may be agreed; the note says so
    assert out["najnizsie_najomne_eur_rok"] == 0.19 and "2 €" in out["najnizsie_najomne_poznamka"]


def test_note_names_the_law_and_its_limits():
    note = _value(_band("0,1", 0, 1))["najnizsie_najomne_poznamka"]
    for part in ("3 %", "§ 10 ods. 1 zákona č. 504/2003 Z. z.", "2026-01-01", "§ 1 ods. 2 písm. a) and c)", "§ 23", "§ 10 ods. 5",
                 "not for every lease", "not a market rent", "co-owners"):
        assert part in note, part


def test_value_note_says_which_rate_it_is():
    out = _value(_band("0,1", 0, 1))
    for part in ("38/2005", "not a market price", "rate for farmland", "ostatná plocha", "0.73 to 0.77", "forest land", "§ 1 ods. 3"):
        assert part in out["poznamka"], part
    assert "see poznamka" in out["najnizsie_najomne_poznamka"]  # the rent stands on the same rate
    assert _value(_band("0,1", 0, 1), geom=None, area=None)["poznamka"] == out["poznamka"]  # a point has the rate too


def test_rate_of_the_rent_counts_in_the_cache_version():
    spec = L.LAYERS["hodnota"]
    assert najomne in spec.parsers  # the whole module, so a new percentage drops the stored answers
    assert vrstvy.VERSIONS["hodnota"] != parser_version(*(p for p in spec.parsers if p is not najomne))


@pytest.mark.anyio
async def test_rent_in_the_tool_and_from_cache(tmp_path):
    e503 = json.loads((FIX / "wfs_e503.json").read_text(encoding="utf-8"))
    asked = []

    def handler(request: httpx.Request):
        if request.url.host == "inspirews.skgeodesy.sk":
            ok = "cp_uo" in request.url.path and "_503.E" in request.url.params.get("CQL_FILTER", "")
            return httpx.Response(200, json=e503 if ok else {"type": "FeatureCollection", "features": []})
        asked.append(request.url.path)
        whole = {"layerId": 76, "attributes": {"EUR_4": "0,0647"},
                 "geometry": {"rings": [[[19, 49], [19, 50], [20, 50], [20, 49], [19, 49]]]}}
        return httpx.Response(200, json={"results": [whole]})

    s = create_server(PUBLIC_POLICY, data_dir=tmp_path, limits_dir=tmp_path / "limity", http=_mock_http(PUBLIC_POLICY, handler, FakeTime()))
    query = {"ku": "871541", "cislo": "E 503", "vrstvy": ["hodnota"]}
    first = (await _call(s, "kataster_vrstvy", query))["data"]["vrstvy"]["hodnota"]
    assert first["hodnota_pozemku_eur"] == 83.2 and first["najnizsie_najomne_eur_rok"] == 2.5  # 1286 m²
    assert (await _call(s, "kataster_vrstvy", query))["data"]["vrstvy"]["hodnota"] == first
    assert len(asked) == 1 and asked[0].endswith("Hodnota_pozemkov_pre_pozemkove_upravy/MapServer/identify")
