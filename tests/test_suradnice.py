"""S-JTSK <-> WGS84. Reference: corner of E 503 (k.ú. 871541) as ÚGKK INSPIRE WFS returns it in EPSG:5514
and EPSG:4258 (2026-12-12); PROJ cs2cs agrees within 5 cm."""

import math

import pytest

from kataster_mcp import sjtsk
from kataster_mcp.envelope import KatasterError
from kataster_mcp.suradnice import convert
from test_core import _call
from test_osoba import _offline

E, N = -401701.84761331, -1180154.23584744
LAT, LON = 49.1798573, 19.31644321


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _dist_m(lat1, lon1, lat2, lon2):
    return math.hypot((lat1 - lat2) * 111_200, (lon1 - lon2) * 111_200 * math.cos(math.radians(lat1)))


def test_sjtsk_to_wgs84_matches_reference():
    lat, lon = sjtsk.to_wgs84(E, N)
    assert _dist_m(lat, lon, LAT, LON) < 0.2


def test_wgs84_to_sjtsk_matches_reference():
    e, n = sjtsk.from_wgs84(LAT, LON)
    assert math.hypot(e - E, n - N) < 0.2


@pytest.mark.parametrize("a,b", [(E, N), (N, E), (-E, -N), (-N, -E)])
def test_sjtsk_any_form_is_detected(a, b):
    out = convert(a, b)
    assert out["vstup"] == "sjtsk" and _dist_m(out["wgs84"]["lat"], out["wgs84"]["lon"], LAT, LON) < 0.2
    assert out["sjtsk_yx"] == {"y": round(-E, 2), "x": round(-N, 2)}


def test_wgs84_lon_lat_order_is_recognised():
    out = convert(LON, LAT)
    assert out["vstup"] == "wgs84" and "poznamka" in out
    assert math.hypot(out["sjtsk_epsg5514"]["x"] - E, out["sjtsk_epsg5514"]["y"] - N) < 0.2


@pytest.mark.parametrize("a,b", [(0, 0), (52.5, 13.4), (E, -N)])
def test_outside_slovakia_or_mixed_signs_is_refused(a, b):
    with pytest.raises(KatasterError):
        convert(a, b)


@pytest.mark.anyio
async def test_tool_returns_all_forms(tmp_path):
    out = await _call(_offline(tmp_path), "kataster_suradnice", {"a": LAT, "b": LON})
    assert {"wgs84", "sjtsk_epsg5514", "sjtsk_yx"} <= out["data"].keys()
    assert any("1 m" in w for w in out["varovania"])
