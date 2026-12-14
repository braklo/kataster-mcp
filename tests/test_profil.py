"""Terrain profile along a line, offline over the real WCS answer for E 503 (fixture)."""

import math
from itertools import pairwise

import httpx
import pytest

from kataster_mcp import profil
from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.server import create_server
from kataster_mcp.sources import dmr
from test_core import FakeTime, _call, _mock_http
from test_dmr import TIF


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _server(tmp_path, calls, gfi_ok=True):
    def handler(request: httpx.Request):
        if request.url.host == "inspirews.skgeodesy.sk" and "/el/" in request.url.path:
            calls.append("wcs")
            return httpx.Response(200, content=TIF, headers={"content-type": "image/tiff"})
        if request.url.host == "zbgisws.skgeodesy.sk":
            calls.append("gfi")
            return (httpx.Response(200, text="@DMR 5.0 Stretch.Pixel Value; 543.13; ") if gfi_ok
                    else httpx.Response(503))
        return httpx.Response(404)

    return create_server(PUBLIC_POLICY, data_dir=tmp_path / "d", limits_dir=tmp_path / "l",
                         http=_mock_http(PUBLIC_POLICY, handler, FakeTime()))


def _line_inside_fixture():
    a, (lon0, dlon, lat0, dlat) = dmr.read_geotiff(TIF)
    rows, cols = a.shape
    p1 = (lat0 + dlat * rows * 0.3, lon0 + dlon * cols * 0.3)
    p2 = (lat0 + dlat * rows * 0.7, lon0 + dlon * cols * 0.7)
    return [{"lat": p1[0], "lon": p1[1]}, {"lat": p2[0], "lon": p2[1]}]


def test_samples_are_even_and_end_at_the_last_point():
    pts = [(49.18, 19.31), (49.18, 19.32), (49.19, 19.32)]
    line, total = profil.samples_along(pts, 21)
    assert line[0][1:] == pts[0] and line[-1][1:] == pytest.approx(pts[-1])
    steps = [b[0] - a[0] for a, b in pairwise(line)]
    assert max(steps) - min(steps) < 1e-6 and total == pytest.approx(steps[0] * 20)


@pytest.mark.anyio
async def test_profile_aligned_to_gfi(tmp_path):
    calls = []
    out = (await _call(_server(tmp_path, calls), "kataster_profil", {"body": _line_inside_fixture(), "vzorky": 30}))
    data = out["data"]
    assert calls == ["wcs", "gfi"] and len(data["vzorky"]) == 30
    assert data["vzorky"][0]["vyska_m"] == pytest.approx(543.13, abs=0.05)  # GFI parsed to 0.1 m
    assert data["min_m"] <= data["max_m"] and data["stupanie_m"] >= 0 and data["klesanie_m"] >= 0
    assert {z["id"] for z in out["zdroje"]} == {dmr.SOURCE, "zbgis_dmr"}


@pytest.mark.anyio
async def test_profile_relative_when_alignment_fails(tmp_path):
    out = await _call(_server(tmp_path, [], gfi_ok=False), "kataster_profil", {"body": _line_inside_fixture()})
    assert out["data"]["vzorky"][0]["prevysenie_od_zaciatku_m"] == 0
    assert any("relative to the start" in w for w in out["varovania"])


@pytest.mark.anyio
@pytest.mark.parametrize("body, why", [
    ([{"lat": 49.18, "lon": 19.31}], "2 to"),
    ([{"lat": 49.18, "lon": 19.31}, {"lat": 49.18, "lon": 19.36}], "at most 3000 m"),
    ([{"lat": 52.5, "lon": 13.4}, {"lat": 52.5, "lon": 13.41}], "Slovakia"),
])
async def test_profile_limits(tmp_path, body, why):
    calls = []
    with pytest.raises(Exception, match=why):
        await _call(_server(tmp_path, calls), "kataster_profil", {"body": body})
    assert calls == []


def test_three_km_is_about_the_limit():
    _, total = profil.samples_along([(49.18, 19.31), (49.18, 19.31 + 3000 / (111320 * math.cos(math.radians(49.18))))], 2)
    assert total == pytest.approx(3000, abs=1)
