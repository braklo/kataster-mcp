"""Roads, railways and power lines at a parcel from ZBGIS (GKÚ Bratislava / ÚGKK SR), CC BY 4.0.

Service `zbgis_antropogenne_prvky_wms_featureinfo` (ArcGIS WMS, verified 2026-10-08):
- line layers 25 forest/field road, 26 street, 27 railway siding, 28 main railway, 29 road class 1-3,
  30 motorway, 33 power line (shown only up to 1:9449; with EPSG:4326 the scale is reckoned in degrees,
  so the pixel is kept at 1.2e-5 deg ~ 1:4800);
- GetFeatureInfo hits only a drawn pixel (a point next to the line returns nothing), but then returns the
  WHOLE feature with its polyline (lon lat, EPSG:4326) and attributes: `Typ cesty`, `Typ povrchu cesty`,
  `Prenášané napätie (kV)`, `DIGEST kód` (AP030 road, AN010 railway, AT030 power line), `ZBGIS_ID`.
  The same feature is repeated once per queried layer, so the layer name is not its type.

So: one GetMap of all line layers around the parcel, then GetFeatureInfo on drawn pixels, nearest first,
until every drawn pixel lies on a feature already known or the budget is spent. Protection zones of roads
and power lines are computed in `pasma` (approximate). A second GetMap of the motorway layer 30 alone (+ at most 2 GFI) covers the
band 50-100 m, where only motorways and expressways (zone 100 m) matter. Road zones depend on the built-up area, asked for only
when such a zone reaches the parcel.
"""

import io
import math
import re
import xml.etree.ElementTree as ET

import numpy as np
import shapely
from PIL import Image
from shapely.geometry import LineString, MultiLineString

from .. import geo
from ..envelope import KatasterError
from . import pasma

URL = "https://zbgisws.skgeodesy.sk/zbgis_antropogenne_prvky_wms_featureinfo/service.svc/get"
SOURCE = "zbgis_liniove_objekty"
LINE_LAYERS = "25,26,27,28,29,30,33"
PX_DEG = 1.2e-5
MAX_PX_DEG = 2.3e-5  # 1:9449 for power lines
MAX_SIDE = 2048
NEAR_M = 50.0
FAR_M = 100.0  # motorways and expressways (zone 100 m) are searched up to here, layer 30 only
FAR_LAYER = "30"  # motorway layer: holds both motorways (D…) and expressways (R…), drawn also at 1e-4 deg/px
FAR_GFI_BUDGET = 4
FAR_COVER_M = 15.0  # a motorway is drawn as a wide band: its pixels lie up to ~15 m from the axis (D1, 2026-12-12)
NOTE_FAR_MORE = ("siete: more motorway carriageways or ramps are drawn 50-100 m from the parcel than were identified; "
                 "the nearest one is listed.")
ADJACENT_M = 6.0  # ZBGIS roads are centre lines: half a road width plus a margin (C 660/66: 3.8 m from a street)
GFI_BUDGET = 4
COVER_PX = 4
_NS = {"w": "http://www.esri.com/wms"}

KIND = {"AP030": "cesta", "AN010": "zeleznica", "AT030": "elektricke_vedenie"}
WARN_ZONES = ("siete: a protection zone (ochranné pásmo) of a road or power line reaches or may reach the parcel; "
              "the zones are approximate, binding data are with the operator or the road administration authority.")
WARN_RAILWAY = "siete: railway protection zones are not computed; ask the railway administration."
WARN_INCOMPLETE = "siete: more line objects are drawn near the parcel than were identified (query budget)."
NOTE = ("Line objects of ZBGIS (GKÚ, CC BY 4.0) on the parcel or within 50 m (motorways and expressways within "
        "100 m), with exact distance and length "
        "on the parcel. Access = nearest road of ZBGIS; road parcels next to it are in `susedia`.")


def frame(bounds: tuple, lat0: float, margin_m: float = NEAR_M, max_px: float | None = MAX_PX_DEG):
    """Parcel bounds + margin -> (bbox lon/lat, width, height, deg per px)."""
    minx, miny, maxx, maxy = bounds
    dlon = margin_m / (111320 * math.cos(math.radians(lat0)))
    dlat = margin_m / 110540
    box = (minx - dlon, miny - dlat, maxx + dlon, maxy + dlat)
    px = max(PX_DEG, (box[2] - box[0]) / MAX_SIDE, (box[3] - box[1]) / MAX_SIDE)
    if max_px is not None and px > max_px:
        raise KatasterError("invalid_input", "Parcel too large for the line-object check (power lines are drawn "
                            "only at large scale).")
    return box, math.ceil((box[2] - box[0]) / px), math.ceil((box[3] - box[1]) / px), px


def _wms(box: tuple, w: int, h: int, layers: str = LINE_LAYERS) -> dict:
    minx, miny, maxx, maxy = box
    return {"SERVICE": "WMS", "VERSION": "1.3.0", "LAYERS": layers, "STYLES": "", "CRS": "EPSG:4326",
            "BBOX": f"{miny},{minx},{maxy},{maxx}", "WIDTH": w, "HEIGHT": h}


def map_params(box, w, h, layers: str = LINE_LAYERS) -> dict:
    return {**_wms(box, w, h, layers), "REQUEST": "GetMap", "FORMAT": "image/png", "TRANSPARENT": "TRUE"}


def gfi_params(box, w, h, i, j, layers: str = LINE_LAYERS) -> dict:
    return {**_wms(box, w, h, layers), "REQUEST": "GetFeatureInfo", "QUERY_LAYERS": layers, "I": i, "J": j,
            "INFO_FORMAT": "application/vnd.esri.wms_raw_xml", "FEATURE_COUNT": 20}


def _num(v):
    try:
        return float(v.replace(",", ".").replace(" ", ""))
    except (AttributeError, ValueError):
        return None


def parse_features(text: str) -> dict:
    """ESRI raw XML -> {ZBGIS_ID: {'attrs': {...}, 'geom': (Multi)LineString}} (duplicates per layer merged)."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise ValueError(f"not a FeatureInfo XML: {e}") from e
    if not root.tag.endswith("FeatureInfoResponse"):
        raise ValueError(f"unexpected root {root.tag}")
    out = {}
    for coll in root.findall("w:FeatureInfoCollection", _NS):
        for fi in coll.findall("w:FeatureInfo", _NS):
            attrs, paths = {}, []
            for fld in fi.findall("w:Field", _NS):
                name = (fld.findtext("w:FieldName", "", _NS) or "").strip()
                g = fld.find("w:FieldGeometry", _NS)
                if g is not None:
                    for path in g.iter("{http://www.esri.com/wms}Path"):
                        pts = [tuple(map(float, p.text.split(","))) for p in path.findall("w:Point", _NS)]
                        if len(pts) >= 2:
                            paths.append(pts)
                    continue
                val = (fld.findtext("w:FieldValue", "", _NS) or "").strip()
                attrs[name] = None if val in ("", "Null", "N/A") or val.startswith("-3276") else val  # -32767/-32768 = unknown
            fid = attrs.get("ZBGIS_ID") or attrs.get("OBJECTID")
            if fid and paths and fid not in out:
                geom = LineString(paths[0]) if len(paths) == 1 else MultiLineString(paths)
                out[fid] = {"attrs": attrs, "geom": geom}
    return out


def describe(attrs: dict) -> dict:
    kind = KIND.get(attrs.get("DIGEST kód") or "", "ine")
    d = {"druh": kind, "digest": attrs.get("DIGEST kód")}
    if kind == "cesta":
        d["typ"] = attrs.get("Typ cesty")
        d["povrch"] = attrs.get("Typ povrchu cesty")
        d["cislo_cesty"] = attrs.get("Oficiálne číslo cesty")
        d["sirka_m"] = _num(attrs.get("Celková využiteľná šírka cesty v m"))
    elif kind == "elektricke_vedenie":
        v = attrs.get("Prenášané napätie (kV)")
        d["napatie_kv"] = _num(re.sub(r"[^\d,.]", "", v)) if v else None
    else:
        d.update({k: v for k, v in attrs.items() if k.startswith("Typ") and v})
    d["stav"] = attrs.get("Stav objektu")
    return {k: v for k, v in d.items() if v is not None}


def drawn(png: bytes, w: int, h: int) -> np.ndarray:
    a = np.array(Image.open(io.BytesIO(png)).convert("RGBA"))[:, :, 3]
    if a.shape != (h, w):
        raise KatasterError("parser_drift", f"ZBGIS map size {a.shape} differs from request {(h, w)}.")
    return np.argwhere(a > 0)


def pixel_points(hits: np.ndarray, box: tuple, px: float) -> np.ndarray:
    lon = box[0] + (hits[:, 1] + 0.5) * px
    lat = box[3] - (hits[:, 0] + 0.5) * px
    return shapely.points(lon, lat)


def summarize(features: dict, parcel, lat0: float, complete: bool) -> dict:
    pm = geo.to_metric(parcel, lat0)
    rows = []
    for fid, f in features.items():
        g = geo.to_metric(f["geom"], lat0)
        dist = float(pm.distance(g))
        desc = describe(f["attrs"])
        far_road = desc["druh"] == "cesta" and pasma.road_class(desc.get("cislo_cesty"), desc.get("typ")) == "D"
        if dist > (FAR_M if far_road else NEAR_M):
            continue
        on = float(g.intersection(pm).length)
        row = {**desc, "pretina": on > 0, "dlzka_na_parcele_m": round(on, 1), "vzdialenost_m": round(dist, 1)}
        z = pasma.zone(desc)
        if z is not None:
            row["ochranne_pasmo"] = {**z, **pasma.reach(z, g, pm)}
        rows.append(row)
    rows.sort(key=lambda r: (r["vzdialenost_m"], r["druh"]))
    roads = [r for r in rows if r["druh"] == "cesta"]
    out = {
        "pristup": {
            "susedi_s_cestou": bool(roads) and roads[0]["vzdialenost_m"] <= ADJACENT_M,
            "kriterium": f"road centre line within {ADJACENT_M:g} m of the parcel boundary",
            "najblizsia_cesta": ({k: roads[0][k] for k in ("typ", "povrch", "vzdialenost_m") if k in roads[0]}
                                 if roads else None),
        },
        "liniove_objekty": rows,
        "uplne": complete,
        "poznamka": NOTE,
        "ochranne_pasma_poznamka": pasma.NOTE,
    }
    if not roads:
        out["pristup"]["poznamka"] = "no ZBGIS road within 50 m"
    return out


def needs_built_up(out: dict) -> bool:
    """A road zone reaches the parcel and holds only outside the built-up area."""
    return any((r.get("ochranne_pasmo") or {}).get("zavisi_od_zastavaneho_uzemia")
               and r["ochranne_pasmo"].get("zasahuje") for r in out["liniove_objekty"])


async def add_built_up(out: dict, built_up) -> None:
    """Ask for the built-up area only when needed; a failure leaves the road zones conditional."""
    zu = None
    if needs_built_up(out):
        try:
            zu = await built_up()
        except KatasterError as e:
            zu = {"v_zastavanom_uzemi": None, "chyba": e.message}
        out["zastavane_uzemie"] = zu
    for r in out["liniove_objekty"]:
        if (r.get("ochranne_pasmo") or {}).get("zasahuje"):
            r["ochranne_pasmo"] = pasma.apply_built_up(r["ochranne_pasmo"], (zu or {}).get("v_zastavanom_uzemi"))


async def _scan(http, t, box, w, h, px, layers: str, budget: int, band: tuple, features: dict,
                cover_m: float = 0.0) -> tuple[bool, bool]:
    """GetMap of layers, then GetFeatureInfo on drawn pixels in the distance band (lo, hi], nearest first, until
    every such pixel lies on a known feature or the budget is spent.
    Returns (every pixel covered, the nearest pixel in the band lies on an identified feature)."""
    resp = await http.get(URL, map_params(box, w, h, layers))
    if not resp.headers.get("content-type", "").startswith("image/"):
        raise KatasterError("unavailable", f"ZBGIS: expected an image, got {resp.headers.get('content-type')}")
    hits = drawn(resp.content, w, h)
    if not len(hits):
        return True, True
    pts = pixel_points(hits, box, px)
    dist = shapely.distance(geo.to_metric(pts, t.lat), geo.to_metric(t.geom, t.lat))
    order = np.argsort(dist)
    reach = max(COVER_PX * px, cover_m / 111320)  # degrees; metres converted on the safe (smaller) side
    covered = (dist <= band[0]) | (dist > band[1])  # outside the band: not asked for
    for f in features.values():  # already identified (the near scan) need no second look
        covered |= shapely.distance(pts, f["geom"]) <= reach
    for _ in range(budget):
        left = [i for i in order if not covered[i]]
        if not left:
            break
        r, c = hits[left[0]]
        g = await http.get(URL, gfi_params(box, w, h, int(c), int(r), layers))
        try:
            found = parse_features(g.text)
        except ValueError as e:
            raise KatasterError("parser_drift", f"ZBGIS FeatureInfo changed: {e}", details=g.text[:300]) from e
        covered[left[0]] = True  # a miss must not repeat the same pixel
        for fid, f in found.items():
            features.setdefault(fid, f)
            covered |= shapely.distance(pts, f["geom"]) <= reach
    in_band = [i for i in order if band[0] < dist[i] <= band[1]]
    nearest = not in_band or any(float(shapely.distance(pts[in_band[0]], f["geom"])) <= reach
                                 for f in features.values())
    return bool(covered.all()), nearest


async def siete(http, t, built_up=None) -> dict:
    if t.geom is None:
        raise KatasterError("invalid_input", "Line objects need a parcel (ku + cislo), not a point.")
    features: dict = {}
    box, w, h, px = frame(t.geom.bounds, t.lat)
    complete, _ = await _scan(http, t, box, w, h, px, LINE_LAYERS, GFI_BUDGET, (-1.0, NEAR_M + 2), features)
    box, w, h, px = frame(t.geom.bounds, t.lat, FAR_M, None)
    far_all, far_nearest = await _scan(http, t, box, w, h, px, FAR_LAYER, FAR_GFI_BUDGET, (NEAR_M + 2, FAR_M + 2),
                                       features, FAR_COVER_M)
    complete &= far_nearest  # for the 100 m zone the nearest motorway decides; more carriageways only get a note
    out = summarize(features, t.geom, t.lat, complete)
    if far_nearest and not far_all:
        out["dialnice_poznamka"] = NOTE_FAR_MORE
    await add_built_up(out, built_up or (lambda: _no_built_up()))
    if not complete:
        out["varovanie_neuplne"] = WARN_INCOMPLETE
    return out


async def _no_built_up():
    raise KatasterError("unavailable", "built-up area not looked up")


def warnings(d: dict):
    msgs = []
    rows = d.get("liniove_objekty") or []
    if any((r.get("ochranne_pasmo") or {}).get("zasahuje") is not False for r in rows if "ochranne_pasmo" in r):
        msgs.append(WARN_ZONES)
    if any(r["druh"] == "zeleznica" for r in rows):
        msgs.append(WARN_RAILWAY)
    if d.get("varovanie_neuplne"):
        msgs.append(d["varovanie_neuplne"])
    if d.get("dialnice_poznamka"):
        msgs.append(d["dialnice_poznamka"])
    return " ".join(msgs) or None
