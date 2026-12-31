"""Shared boundary in kataster_skupina: only where the outlines of two parcels run next to each other. Synthetic shapes."""

import copy
import json
import math

import httpx
import pytest
from shapely import affinity
from shapely.geometry import Point, Polygon, box

from kataster_mcp import geo
from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.server import create_server
from kataster_mcp.skupina import MIN_SHARED_M, TOUCH_M, shared_boundary_m
from test_core import FakeTime, _call, _mock_http
from test_prekryv import E503, _at, _wgs

LAT = 49.0
_m = geo.to_metric(Point(1, 1), LAT)  # metres in one degree, the same as the measured code uses


def _deg(shape):
    return affinity.scale(shape, 1 / _m.x, 1 / _m.y, origin=(0, 0))


def both(a, b) -> tuple[float, float]:
    a, b = _deg(a), _deg(b)
    return shared_boundary_m(a, b, LAT), shared_boundary_m(b, a, LAT)


HOUSE = box(0, 0, 20, 20)


@pytest.mark.parametrize("other, metres", [
    (box(20, 0, 40, 20), 20.6),       # a whole side and 0.3 m of tolerance at both ends
    (box(20, 5, 40, 15), 10.6),       # a part of a side
    (box(20.2, 0, 40, 20), 20.2),     # a gap within the tolerance
    (box(20, 18, 40, 30), 2.6),       # a short common side stays, only a crossing needs MIN_ALONG_M
    (box(19.9, 18, 40, 30), 2.6),     # ... also with a small mismatch of the maps
    (box(20.4, 0, 40, 20), 0.0), (box(60, 0, 80, 20), 0.0)])
def test_neighbours_keep_their_length(other, metres):
    found = both(HOUSE, other)
    assert found == pytest.approx((metres, metres), abs=0.11)
    am, bm = HOUSE, other
    before = round(bm.buffer(TOUCH_M).intersection(am.boundary).length, 1)  # the measure up to 0.6.0
    assert shared_boundary_m(_deg(am), _deg(bm), LAT) == pytest.approx(before, abs=0.11)


def _corner(gap: float):
    """A parcel that meets the corner of HOUSE in one point, with the same gap in degrees on both sides."""
    turn = [math.radians(d) for d in (gap, 270 - gap)]
    a, b = ((20 + 50 * math.sin(t), 20 - 50 * math.cos(t)) for t in turn)
    return Polygon([(20, 20), a, (90, 90), b])


def test_limit_is_above_a_corner_touch():
    """The outlines of two right-angled corners are within the tolerance for TOUCH_M on either side of the point."""
    assert MIN_SHARED_M > 2 * TOUCH_M
    assert both(HOUSE, box(20, 20, 40, 40)) == (0, 0)


@pytest.mark.parametrize("gap, metres", [(90, 0), (60, 0), (45, 0), (30, 1.2), (20, 1.8)])
def test_corner_touch_by_the_gap(gap, metres):
    """Known limit: a narrow gap between the outlines makes a corner touch look like a short common side."""
    other = _corner(gap)
    assert HOUSE.intersection(other).area < 1e-6 and HOUSE.distance(other) < 1e-6
    assert both(HOUSE, other) == pytest.approx((metres, metres), abs=0.11)


def test_two_common_sides_and_a_filled_hole():
    ring = Polygon(HOUSE.exterior, [box(5, 5, 15, 15).exterior])
    assert both(ring, box(5, 5, 15, 15)) == pytest.approx((40, 40), abs=0.1)
    corner = Polygon([(20, 0), (30, 0), (30, 30), (0, 30), (0, 20), (20, 20)])  # L-shaped neighbour
    assert both(HOUSE, corner) == pytest.approx((40.6, 40.6), abs=0.11)


def test_parcel_inside_another():
    assert both(HOUSE, box(5, 5, 15, 15)) == (0, 0)
    assert both(HOUSE, box(0.4, 0.4, 19.6, 19.6)) == (0, 0)
    assert both(HOUSE, box(0, 5, 10, 15)) == pytest.approx((10.6, 10.6), abs=0.11)  # it meets one side
    assert both(HOUSE, box(0, 0, 10, 10)) == pytest.approx((20.6, 20.6), abs=0.11)  # it fills a corner
    assert both(HOUSE, box(17.8, 9, 19.8, 11)) == pytest.approx((2.3, 2.3), abs=0.2)  # a short side within the tolerance
    assert both(HOUSE, HOUSE) == pytest.approx((80, 80), abs=0.1)


@pytest.mark.parametrize("degrees", [90, 60, 45, 30, 20, 15, 12, -12, -30])
def test_crossing_outlines_share_nothing(degrees):
    """A straight edge through the middle of the right side; at 12 degrees it stays within the tolerance for 2.9 m."""
    beyond = affinity.rotate(box(20, -100, 200, 120), degrees, origin=(20, 10))
    assert both(HOUSE, beyond) == (0, 0)


def test_very_sharp_crossing_runs_along():
    a, b = both(HOUSE, affinity.rotate(box(20, -100, 200, 120), 5, origin=(20, 10)))
    assert a == b == pytest.approx(6.9, abs=0.11) and a == round(a, 1)


def test_crossing_strip_and_corner():
    assert both(HOUSE, box(-10, 8, 30, 12)) == (0, 0)
    assert both(HOUSE, box(10, 10, 30, 30)) == (0, 0)


def test_start_of_both_outlines_in_a_crossing():
    """Both rings start right where they cross; the two halves of the outline are still one crossing."""
    ring = Polygon([(20, 10), (20, 20), (0, 20), (0, 0), (20, 0)])
    other = Polygon([(20, 10), (30, 10), (30, 30), (10, 30), (10, 10)])
    assert both(ring, other) == (0, 0)
    slope = 30 * math.tan(math.radians(15))  # a flat crossing: either half alone is longer than the limit
    other = Polygon([(20, 10), (20 + slope, 40), (60, 40), (60, -20), (20 - slope, -20)])
    assert both(ring, other) == (0, 0)


def test_every_parcel_has_its_own_length():
    """Metres of the outline of the first parcel: the ragged side of the neighbour is longer than our straight one."""
    ragged = Polygon([(20.2 * (i % 2) + 20 * (1 - i % 2), i / 2) for i in range(41)] + [(40, 20), (40, 0)])
    a, b = both(HOUSE, ragged)
    assert a == pytest.approx(20.6, abs=0.3) and b == pytest.approx(22.1, abs=0.3) and b - a > 0.8


def test_overlap_with_a_common_side():
    """Only the common side counts, not the outline inside the other parcel nor the place where they cross."""
    assert both(HOUSE, box(10, 0, 30, 20)) == pytest.approx((21.2, 21.2), abs=0.11)  # 10.6 on two sides
    assert both(HOUSE, box(10, 0, 30, 12)) == pytest.approx((10.6, 10.6), abs=0.11)


def test_mismatch_of_the_maps_along_a_side():
    """The side of the other map swings around ours within the tolerance: one long shared side, not crossings."""
    other = Polygon([(20.1, 0), (40, 0), (40, 20), (19.9, 20)])
    assert both(HOUSE, other) == pytest.approx((20.4, 20.4), abs=0.25)


def test_seen_from_both_sides_or_from_none():
    """A tip that only one outline sees long enough is no shared boundary for either parcel."""
    for tip in (0.05, 0.1, 0.2, 0.3, 0.4):
        a, b = both(HOUSE, Polygon([(20 + tip, 10), (30, 9), (30, 11)]))
        assert (a >= MIN_SHARED_M) == (b >= MIN_SHARED_M), (tip, a, b)


# --- the answer of the tool

@pytest.fixture
def anyio_backend():
    return "asyncio"


def _feature(name: str, shape) -> dict:
    reg, number = name.split()
    ft = copy.deepcopy(E503["features"][0])
    ft["geometry"] = json.loads(json.dumps(_wgs(shape).__geo_interface__))
    ft["properties"] |= {"label": number, "nationalCadastralReference": f"871541_{number}.{reg}"}
    return ft


async def _group(tmp_path, parcels: dict, given: list[str], **args) -> dict:
    """The mock answers a query by number with that parcel, and a query by area with all of the same register."""
    def handler(req: httpx.Request):
        cql = req.url.params.get("CQL_FILTER", "")
        reg = "E" if "cp_uo" in req.url.path else "C"
        hits = [_feature(n, g) for n, g in parcels.items()
                if n[0] == reg and (cql.startswith("BBOX") or f"871541_{n[2:]}.{reg}'" in cql)]
        return httpx.Response(200, json={**E503, "features": hits})
    s = create_server(PUBLIC_POLICY, data_dir=tmp_path / "data", limits_dir=tmp_path / "limity",
                      http=_mock_http(PUBLIC_POLICY, handler, FakeTime()))
    out = await _call(s, "kataster_skupina", {"parcely": [{"ku": "871541", "cislo": n} for n in given], **args})
    return out["data"]


def _shared(data: dict, field: str = "hranici_s") -> dict:
    return {r["parcela"][7:]: {h["parcela"][7:]: h["spolocna_hranica_m"] for h in r[field]} for r in data["parcely"]}


@pytest.mark.anyio
async def test_parcel_inside_another_is_an_overlap_not_a_neighbour(tmp_path):
    parcels = {"E 1": _at(0, 0, 100, 50), "C 2": _at(10, 10, 30, 30), "C 3": _at(30, 10, 50, 30)}
    data = await _group(tmp_path, parcels, list(parcels))
    assert _shared(data) == {"E 1": {}, "C 2": {"C 3": pytest.approx(20.6, rel=0.01)}, "C 3": {"C 2": pytest.approx(20.6, rel=0.01)}}
    over = {r["parcela"][7:]: {o["parcela"][7:] for o in r.get("prekryva_sa_s", [])} for r in data["parcely"]}
    assert over == {"E 1": {"C 2", "C 3"}, "C 2": {"E 1"}, "C 3": {"E 1"}}
    assert data["pocet_suvislych_celkov"] == 1  # they lie over each other, so it is one block without a shared boundary


@pytest.mark.anyio
async def test_blocks_do_not_depend_on_the_shared_boundary(tmp_path):
    parcels = {"E 1": _at(0, 0, 40, 40), "C 2": _at(30, 30, 70, 70), "C 3": _at(10, 10, 15, 15), "C 4": _at(200, 0, 220, 20)}
    data = await _group(tmp_path, parcels, list(parcels))
    assert _shared(data) == {"E 1": {}, "C 2": {}, "C 3": {}, "C 4": {}} and data["pocet_suvislych_celkov"] == 2


@pytest.mark.anyio
async def test_neighbours_from_the_map(tmp_path):
    """susedia is measured the same way: a parcel drawn inside this one is not its neighbour."""
    parcels = {"C 1": _at(0, 0, 40, 40), "C 2": _at(40, 0, 60, 40), "C 3": _at(10, 10, 20, 20), "C 4": _at(40.1, 40.1, 60, 60)}
    data = await _group(tmp_path, parcels, ["C 1"], susedia=True)
    assert _shared(data, "susedia")["C 1"] == {"C 2": pytest.approx(40.6, rel=0.01)}
    data = await _group(tmp_path, parcels, ["C 3"], susedia=True)
    assert _shared(data, "susedia") == {"C 3": {}}
