"""Scale of the local conversion from degrees to metres (geo.to_metric), checked against another program and another
projection, never against its own formula. Offline; every parcel and line is an invented shape in S-JTSK metres."""

import io
import json
from types import SimpleNamespace

import numpy as np
import pytest
import shapely
from PIL import Image
from shapely.geometry import LineString, Point, box

from kataster_mcp import adresa, geo, profil, render, sjtsk, skupina
from kataster_mcp.sources import dmr, pasma, susedia, zbgis
from test_core import FIX

# Geodesic lengths of 0.01 degree from PROJ 9.9.1: geod -I +ellps=WGS84 -f %.3f, around lat, lon
PLACES = {"south": (47.76, 18.13, 749.708, 1111.857), "centre": (48.74, 19.15, 735.519, 1112.047),
          "north": (49.41, 19.48, 725.693, 1112.177), "east": (48.99, 22.15, 731.864, 1112.095)}
E0, N0 = -401700.0, -1180150.0
SQUARE = box(E0, N0, E0 + 100, N0 + 100)
LAT = sjtsk.to_wgs84(E0, N0)[0]


def _wgs(shape):
    return shapely.transform(shape, lambda xy: [sjtsk.to_wgs84(e, n)[::-1] for e, n in xy])


def _between(a: tuple, b: tuple, lat0: float) -> float:
    return geo.to_metric(Point(a[1], a[0]), lat0).distance(geo.to_metric(Point(b[1], b[0]), lat0))


@pytest.fixture
def anyio_backend():
    return "asyncio"


# --- the scale

@pytest.mark.parametrize("lat, lon, east, north", PLACES.values(), ids=PLACES)
def test_both_directions_agree_with_geod(lat, lon, east, north):
    """The constants used before were off by 0.2 % (east) and 0.6 % (north)."""
    assert _between((lat, lon), (lat, lon + 0.01), lat) == pytest.approx(east, rel=2e-6)
    assert _between((lat - 0.005, lon), (lat + 0.005, lon), lat) == pytest.approx(north, rel=2e-6)


@pytest.mark.parametrize("lat, lon", [p[:2] for p in PLACES.values()], ids=PLACES)
def test_areas_and_lengths_agree_with_sjtsk(lat, lon):
    e, n = sjtsk.from_wgs84(lat, lon)
    shape = geo.to_metric(_wgs(box(e, n, e + 200, n + 100)), lat)
    assert shape.area == pytest.approx(20000, rel=5e-4) and shape.length == pytest.approx(600, rel=3e-4)


def test_real_parcel_agrees_with_its_official_area():
    [ft] = json.loads((FIX / "wfs_e503.json").read_text(encoding="utf-8"))["features"]
    shape = geo.parcel_shape(ft["geometry"])
    assert geo.to_metric(shape, shape.centroid.y).area == pytest.approx(ft["properties"]["areaValue"]["value"], rel=0.003)


def test_one_scale_for_the_whole_shape():
    """The scale is of the given latitude, not of each vertex, so a point on a line stays on it."""
    line, mid = LineString([(19.0, 48.0), (19.4, 49.0)]), Point(19.2, 48.5)
    assert geo.to_metric(line, 48.5).distance(geo.to_metric(mid, 48.5)) < 1e-6
    assert geo.to_metric(line, 48.0).length != pytest.approx(geo.to_metric(line, 49.0).length, rel=1e-4)


def test_shares_do_not_depend_on_the_scale():
    part = _wgs(box(E0 - 50, N0, E0 + 25, N0 + 40))
    assert geo.share(part, _wgs(SQUARE)) == pytest.approx(0.1, rel=2e-5)


# --- what is told in metres, and where a limit decides

def _zone(gap: float) -> dict:
    """A power line of 110 kV (zone 15 m) running east to west, its axis so far north of the parcel."""
    line = _wgs(LineString([(E0 - 50, N0 + 100 + gap), (E0 + 150, N0 + 100 + gap)]))
    return pasma.reach({"sirka_m": 15}, geo.to_metric(line, LAT), geo.to_metric(_wgs(SQUARE), LAT))


def test_zone_reaches_the_parcel_only_when_it_really_does():
    assert _zone(14.95)["zasahuje"] is True and _zone(15.05) == {"zasahuje": False, "plocha_zasahu_m2": 0.0}
    assert _zone(5)["plocha_zasahu_m2"] == pytest.approx(1000, abs=1)


def _line(gap: float, kind: dict) -> dict:
    geom = _wgs(LineString([(E0 - 50, N0 + 100 + gap), (E0 + 150, N0 + 100 + gap)]))
    return zbgis.summarize({"a": {"attrs": kind, "geom": geom}}, _wgs(SQUARE), LAT, True)


def test_line_objects_are_measured_and_limited_in_real_metres():
    street = {"DIGEST kód": "AP030", "Typ cesty": "Ulica"}
    assert _line(5.9, street)["pristup"]["susedi_s_cestou"] is True
    near = _line(6.1, street)
    assert near["pristup"]["susedi_s_cestou"] is False and near["liniove_objekty"][0]["vzdialenost_m"] == 6.1
    assert len(_line(49.9, street)["liniove_objekty"]) == 1 and _line(50.1, street)["liniove_objekty"] == []
    assert _line(-50, street)["liniove_objekty"][0]["dlzka_na_parcele_m"] == 100.0


def test_boundaries_and_distances_of_parcels():
    a, b, far = (_wgs(box(E0 + x, N0, E0 + x + 80, N0 + 200)) for x in (0, 80, 580))
    assert skupina.shared_boundary_m(a, b, LAT) == pytest.approx(200.6, abs=0.15)  # 0.3 m of tolerance at both ends
    assert geo.to_metric(a, LAT).distance(geo.to_metric(far, LAT)) == pytest.approx(500, abs=0.1)
    other = {"oznacenie": "x", "geometria": b.__geo_interface__}
    assert susedia.neighbours(a, "own", [other], LAT)["x"] == pytest.approx(201, abs=0.2)
    lat, lon = sjtsk.to_wgs84(E0 + 40, N0 + 120)
    assert adresa.boundary_distance_m({"geometria": a.__geo_interface__}, lat, lon) == pytest.approx(40, abs=0.02)
    assert adresa.boundary_distance_m({"geometria": _wgs(box(E0, N0 - 300, E0 + 900, N0)).__geo_interface__}, lat, lon) \
        == pytest.approx(120, abs=0.05)


@pytest.mark.parametrize("lat, lon, east, north", PLACES.values(), ids=PLACES)
def test_length_of_a_profile(lat, lon, east, north):
    assert profil.samples_along([(lat, lon), (lat, lon + 0.01)], 2)[1] == pytest.approx(east, abs=0.01)
    assert profil.samples_along([(lat - 0.005, lon), (lat + 0.005, lon)], 2)[1] == pytest.approx(north, abs=0.01)


@pytest.mark.parametrize("rise_east, rise_north", [(100, 0), (0, 100)])
def test_slope_of_a_parcel(rise_east, rise_north):
    """A grid of 0.00002 (east) by 0.00001 degree at the centre place, rising 1 m per metre: exactly 100 %."""
    lat, lon, east, north = PLACES["centre"]
    rows, cols = np.mgrid[0:60, 0:60].astype(float)
    z = 500 + cols * 2 * east / 1000 * rise_east / 100 - rows * north / 1000 * rise_north / 100
    inside = np.zeros_like(z, dtype=bool)
    inside[8:-8, 8:-8] = True
    out = dmr.slope_stats(z, (lon, 2e-5, lat, -1e-5), inside, None)
    assert out["sklon_celkovy_pct"] == 100.0 and out["sklon_priemer_pct"] == 100.0


def test_height_grid_is_shrunk_by_its_real_size():
    """1 m cells, at most a million of them: the side of the box with its margin decides."""
    lat, lon, east, north = PLACES["centre"]

    def side(m):
        dlon, dlat = 0.01 * m / east / 2 - dmr.PAD_DEG, 0.01 * m / north / 2 - dmr.PAD_DEG
        return dmr.scale_for((lon - dlon, lat - dlat, lon + dlon, lat + dlat))

    assert side(999) is None and side(1001) == 0.999 and side(2000) == pytest.approx(0.5, abs=0.0011)


def test_margin_of_the_line_object_picture():
    lat, lon, east, north = PLACES["centre"]
    (minx, miny, maxx, maxy), *_ = zbgis.frame((lon, lat, lon, lat), lat, 50)
    assert (maxx - minx) / 0.01 * east == pytest.approx(100, abs=0.01)
    assert (maxy - miny) / 0.01 * north == pytest.approx(100, abs=0.01)


@pytest.mark.anyio
@pytest.mark.parametrize("north_m, known", [(14, True), (20, False)])
async def test_drawn_band_of_a_known_motorway_is_not_taken_too_wide(north_m, known):
    """Pixels up to 15 m from its axis belong to it; to the north, where a degree is longest, not one farther away."""
    lat, lon, _, north = PLACES["centre"]
    axis = lat + 0.01 * 60 / north
    parcel = box(lon - 0.001, lat - 0.001, lon + 0.001, lat)
    b, w, h, px = zbgis.frame(parcel.bounds, lat, zbgis.FAR_M, None)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    img.putpixel((w // 2, int((b[3] - axis - 0.01 * north_m / north) / px)), (255, 0, 0, 255))
    png = io.BytesIO()
    img.save(png, "PNG")

    class Http:
        async def get(self, url, params):
            return SimpleNamespace(headers={"content-type": "image/png"}, content=png.getvalue())

    motorway = {"a": {"geom": LineString([(lon - 0.01, axis), (lon + 0.01, axis)])}}
    t = SimpleNamespace(geom=parcel, lat=lat)
    done, _ = await zbgis._scan(Http(), t, b, w, h, px, zbgis.FAR_LAYER, 0, (52, 102), motorway, zbgis.FAR_COVER_M)
    assert done is known


def test_scale_told_with_the_map():
    lat, lon, east, _ = PLACES["centre"]
    f = render.Frame((lon - 0.001, lat - 0.001, lon + 0.001, lat + 0.001))
    assert f.metres_per_px * f.width == pytest.approx((f.maxx - f.minx) / 0.01 * east, rel=2e-6)
