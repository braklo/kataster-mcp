"""kataster_adresa offline: real geocoder answer for a public address (seat of MV SR) and the WFS parcel there."""

import copy
import json
import math

import httpx
import pytest

from kataster_mcp.policy import PUBLIC_POLICY, RA_HOST
from kataster_mcp.server import create_server
from kataster_mcp.adresa import NEAR_M, boundary_distance_m
from kataster_mcp.sources import ra
from test_core import FIX, FakeTime, _call, _mock_http

RA = json.loads((FIX / "ra_pribinova2.json").read_text(encoding="utf-8"))
WFS_C = json.loads((FIX / "wfs_c_804096_9179-3_point.json").read_text(encoding="utf-8"))
EMPTY = {"type": "FeatureCollection", "features": []}


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _server(tmp_path, calls, answer=RA):
    def handler(req: httpx.Request):
        calls.append(req)
        if req.url.host == RA_HOST:
            assert req.method == "POST" and json.loads(req.content)["categories"] == ["adresa"]
            return httpx.Response(200, json=answer)
        if "/geoserver/cp/" in req.url.path:
            return httpx.Response(200, json=WFS_C)
        if "/geoserver/cp_uo/" in req.url.path:
            return httpx.Response(200, json=EMPTY)
        return httpx.Response(404)

    return create_server(PUBLIC_POLICY, data_dir=tmp_path / "d", limits_dir=tmp_path / "l",
                         http=_mock_http(PUBLIC_POLICY, handler, FakeTime()))


def test_parse_candidates_best_first():
    c = ra.parse_candidates(RA)
    assert len(c) == 8 and c[0]["adresa"] == "Pribinova 8046/2, Bratislava-Staré Mesto"
    assert c[0]["id"] == "7102966255" and 48 < c[0]["lat"] < 49 and 17 < c[0]["lon"] < 18


def test_ra_host_has_the_eskn_pace():
    assert PUBLIC_POLICY.pause_for(RA_HOST) == (3.0, 0.0)


@pytest.mark.anyio
async def test_several_candidates_no_wfs_then_choice_without_new_geocoding(tmp_path):
    calls = []
    s = _server(tmp_path, calls)
    out = await _call(s, "kataster_adresa", {"adresa": "Pribinova 2 Bratislava"})
    assert out["data"]["najdene"] == 8 and out["data"]["kandidati"][0]["kandidat"] == 1
    assert [c.url.host for c in calls] == [RA_HOST]
    assert out["zdroje"][0]["autor"] == ra.LICENCE
    picked = await _call(s, "kataster_adresa", {"adresa": "Pribinova  2 Bratislava", "kandidat": 1})
    assert [c.url.host for c in calls].count(RA_HOST) == 1  # cached
    p = picked["data"]["parcely"]
    assert [(x["register"], x["cislo"], x["ku_kod"]) for x in p] == [("C", "9179/3", "804096")]
    assert "INTERSECTS(geometry,POINT(48.140882 17.11852))" == calls[1].url.params["CQL_FILTER"]  # lat lon order


@pytest.mark.anyio
async def test_single_candidate_goes_straight_to_parcel(tmp_path):
    one = copy.deepcopy(RA)
    one["items"] = one["items"][:1]
    calls = []
    out = (await _call(_server(tmp_path, calls, one), "kataster_adresa", {"adresa": "Pribinova 2 Bratislava"}))["data"]
    assert out["parcely"][0]["cislo"] == "9179/3" and out["adresa"]["obec"] == "Bratislava-Staré Mesto"
    assert out["parcely"][0]["vzdialenost_od_hranice_m"] > 0


def test_boundary_distance_and_warning_threshold():
    square = {"type": "Polygon", "coordinates": [[[19.0, 49.0], [19.001, 49.0], [19.001, 49.001], [19.0, 49.001],
                                                  [19.0, 49.0]]]}
    lon = 19.0 + 0.5 / (111320.0 * math.cos(math.radians(49.0005)))  # 0.5 m east of the western edge
    d = boundary_distance_m({"geometria": square}, 49.0005, lon)
    assert 0.45 < d < 0.55 and d < NEAR_M
    assert boundary_distance_m({"geometria": square}, 49.0005, 19.0005) > 30
    assert boundary_distance_m({}, 49.0, 19.0) is None


@pytest.mark.anyio
async def test_no_hit_advises_parcel_search(tmp_path):
    calls = []
    out = (await _call(_server(tmp_path, calls, {"items": [], "total": {"count": 0}}), "kataster_adresa",
                       {"adresa": "Neexistujúca 999 Nikde"}))["data"]
    assert out["najdene"] == 0 and "kataster_parcela" in out["rada"]
    assert len(calls) == 1


@pytest.mark.anyio
async def test_candidate_out_of_range(tmp_path):
    with pytest.raises(Exception, match="kandidat must be 1 to 8"):
        await _call(_server(tmp_path, []), "kataster_adresa", {"adresa": "Pribinova 2 Bratislava", "kandidat": 9})
