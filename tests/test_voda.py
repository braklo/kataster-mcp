"""Layer voda offline: real VÚVH answer for CHVO Žitný ostrov (fixture)."""

import json
from pathlib import Path

import pytest
from shapely.geometry import box

from kataster_mcp.sources import voda
from kataster_mcp.sources.layers import Target

FIX_CHVO = json.loads((Path(__file__).parent / "fixtures" / "vuvh_chvo_zitny_ostrov.json").read_text(encoding="utf-8"))


def _parcel(lon, lat, size=0.001):
    g = box(lon, lat, lon + size, lat + size)
    return Target(lat=lat + size / 2, lon=lon + size / 2, geom=g, vymera_m2=5000, register="C", cislo="1", ku_kod="800000")


def test_params_bbox_is_lat_lon_with_urn():
    p = voda.params(_parcel(17.419, 48.029))
    assert p["bbox"].startswith("48.0290000,17.4190000,") and p["bbox"].endswith("urn:ogc:def:crs:EPSG::4326")
    assert p["typeNames"] == "CHVO_2024"


def test_parcel_inside_chvo_has_full_share():
    rows = voda.parse_chvo(FIX_CHVO, _parcel(17.419, 48.029))
    assert rows == [{"nazov": "CHVO Žitný ostrov", "podiel": 1.0, "vymera_m2": 5000}]


def test_parcel_outside_chvo_in_the_box_is_dropped():
    assert voda.parse_chvo(FIX_CHVO, _parcel(19.30, 49.18)) == []


@pytest.mark.anyio
async def test_layer_always_says_pho_not_found_and_egms_guide():
    class Http:
        async def get_json(self, url, params=None):
            assert url == voda.URL
            return FIX_CHVO

    out = await voda.voda(Http(), _parcel(17.419, 48.029))
    assert out["v_chvo"] is True and out["ochranne_pasma_vodnych_zdrojov"]["stav"] == "nezistene"
    assert voda.EGMS_URL in out["egms"]["navod"][0] and "48.02950" in out["egms"]["navod"][0]


@pytest.fixture
def anyio_backend():
    return "asyncio"
