"""kataster_oblast offline: caps, paging, polygon clip and CSV list (fixture E 503 and a shifted copy)."""

import copy
import csv
import json
from pathlib import Path

import httpx
import pytest
from shapely.geometry import mapping, shape

from kataster_mcp import oblast
from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.server import create_server
from test_core import FIX, FakeTime, _call, _mock_http

E503 = json.loads((FIX / "wfs_e503.json").read_text(encoding="utf-8"))
G503 = shape(E503["features"][0]["geometry"])
B = G503.bounds


def _shifted(number: str, dx: float) -> dict:
    f = copy.deepcopy(E503["features"][0])
    f["properties"]["label"] = number
    f["properties"]["nationalCadastralReference"] = f"871541_{number}.E"

    def move(c):
        return [c[0] + dx, c[1]] if isinstance(c[0], (int, float)) else [move(x) for x in c]

    f["geometry"]["coordinates"] = move(f["geometry"]["coordinates"])
    return f


FEATURES = [E503["features"][0], _shifted("998", 0.0006)]


def _server(tmp_path, calls, hits=None):
    hits = hits or {"C": 0, "E": len(FEATURES)}

    def handler(req: httpx.Request):
        calls.append(req)
        reg = "E" if "/cp_uo/" in req.url.path else "C"
        p = req.url.params
        if p.get("resultType") == "hits":
            return httpx.Response(200, text=f'<wfs:FeatureCollection numberMatched="{hits[reg]}" numberReturned="0"/>')
        cql = p.get("CQL_FILTER", "")
        if cql.startswith("BBOX"):
            start, count = int(p["startIndex"]), int(p["count"])
            feats = FEATURES if reg == "E" else []
            return httpx.Response(200, json={"type": "FeatureCollection", "features": feats[start:start + count]})
        if "871541_503.E" in cql:
            return httpx.Response(200, json=E503)
        if "871541_998.E" in cql:
            return httpx.Response(200, json={"type": "FeatureCollection", "features": [FEATURES[1]]})
        return httpx.Response(200, json={"type": "FeatureCollection", "features": []})

    return create_server(PUBLIC_POLICY, data_dir=tmp_path / "d", limits_dir=tmp_path / "l",
                         http=_mock_http(PUBLIC_POLICY, handler, FakeTime()))


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _rect():
    return [B[0] - 0.0002, B[1] - 0.0002, B[2] + 0.001, B[3] + 0.0002]


@pytest.mark.anyio
async def test_rectangle_counts_then_downloads_and_writes_files(tmp_path):
    calls = []
    out = (await _call(_server(tmp_path, calls), "kataster_oblast", {"obdlznik": _rect(), "out_dir": str(tmp_path / "o")}))["data"]
    assert out["stiahnute"] and out["pocet"] == {"C": 0, "E": 2} and out["spolu"] == 2
    kinds = [c.url.params.get("resultType", "page") for c in calls]
    assert kinds == ["hits", "hits", "page"]  # C has 0 parcels: no page request for C
    assert calls[2].url.params["sortBy"] == "gml:id" and calls[2].url.params["startIndex"] == "0"
    rows = list(csv.DictReader(Path(out["subory"]["csv"]).read_text(encoding="utf-8").splitlines(), delimiter=";"))
    assert [r["cislo"] for r in rows] == ["503", "998"] and rows[0]["vymera_m2"] == "1286"
    gj = json.loads(Path(out["subory"]["geojson"]).read_text(encoding="utf-8"))
    assert len(gj["features"]) == 2
    assert rows[0]["licencia"] == "CC BY 4.0" and rows[0]["zdroj"] == "ÚGKK INSPIRE WFS"
    assert {z["licencia"] for z in gj["metadata"]["zdroje"]} == {"CC BY 4.0"}


@pytest.mark.anyio
async def test_over_the_parcel_cap_downloads_nothing(tmp_path):
    calls = []
    out = (await _call(_server(tmp_path, calls, {"C": 4000, "E": 1001}), "kataster_oblast", {"obdlznik": _rect()}))["data"]
    assert out["stiahnute"] is False and out["pocet_v_obalke"] == {"C": 4000, "E": 1001}
    assert all(c.url.params.get("resultType") == "hits" for c in calls) and len(calls) == 2


@pytest.mark.anyio
async def test_area_over_cap_is_refused_before_any_request(tmp_path):
    calls = []
    with pytest.raises(Exception, match="at most 4 km"):
        await _call(_server(tmp_path, calls), "kataster_oblast", {"obdlznik": [19.30, 49.17, 19.34, 49.20]})
    assert calls == []


@pytest.mark.anyio
async def test_paging_by_thousand(tmp_path):
    calls = []
    await _call(_server(tmp_path, calls, {"C": 0, "E": 2500}), "kataster_oblast", {"obdlznik": _rect()})
    starts = [c.url.params["startIndex"] for c in calls if "startIndex" in c.url.params]
    assert starts == ["0", "1000", "2000"]


@pytest.mark.anyio
async def test_polygon_clips_locally(tmp_path):
    poly = mapping(G503.buffer(-0.00001))
    out = (await _call(_server(tmp_path, []), "kataster_oblast", {"polygon": poly}))["data"]
    assert out["spolu"] == 1 and out["pocet"]["E"] == 1


@pytest.mark.anyio
async def test_csv_list(tmp_path):
    f = tmp_path / "zoznam.csv"
    f.write_text("ku;cislo;register\n871541;503;E\n871541;998;E\n871541;77777;E\n", encoding="utf-8")
    out = await _call(_server(tmp_path, []), "kataster_oblast", {"csv_subor": str(f)})
    assert out["data"]["spolu"] == 2 and any("77777" in w for w in out["varovania"])


def test_csv_cap_constant_and_reader(tmp_path):
    f = tmp_path / "z.csv"
    f.write_text("871541,503\n871541,660/66,C\n", encoding="utf-8")
    assert oblast.read_csv_list(f) == [("871541", "503", "auto"), ("871541", "660/66", "C")]
    assert oblast.MAX_CSV == 100 and oblast.MAX_PARCELS == 5000 and oblast.MAX_AREA_KM2 == 4.0
