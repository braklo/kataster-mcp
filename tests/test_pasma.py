"""Protection zones of roads and power lines (offline)."""
import pytest
from shapely.geometry import LineString, box
from test_siete import GFI, _target

from kataster_mcp import vrstvy
from kataster_mcp.cache import Cache
from kataster_mcp.envelope import KatasterError
from kataster_mcp.sources import layers as L
from kataster_mcp.sources import pasma, zbgis


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize("kv,width", [(None, None), (0.4, None), (1, 10), (22, 10), (35, 10), (35.1, 15), (110, 15),
                                      (220, 20), (400, 25), (750, 35)])
def test_power_line_widths_by_voltage(kv, width):
    assert pasma.power_width(kv) == width


@pytest.mark.parametrize("number,typ,cls", [
    ("D1", "Diaľnica", "D"), ("R1", None, "D"), ("59", None, "I"), ("520", None, "II"), ("2263", "Cesta 3. triedy", "III"),
    (None, "Cesta 2. triedy", "II"), (None, "Rýchlostná cesta", "D"), (None, "Ulica", "MK"),
    (None, "Lesná, poľná cesta", None), (None, None, None)])
def test_road_class(number, typ, cls):
    assert pasma.road_class(number, typ) == cls


PARCEL = box(19.0, 49.0, 19.001, 49.001)  # ~73 x 111 m
ROAD_III = {"attrs": {"DIGEST kód": "AP030", "Typ cesty": "Cesta 3. triedy", "Oficiálne číslo cesty": "2263"},
            "geom": LineString([(19.00125, 48.999), (19.00125, 49.002)])}  # ~18 m east: its 20 m zone reaches 2 m in


def _o(feats):
    return zbgis.summarize(feats, PARCEL, 49.0, True)


def test_power_zone_area_on_the_real_parcel():
    feats = {}
    for x in GFI:
        feats.update(zbgis.parse_features(x))
    rows = {r.get("napatie_kv"): r for r in zbgis.summarize(feats, _target().geom, 49.0, True)["liniove_objekty"]}
    assert rows[220.0]["ochranne_pasmo"]["sirka_m"] == 20 and rows[110.0]["ochranne_pasmo"]["sirka_m"] == 15
    for kv in (110.0, 220.0):
        z = rows[kv]["ochranne_pasmo"]
        assert z["zasahuje"] is True and z["plocha_zasahu_m2"] > 0 and z["predpis"] == pasma.LAW_POWER
        assert "zavisi_od_zastavaneho_uzemia" not in z
    roads = [r for r in rows.values() if r["druh"] == "cesta"]
    assert roads and all("ochranne_pasmo" not in r for r in roads)  # field roads: no statutory zone


@pytest.mark.anyio
@pytest.mark.parametrize("zu,plati,area", [(True, False, 0.0), (False, True, None), (None, None, None)])
async def test_road_zone_depends_on_built_up_area(zu, plati, area):
    o = _o({"r": ROAD_III})
    (row,) = o["liniove_objekty"]
    assert row["ochranne_pasmo"]["zasahuje"] is True and zbgis.needs_built_up(o)
    calls = []

    async def built_up():
        calls.append(1)
        return {"v_zastavanom_uzemi": zu, "zdroj": "test"}
    await zbgis.add_built_up(o, built_up)
    z = o["liniove_objekty"][0]["ochranne_pasmo"]
    assert calls == [1] and z["plati"] is plati and o["zastavane_uzemie"]["v_zastavanom_uzemi"] is zu
    if area is not None:
        assert z["plocha_zasahu_m2"] == area
    else:
        assert z["plocha_zasahu_m2"] == pytest.approx(2 * 111, rel=0.15)  # ~2 m strip along the parcel


@pytest.mark.anyio
async def test_no_lookup_when_no_road_zone_reaches_and_failure_is_conditional():
    far = {"attrs": ROAD_III["attrs"], "geom": LineString([(19.0016, 48.999), (19.0016, 49.002)])}  # ~44 m, zone 20 m
    o = _o({"r": far})

    async def boom():
        raise AssertionError("must not be called")
    await zbgis.add_built_up(o, boom)
    assert "zastavane_uzemie" not in o and o["liniove_objekty"][0]["ochranne_pasmo"]["zasahuje"] is False
    assert zbgis.warnings(o) is None

    o = _o({"r": ROAD_III})

    async def fails():
        raise KatasterError("unavailable", "down")
    await zbgis.add_built_up(o, fails)
    assert o["zastavane_uzemie"]["v_zastavanom_uzemi"] is None and o["zastavane_uzemie"]["chyba"] == "down"
    assert o["liniove_objekty"][0]["ochranne_pasmo"]["plati"] is None and zbgis.warnings(o) == zbgis.WARN_ZONES


def test_built_up_area_taken_from_the_layer_cache(tmp_path):
    t = L.Target(lat=49.0, lon=19.0, geom=PARCEL, register="C", cislo="1/1", ku_kod="871541")
    store = Cache(tmp_path / "c.sqlite", private=False)
    source_id, _, _ = L._zu_source(t)
    store.put(source_id, L.parser_version(*L.ZU_PARSERS), "zastavane_uzemie|871541_1/1.C", {"v_zastavanom_uzemi": False})
    assert L._built_up_cached(t, store) == {"v_zastavanom_uzemi": False}
    assert L._built_up_cached(L.Target(lat=49.0, lon=19.0, register="C", cislo="2", ku_kod="871541"), store) is None
    assert vrstvy.VERSIONS["zastavane_uzemie"] == L.parser_version(*L.ZU_PARSERS)  # the same cache entry as the layer


def test_railway_gets_its_own_warning():
    rail = {"attrs": {"DIGEST kód": "AN010"}, "geom": LineString([(19.0005, 48.999), (19.0005, 49.002)])}
    assert zbgis.warnings(_o({"z": rail})) == zbgis.WARN_RAILWAY


def test_layer_version_covers_zones():
    assert pasma in L.LAYERS["siete"].parsers and L.LAYERS["siete"].needs_store
