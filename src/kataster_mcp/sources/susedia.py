"""Neighbouring road parcels ("sused cesta") from one ESKN identify over the parcel's envelope (unofficial).

ESKN identify accepts `geometryType=esriGeometryEnvelope` and returns every C and E parcel the envelope touches
(verified 2026-12-12 on E 503, 871541: 28 of 28 against WFS geometry). `PLOT_UTILISATION_ID` is the official code
of the land-use way (spôsob využívania pozemku, annex 2 of decree 461/2009); register E has none (-1).
`NATURE_OF_LAND_USE_ID` is an internal id, not the land-type code, and is not used.
Neighbours and the length of the common boundary come from the WFS geometry; a neighbour shares more than
`MIN_SHARED_M` of boundary (within `TOLERANCE_M`). The same identify also gives the parcel's position in the
built-up area (PLOT_LOCALIZATION_ID: 1 inside, 2 outside), used by the road protection zones.
"""

import json

from shapely.geometry import Point

from .. import geo
from ..envelope import KatasterError, now_iso
from ..licencie import licence
from . import eskn, wfs

ROAD_CODE = "22"
ROAD_TEXT = ("Pozemok, na ktorom je postavená inžinierska stavba - cestná, miestna a účelová komunikácia, lesná cesta, "
             "poľná cesta, chodník, nekryté parkovisko a ich súčasti")  # KN WMS layer 5 of ÚGKK, code 22
BUFFER_M = 10.0  # around the envelope, EPSG:3857 metres
PAD_DEG = 0.0003  # WFS bbox around the parcel
MIN_SHARED_M = 1.0
TOLERANCE_M = 0.5
NOTE = ("Neighbouring parcels with land-use code 22 (road, path, parking) by ESKN identify (unofficial interface) "
        "and common boundary from INSPIRE WFS. Register E parcels carry no land-use code and are never counted.")
WARN_E = "susedia: register E neighbours have no land-use code; a road among them cannot be recognised."
WARN_CUT = "susedia: ESKN identify did not return every neighbour (result cut); the road list may be incomplete."


def envelope_params(bounds: tuple) -> dict:
    """WGS84 parcel bounds (minlon, minlat, maxlon, maxlat) -> identify parameters for its envelope + BUFFER_M."""
    minx, miny, maxx, maxy = bounds
    x0, y0 = eskn.to_3857(miny, minx)
    x1, y1 = eskn.to_3857(maxy, maxx)
    env = {"xmin": x0 - BUFFER_M, "ymin": y0 - BUFFER_M, "xmax": x1 + BUFFER_M, "ymax": y1 + BUFFER_M,
           "spatialReference": {"wkid": 102100}}
    return {"f": "json", "tolerance": 0, "returnGeometry": "false", "imageDisplay": "1536,524,96",
            "geometry": json.dumps(env), "geometryType": "esriGeometryEnvelope", "sr": 102100,
            "mapExtent": f"{x0 - 500},{y0 - 500},{x1 + 500},{y1 + 500}", "layers": "all"}


def parse_envelope(data: dict) -> dict:
    """identify -> {'<ku>_<number>.<C|E>': {'vyuzivanie': code or None, 'poloha_zu': code or None}}.

    Parcels that share a number are one row: its position is None when they differ in it, and a row whose land use differs is
    left out (the caller then reports the neighbour as missing)."""
    units, rows = {}, []
    for r in data["results"]:
        a, layer = r["attributes"], r["layerName"]
        if layer.endswith("KN_C_CADASTRAL_UNITS"):
            units[a["ID"]] = a["CADASTRAL_UNIT_CODE"]
        elif layer.endswith(("KN_PARCELS_C", "KN_PARCELS_E")):
            rows.append((layer[-1], a))
    out, unclear = {}, set()
    for reg, a in rows:
        ku = units.get(a["CADASTRAL_UNIT_ID"])
        number = a.get("PARCEL_NUMBER_LABEL") or a.get("PARCEL_NUMBER")
        if ku is None or not number:
            raise ValueError(f"parcel without k.ú. or number: {a.get('ID')}")
        use = eskn._null(a.get("PLOT_UTILISATION_ID"))
        ref = f"{ku}_{number}.{reg}"
        row = {"vyuzivanie": None if use in (None, "-1") else use, "poloha_zu": eskn._null(a.get("PLOT_LOCALIZATION_ID"))}
        before = out.setdefault(ref, row)
        if before["vyuzivanie"] != row["vyuzivanie"]:
            unclear.add(ref)
        if before["poloha_zu"] != row["poloha_zu"]:
            before["poloha_zu"] = None
    return {ref: row for ref, row in out.items() if ref not in unclear}


def neighbours(parcel, own: str, others: list[dict], lat0: float) -> dict:
    """WFS parcels sharing more than MIN_SHARED_M of boundary with the parcel -> {oznacenie: metres}."""
    pm = geo.to_metric(parcel, lat0)
    near = pm.boundary.buffer(TOLERANCE_M)
    out = {}
    for p in others:
        g = geo.to_metric(geo.parcel_shape(p["geometria"]), lat0)
        shared = float(g.boundary.intersection(near).length)
        if shared > MIN_SHARED_M and p["oznacenie"] != own:
            out[p["oznacenie"]] = round(shared, 1)
    return out


def summarize(own: str, shared: dict, ident: dict) -> dict:
    roads, missing, e_count = [], [], 0
    for ref, length in sorted(shared.items()):
        if ref.endswith(".E"):
            e_count += 1
        hit = ident.get(ref)
        if hit is None:
            missing.append(ref)
        elif hit["vyuzivanie"] == ROAD_CODE:
            roads.append({"oznacenie": ref, "sposob_vyuzivania_kod": int(ROAD_CODE),
                          "sposob_vyuzivania": ROAD_TEXT, "spolocna_hranica_m": length})
    out = {"susedi_s_cestnou_parcelou": bool(roads), "cesty": roads, "pocet_susedov": len(shared),
           "uplne": not missing, "poznamka": NOTE}
    if missing:
        out["chybaju_v_identify"] = missing
    if e_count:
        out["susedia_registra_e"] = e_count
    me = ident.get(own)
    out["poloha_zu_kod"] = me["poloha_zu"] if me else None
    return out


async def susedia(http, t) -> dict:
    if t.geom is None:
        raise KatasterError("invalid_input", "Neighbours need a parcel (ku + cislo), not a point.")
    minx, miny, maxx, maxy = t.geom.bounds
    box = (minx - PAD_DEG, miny - PAD_DEG, maxx + PAD_DEG, maxy + PAD_DEG)
    own = f"{t.ku_kod}_{t.cislo}.{t.register}"
    others = [p for r in ("C", "E") for p in await wfs.in_bbox(http, box, r)]
    if t.kluc is not None:  # others have the number too: the parcel itself is the one with its reference point inside
        others = [p for p in others if p["oznacenie"] != own or not t.geom.intersects(
            Point(p["referencny_bod"]["lon"], p["referencny_bod"]["lat"]))]
    shared = neighbours(t.geom, t.kluc or own, others, t.lat)
    data = await http.get_json(eskn.IDENTIFY_URL, envelope_params(t.geom.bounds))
    try:
        ident = parse_envelope(data)
    except (KeyError, ValueError, TypeError) as e:
        raise KatasterError("parser_drift", f"ESKN identify (envelope) response changed: {e}") from e
    out = summarize(own, shared, ident)
    now = now_iso()
    out["zdroje"] = [{"id": eskn.SOURCE_IDENTIFY, "url": eskn.IDENTIFY_URL, "oficialny": False, "cas": now,
                      "licencia": licence(eskn.SOURCE_IDENTIFY)},
                     {"id": wfs.SOURCE_ID, "url": wfs.BASE, "oficialny": True, "cas": now,
                      "licencia": licence(wfs.SOURCE_ID)}]
    return out


def warnings(d: dict) -> list[str]:
    msgs = []
    if d.get("susedia_registra_e"):
        msgs.append(WARN_E)
    if d.get("uplne") is False:
        msgs.append(WARN_CUT)
    return msgs
