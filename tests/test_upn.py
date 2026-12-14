"""Land-use plan layer `upn` (offline replay of real answers captured 2026-12-12)."""
import json
from pathlib import Path

import httpx
import pytest
from shapely.geometry import box
from test_core import FakeTime, _mock_http

from kataster_mcp import geo
from kataster_mcp.envelope import KatasterError
from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.sources import layers as L
from kataster_mcp.sources import upn

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _replay(name):
    """Answers in the captured order; the request must go to the same host and path."""
    log = iter(json.loads((FIX / f"upn_{name}.json").read_text(encoding="utf-8")))
    seen = []

    def handler(req: httpx.Request):
        rec = next(log)
        want = httpx.URL(rec["url"])
        assert (req.url.host, req.url.path) == (want.host, want.path)
        seen.append(req.url)
        return httpx.Response(rec["status"], text=rec["body"], headers={"content-type": "application/json"})
    return _mock_http(PUBLIC_POLICY, handler, FakeTime()), seen


def _box(lon, lat):
    g = box(lon - 0.0005, lat - 0.0003, lon + 0.0005, lat + 0.0003)
    return L.Target(lat=lat, lon=lon, geom=g, vymera_m2=round(geo.to_metric(g, lat).area))


@pytest.mark.anyio
async def test_no_digital_plan_gives_documents_and_the_plain_statement():
    http, seen = _replay("vysny_kubin_e503")
    g = box(19.3185, 49.1785, 19.3195, 49.1792)
    o = await upn.upn(http, L.Target(lat=49.17887, lon=19.31914, geom=g, vymera_m2=1000))
    assert o["obec"] == "Vyšný Kubín" and o["kraj"] == "Žilinský" and o["pocet_upd"] == 2
    assert len(o["upd"]) == 2 and all(u["url"].startswith("https://www.stavebnyurad.info/") for u in o["upd"])
    assert o["funkcne_plochy"] == [] and o["stav"] == upn.NONE and o["poznamka"] == upn.NOTE
    assert [z["zdroj"] for z in o["prehladane_zdroje"]] == ["ÚÚPV"] and len(seen) == 2  # no regional query outside BSK/BBSK
    assert upn.warnings(o) is None


@pytest.mark.anyio
async def test_uupv_digital_plan_with_regulations_and_nc_licence():
    http, _ = _replay("zarnov")
    o = await upn.upn(http, _box(20.92, 48.58))
    (row,) = o["funkcne_plochy"]
    assert row["licencia"] == upn.LIC_NC and row["funkcia"] == "produkčná vegetácia" and row["kod"] == "2/_/34"
    assert row["regulativy"]["RZ_max"] == 0 and row["regulativy"]["RVeP_min"] == 95 and row["podiel"] == pytest.approx(1.0)
    assert "SCH_PFC" in row["atributy"] and "stav" not in o
    assert "CC BY-NC" in upn.warnings(o)


@pytest.mark.anyio
async def test_bsk_regional_plan():
    http, seen = _replay("pezinok")
    o = await upn.upn(http, _box(17.266, 48.289))
    bsk = [r for r in o["funkcne_plochy"] if r["zdroj"].startswith("BSK")]
    assert bsk and bsk[0]["funkcia"] == "plocha obytného prostredia" and bsk[0]["kod"] == 100 and bsk[0]["licencia"] == upn.LIC_BY
    assert bsk[0]["regulativy"]["stav"] == "existujúci" and sum(r.get("podiel", 0) for r in bsk) == pytest.approx(1.0, abs=0.01)
    assert any(u.host == "gis.region-bsk.sk" for u in seen)


@pytest.mark.anyio
async def test_bbsk_regional_plan_in_one_wfs_1_1_request():
    http, seen = _replay("banska_bystrica")
    o = await upn.upn(http, _box(19.146, 48.736))
    bb = [r for r in o["funkcne_plochy"] if r["zdroj"].startswith("BBSK")]
    assert bb and bb[0]["funkcia"] == "Obytné plochy" and bb[0]["licencia"] == upn.LIC_BY
    q = [u for u in seen if u.path.endswith("/bbsk/wfs")]
    assert len(q) == 1 and q[0].params["version"] == "1.1.0"
    assert q[0].params["CQL_FILTER"].count("INTERSECTS") == len(upn.BBSK_LAYERS)


@pytest.mark.anyio
async def test_a_failing_regional_source_is_reported_not_fatal():
    log = iter(json.loads((FIX / "upn_pezinok.json").read_text(encoding="utf-8")))

    def handler(req):
        rec = next(log)
        if req.url.host == "gis.region-bsk.sk":
            return httpx.Response(503)
        return httpx.Response(rec["status"], text=rec["body"], headers={"content-type": "application/json"})
    o = await upn.upn(_mock_http(PUBLIC_POLICY, handler, FakeTime()), _box(17.266, 48.289))
    assert o["chyby_zdrojov"][0]["zdroj"] == "BSK" and "BSK" in upn.warnings(o)


@pytest.mark.anyio
async def test_outside_slovakia_is_not_found():
    http = _mock_http(PUBLIC_POLICY, lambda r: httpx.Response(200, json={"features": []}), FakeTime())
    with pytest.raises(KatasterError) as e:
        await upn.upn(http, L.Target(lat=48.2, lon=16.3))
    assert e.value.kind == "not_found"


def test_point_query_params():
    t = L.Target(lat=48.289, lon=17.266)
    assert upn.bsk_params(t)["geometryType"] == "esriGeometryPoint"
    assert upn.wfs_params("x", "y")["srsName"] == "EPSG:4326"
    assert "upn" in L.LAYERS and not L.LAYERS["upn"].parcel_only
