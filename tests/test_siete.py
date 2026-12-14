import io
import json
from pathlib import Path

import httpx
import pytest
from PIL import Image
from shapely.geometry import LineString, box
from test_core import FakeTime, _mock_http

from kataster_mcp import geo
from kataster_mcp.envelope import KatasterError
from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.sources import layers as L
from kataster_mcp.sources import zbgis

FIX = Path(__file__).parent / "fixtures"
GEOM = geo.parcel_shape(json.loads((FIX / "wfs_e599_3_geom.json").read_text(encoding="utf-8")))
MAP = (FIX / "zbgis_e599_3_map.png").read_bytes()  # real GetMap + 4 GetFeatureInfo answers for E 599/3 (871541)
GFI = json.loads((FIX / "zbgis_e599_3_gfi.json").read_text(encoding="utf-8"))


@pytest.fixture
def anyio_backend():
    return "asyncio"


def blank_png(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (w, h), (0, 0, 0, 0)).save(buf, "PNG")
    return buf.getvalue()


def zbgis_reply(request: httpx.Request, gfi, far_png=None, far_gfi=None):
    """Replay: the near GetMap/GFI from the fixture; the motorway-only scan (layer 30) blank unless given."""
    q = request.url.params
    if q["LAYERS"] == zbgis.FAR_LAYER:
        if q["REQUEST"] == "GetMap":
            png = far_png(int(q["WIDTH"]), int(q["HEIGHT"])) if far_png else blank_png(int(q["WIDTH"]), int(q["HEIGHT"]))
            return httpx.Response(200, content=png, headers={"content-type": "image/png"})
        return httpx.Response(200, text=next(far_gfi), headers={"content-type": "application/vnd.esri.wms_raw_xml"})
    if q["REQUEST"] == "GetMap":
        return httpx.Response(200, content=MAP, headers={"content-type": "image/png"})
    return httpx.Response(200, text=next(gfi), headers={"content-type": "application/vnd.esri.wms_raw_xml"})


def _target():
    return L.Target(lat=49.17887429, lon=19.31914428, geom=GEOM, register="E", cislo="599/3")


def test_parse_features_power_line_and_dedup():
    feats = {}
    for x in GFI:
        feats.update(zbgis.parse_features(x))
    kinds = sorted({zbgis.describe(f["attrs"])["druh"] for f in feats.values()})
    assert "elektricke_vedenie" in kinds and "cesta" in kinds
    volts = {zbgis.describe(f["attrs"]).get("napatie_kv") for f in feats.values()}
    assert {110.0, 220.0} <= volts
    one = zbgis.parse_features(GFI[0])
    assert one and all(f["geom"].geom_type in ("LineString", "MultiLineString") and f["geom"].length > 0
                       for f in one.values())
    with pytest.raises(ValueError):
        zbgis.parse_features("<html/>")


def test_unknown_sentinels_and_free_text_dropped():
    d = zbgis.describe({"DIGEST kód": "AP030", "Typ cesty": "Ulica", "Celková využiteľná šírka cesty v m": None,
                        "Popis, poznámka": "anything"})
    assert d == {"druh": "cesta", "digest": "AP030", "typ": "Ulica"}


def test_summarize_distance_length_and_access():
    parcel = box(19.0, 49.0, 19.001, 49.001)  # ~73 x 111 m
    feats = {
        "a": {"attrs": {"DIGEST kód": "AP030", "Typ cesty": "Ulica"},
              "geom": LineString([(19.00104, 48.999), (19.00104, 49.002)])},  # ~3 m east of the parcel
        "b": {"attrs": {"DIGEST kód": "AT030", "Prenášané napätie (kV)": "22 kV"},
              "geom": LineString([(18.999, 49.0005), (19.002, 49.0005)])},  # crosses it
        "c": {"attrs": {"DIGEST kód": "AN010"}, "geom": LineString([(19.01, 49.0), (19.01, 49.001)])},  # ~660 m away
    }
    o = zbgis.summarize(feats, parcel, 49.0, True)
    rows = {r["druh"]: r for r in o["liniove_objekty"]}
    assert set(rows) == {"cesta", "elektricke_vedenie"}
    assert rows["elektricke_vedenie"]["napatie_kv"] == 22 and rows["elektricke_vedenie"]["dlzka_na_parcele_m"] == pytest.approx(73, abs=2)
    assert o["pristup"]["susedi_s_cestou"] is True and o["pristup"]["najblizsia_cesta"]["vzdialenost_m"] == pytest.approx(2.9, abs=0.5)
    assert zbgis.warnings(o) == zbgis.WARN_ZONES
    empty = zbgis.summarize({}, parcel, 49.0, True)
    assert empty["pristup"]["najblizsia_cesta"] is None and zbgis.warnings(empty) is None


def test_frame_scale_limit():
    b, w, h, px = zbgis.frame((19.0, 49.0, 19.001, 49.001), 49.0)
    assert px == zbgis.PX_DEG and w > 0 and h > 0
    with pytest.raises(KatasterError):
        zbgis.frame((19.0, 49.0, 19.06, 49.06), 49.0)


@pytest.mark.anyio
async def test_siete_replay_e599_3():
    answers = iter(GFI)
    calls = []

    def handler(request: httpx.Request):
        calls.append(request.url.params["REQUEST"] + ("@30" if request.url.params["LAYERS"] == "30" else ""))
        return zbgis_reply(request, answers)

    o = await zbgis.siete(_mock_http(PUBLIC_POLICY, handler, FakeTime()), _target())
    assert calls == ["GetMap"] + ["GetFeatureInfo"] * 4 + ["GetMap@30"] and o["uplne"] is True
    crossing = [r for r in o["liniove_objekty"] if r["pretina"]]
    assert sorted(r["napatie_kv"] for r in crossing) == [110.0, 220.0]
    assert o["pristup"]["susedi_s_cestou"] is False and o["pristup"]["najblizsia_cesta"]["vzdialenost_m"] == pytest.approx(10.7, abs=0.2)


@pytest.mark.anyio
async def test_siete_needs_parcel():
    with pytest.raises(KatasterError):
        await zbgis.siete(_mock_http(PUBLIC_POLICY, lambda r: httpx.Response(500), FakeTime()), L.Target(lat=49.1, lon=19.3))


def _motorway_xml(lon: float, lat0: float, lat1: float) -> str:
    pts = "".join(f"<esri_wms:Point>{lon:.6f},{lat:.6f}</esri_wms:Point>" for lat in (lat0, lat1))
    fields = {"ZBGIS_ID": "{M1}", "DIGEST kód": "AP030", "Typ cesty": "Diaľnica", "Oficiálne číslo cesty": "D1"}
    f = "".join(f"<esri_wms:Field><esri_wms:FieldName>{k}</esri_wms:FieldName><esri_wms:FieldValue>{v}"
                "</esri_wms:FieldValue></esri_wms:Field>" for k, v in fields.items())
    return ('<esri_wms:FeatureInfoResponse xmlns:esri_wms="http://www.esri.com/wms" xmlns="http://www.esri.com/wms">'
            '<esri_wms:FeatureInfoCollection layername="Diaľnica"><esri_wms:FeatureInfo>' + f +
            "<esri_wms:Field><esri_wms:FieldName>Shape</esri_wms:FieldName><esri_wms:FieldGeometry><esri_wms:Polyline>"
            f"<esri_wms:Path>{pts}</esri_wms:Path></esri_wms:Polyline></esri_wms:FieldGeometry></esri_wms:Field>"
            "</esri_wms:FeatureInfo></esri_wms:FeatureInfoCollection></esri_wms:FeatureInfoResponse>")


@pytest.mark.anyio
async def test_motorway_50_to_100_m_away_found_by_the_second_scan():
    t = _target()
    _minx, miny, maxx, maxy = t.geom.bounds
    lon = maxx + 80 / (111320 * 0.6539)  # ~80 m east of the parcel (cos 49.18 deg)
    far_seen = []

    def far_png(w, h):
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        bx, _, _, px = zbgis.frame(t.geom.bounds, t.lat, zbgis.FAR_M, None)
        col = int((lon - bx[0]) / px)
        for row in range(h):
            img.putpixel((col, row), (255, 0, 0, 255))
        far_seen.append((w, h))
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()

    near = iter(GFI)
    far = iter([_motorway_xml(lon, miny - 0.002, maxy + 0.002)])
    o = await zbgis.siete(_mock_http(PUBLIC_POLICY, lambda r: zbgis_reply(r, near, far_png, far), FakeTime()), t)
    d1 = [r for r in o["liniove_objekty"] if r.get("cislo_cesty") == "D1"]
    assert far_seen and len(d1) == 1 and 70 < d1[0]["vzdialenost_m"] < 90 and o["uplne"] is True
    z = d1[0]["ochranne_pasmo"]
    assert z["trieda"] == "D" and z["sirka_m"] == 100 and z["zasahuje"] is True and z["plati"] is None  # no built-up data


def test_far_layer_is_only_motorways():
    assert zbgis.map_params((19, 49, 19.1, 49.1), 10, 10, zbgis.FAR_LAYER)["LAYERS"] == "30"
    assert zbgis.gfi_params((19, 49, 19.1, 49.1), 10, 10, 1, 1, zbgis.FAR_LAYER)["QUERY_LAYERS"] == "30"


EMPTY_GFI = ('<esri_wms:FeatureInfoResponse xmlns:esri_wms="http://www.esri.com/wms" xmlns="http://www.esri.com/wms">'
             "</esri_wms:FeatureInfoResponse>")


def _far_lines_png(t, lons):
    def png(w, h):
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        bx, _, _, px = zbgis.frame(t.geom.bounds, t.lat, zbgis.FAR_M, None)
        for lon in lons:
            for row in range(h):
                img.putpixel((int((lon - bx[0]) / px), row), (255, 0, 0, 255))
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()
    return png


@pytest.mark.anyio
@pytest.mark.parametrize("first_found", [True, False])
async def test_far_band_completeness_follows_the_nearest_motorway(first_found):
    t = _target()
    _minx, miny, maxx, maxy = t.geom.bounds
    deg = 1 / (111320 * 0.6539)
    near_lon, far_lon = maxx + 70 * deg, maxx + 95 * deg  # two carriageways; only the nearer one is identified
    answers = [_motorway_xml(near_lon, miny - 0.002, maxy + 0.002)] if first_found else []
    far = iter(answers + [EMPTY_GFI] * zbgis.FAR_GFI_BUDGET)
    near = iter(GFI)
    o = await zbgis.siete(_mock_http(PUBLIC_POLICY, lambda r: zbgis_reply(r, near, _far_lines_png(t, (near_lon, far_lon)), far),
                                     FakeTime()), t)
    if first_found:
        assert o["uplne"] is True and o["dialnice_poznamka"] == zbgis.NOTE_FAR_MORE
        assert [r["cislo_cesty"] for r in o["liniove_objekty"] if r.get("cislo_cesty")] == ["D1"]
    else:
        assert o["uplne"] is False and "dialnice_poznamka" not in o
