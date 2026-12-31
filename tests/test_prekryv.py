"""Overlapping parcels in kataster_skupina (register C over E): who overlaps whom, the common area and the land covered.
Offline; every parcel is an invented shape drawn in S-JTSK metres and sent back the way the WFS sends it."""

import copy
import json

import httpx
import pytest
import shapely
from shapely.geometry import Polygon, box

from kataster_mcp import geo, sjtsk
from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.server import create_server
from kataster_mcp.skupina import overlap_m2, overlaps
from test_core import FIX, FakeTime, _call, _mock_http

E0, N0 = -401700.0, -1180150.0
E503 = json.loads((FIX / "wfs_e503.json").read_text(encoding="utf-8"))
NEW = {"prekryva_sa_s", "plocha_zjednotenia_m2_odhad"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _at(x0: float, y0: float, x1: float, y1: float) -> Polygon:
    return box(E0 + x0, N0 + y0, E0 + x1, N0 + y1)


def _wgs(shape):
    return shapely.transform(shape, lambda xy: [sjtsk.to_wgs84(e, n)[::-1] for e, n in xy])


def _server(tmp_path, parcels: dict[str, tuple], calls: list | None = None):
    """parcels: 'C 1' -> (shape in S-JTSK, official area)."""
    def handler(req: httpx.Request):
        if calls is not None:
            calls.append(req)
        cql = req.url.params.get("CQL_FILTER", "")
        for name, (shape, area) in parcels.items():
            reg, number = name.split()
            if f"871541_{number}.{reg}'" in cql:
                fc = copy.deepcopy(E503)
                [ft] = fc["features"]
                ft["geometry"] = json.loads(json.dumps(_wgs(shape).__geo_interface__))
                ft["properties"] |= {"label": number, "nationalCadastralReference": f"871541_{number}.{reg}"}
                ft["properties"]["areaValue"]["value"] = area
                return httpx.Response(200, json=fc)
        return httpx.Response(200, json={"type": "FeatureCollection", "features": []})

    return create_server(PUBLIC_POLICY, data_dir=tmp_path / "data", limits_dir=tmp_path / "limity",
                         http=_mock_http(PUBLIC_POLICY, handler, FakeTime()))


async def _group(tmp_path, parcels: dict[str, tuple], calls: list | None = None, **labels) -> dict:
    given = [{"ku": "871541", "cislo": name, **({"stitok": labels[name.replace(" ", "")]} if name.replace(" ", "") in labels else {})}
             for name in parcels]
    return await _call(_server(tmp_path, parcels, calls), "kataster_skupina", {"parcely": given})


def _over(out: dict) -> dict:
    return {r["parcela"][7:]: {o["parcela"][7:]: o["plocha_m2_odhad"] for o in r["prekryva_sa_s"]}
            for r in out["data"]["parcely"] if "prekryva_sa_s" in r}


def _warned(out: dict) -> list[str]:
    return [w for w in out["varovania"] if "lie over each other" in w]


# --- what is an overlap

@pytest.mark.parametrize("a, b, m2", [
    (_at(0, 0, 40, 20), _at(30, 0, 70, 20), 200), (_at(0, 0, 40, 20), _at(40, 0, 70, 20), 0),
    (_at(0, 0, 40, 20), _at(40, 20, 70, 40), 0), (_at(0, 0, 40, 20), _at(50, 0, 70, 20), 0),
    (_at(0, 0, 40, 200), _at(38.1, 0, 70, 200), 0), (_at(0, 0, 40, 200), _at(37.9, 0, 70, 200), 420),
    (_at(0, 0, 40, 20), _at(10, 5, 20, 15), 100), (_at(0, 0, 40, 20), _at(0, 0, 40, 20), 800),
    (_at(0, 0, 200, 20), _at(0, 9, 200, 10), 200), (_at(0, 0, 200, 20), _at(0, 19.4, 200, 20.6), 120),
    (_at(0, 0, 200, 20), _at(0, 19.6, 200, 20.6), 0), (_at(0, 0, 40, 20), _at(39.5, 0, 40.2, 0.5), 0.25)],
    ids=["overlap", "common boundary", "corner", "apart", "strip of 1.9 m", "strip of 2.1 m", "inside", "same land",
         "narrow parcel inside", "half of a narrow one", "less than half of a narrow one", "most of a tiny one"])
def test_overlap_of_two(a, b, m2):
    assert overlap_m2(a, b) == pytest.approx(overlap_m2(b, a)) == pytest.approx(m2)


def test_two_narrow_strips_are_not_one_wide():
    comb = shapely.union_all([_at(0, 0, 40, 1), _at(0, 5, 40, 6), _at(0, 0, 1, 6)])
    assert overlap_m2(comb, _at(20, -50, 90, 50)) == 0
    assert overlap_m2(comb, _at(10, -50, 90, 50)) == pytest.approx(60)  # more than half of the comb


def test_tiny_overlap_is_not_rounded_to_nothing():
    assert overlaps({"a": _at(0, 0, 40, 20), "b": _at(39.5, 0, 40, 0.5)}) == {("a", "b"): 1}


# --- the conversion

def test_area_in_sjtsk_is_exact_and_survives_a_crossed_ring():
    assert geo.to_sjtsk(_wgs(_at(0, 0, 200, 100))).area == pytest.approx(20000, rel=1e-6)
    crossed = _wgs(Polygon([(E0, N0), (E0 + 10, N0 + 10), (E0 + 10, N0), (E0, N0 + 10)]))
    fixed = geo.to_sjtsk(crossed)
    assert fixed.is_valid and fixed.area == pytest.approx(50, rel=1e-6)
    ring = _at(0, 0, 100, 100).difference(_at(40, 40, 60, 60))
    assert geo.to_sjtsk(_wgs(ring)).area == pytest.approx(9600, rel=1e-6)


def test_real_parcel_agrees_with_its_official_area():
    [ft] = E503["features"]
    assert geo.to_sjtsk(geo.parcel_shape(ft["geometry"])).area == pytest.approx(ft["properties"]["areaValue"]["value"], rel=0.003)


# --- the answer

@pytest.mark.anyio
async def test_overlap_is_named_at_both_parcels(tmp_path):
    calls: list = []
    out = await _group(tmp_path, {"C 1": (_at(0, 0, 40, 20), 801), "E 2": (_at(30, 0, 70, 20), 799)}, calls)
    assert _over(out) == {"C 1": {"E 2": 200}, "E 2": {"C 1": 200}}
    assert out["data"]["spolu_vymera_m2"] == 1600 and out["data"]["plocha_zjednotenia_m2_odhad"] == 1400
    [w] = _warned(out)
    assert "871541 C 1 and 871541 E 2 (about 200 m2)" in w and "more than once" in w and "not an official area" in w
    assert "a mismatch of the C and E maps can be reported as an overlap too" in w
    assert len(calls) == 2


@pytest.mark.anyio
@pytest.mark.parametrize("second", [_at(40, 0, 70, 20), _at(38.5, 0, 70, 20), _at(60, 0, 70, 20)],
                         ids=["common boundary", "mismatch of the maps", "apart"])
async def test_answer_without_an_overlap_is_as_before(tmp_path, second):
    out = await _group(tmp_path, {"C 1": (_at(0, 0, 40, 20), 800), "E 2": (second, 600)})
    assert not NEW & (set(out["data"]) | {k for r in out["data"]["parcely"] for k in r}) and _warned(out) == []
    assert set(out["data"]) == {"parcely", "spolu_vymera_m2", "pocet_suvislych_celkov"} and out["data"]["spolu_vymera_m2"] == 1400


@pytest.mark.anyio
async def test_parcel_inside_another(tmp_path):
    out = await _group(tmp_path, {"E 1": (_at(0, 0, 100, 50), 5000), "C 2": (_at(10, 10, 30, 30), 400)})
    assert _over(out) == {"E 1": {"C 2": 400}, "C 2": {"E 1": 400}}
    assert out["data"]["spolu_vymera_m2"] == 5400 and out["data"]["plocha_zjednotenia_m2_odhad"] == 5000


@pytest.mark.anyio
async def test_three_parcels_over_each_other(tmp_path):
    """The land common to all three is counted once; the sum of the pairs could not tell that."""
    out = await _group(tmp_path, {"E 1": (_at(0, 0, 30, 10), 300), "C 2": (_at(10, 0, 40, 10), 300), "C 3": (_at(20, 0, 50, 10), 300)})
    assert _over(out) == {"E 1": {"C 2": 200, "C 3": 100}, "C 2": {"E 1": 200, "C 3": 200}, "C 3": {"E 1": 100, "C 2": 200}}
    assert out["data"]["plocha_zjednotenia_m2_odhad"] == 500 and len(_warned(out)) == 1


@pytest.mark.anyio
async def test_parcel_apart_belongs_to_the_land_covered_but_overlaps_nobody(tmp_path):
    out = await _group(tmp_path, {"E 1": (_at(0, 0, 30, 10), 300), "C 2": (_at(10, 0, 40, 10), 300), "C 3": (_at(100, 0, 120, 10), 200)})
    assert set(_over(out)) == {"E 1", "C 2"} and out["data"]["plocha_zjednotenia_m2_odhad"] == 600


@pytest.mark.anyio
async def test_warning_names_a_few_pairs_and_the_rows_have_all(tmp_path):
    parcels = {f"C {n}": (_at(n, 0, n + 30, 10), 300) for n in range(1, 5)} | {"E 9": (_at(0, 0, 40, 10), 400)}
    out = await _group(tmp_path, parcels)
    [w] = _warned(out)
    assert w.count(" and 871541 ") == 5 and "and 5 more pair(s)" in w
    assert all(len(v) == 4 for v in _over(out).values()) and len(_over(out)) == 5


@pytest.mark.anyio
async def test_sums_by_label_stay_official(tmp_path):
    out = await _group(tmp_path, {"C 1": (_at(0, 0, 40, 20), 801), "E 2": (_at(30, 0, 70, 20), 799)}, C1="a", E2="a")
    assert out["data"]["podla_stitkov"] == [{"stitok": "a", "pocet_parciel": 2, "vymera_m2": 1600}] and len(_warned(out)) == 1


@pytest.mark.anyio
async def test_reference_and_repeated_parcels_make_no_overlap(tmp_path):
    parcels = {"C 1": (_at(0, 0, 40, 20), 800), "E 2": (_at(30, 0, 70, 20), 800)}
    one, two = ({"ku": "871541", "cislo": name} for name in parcels)
    out = await _call(_server(tmp_path, parcels), "kataster_skupina", {"parcely": [one, one], "referencne": [two]})
    assert _over(out) == {} and _warned(out) == [] and "plocha_zjednotenia_m2_odhad" not in out["data"]
