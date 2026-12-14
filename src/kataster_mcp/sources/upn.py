"""Land-use plan (územný plán, ÚPN) at a parcel: what is machine-readable, from sources with a clear licence.

Step 1, whole of Slovakia: WFS of ÚÚPV on Geocloud (`uupv:upd_by_muni`, municipality polygons) says whether the
municipality has planning documents (ÚPD), how many, with links to their registration sheets.
Step 2, functional areas with their regulations, only where a source with a stated licence has them:
- ÚÚPV `uupv:priestorovo_funkcna_entita_obec_obec`: digital municipal plans by the data standard of decree
  153/2024 (attributes as published, e.g. `ZD_FV`, `RZ_max`, `RVZ_max_np`); CC BY-NC 4.0 (RPI 0f2ed78c);
- Bratislava region (BSK), regional plan layer 57 "functional use by valid municipal plans"; CC BY 4.0 (RPI 04b137bc);
- Banská Bystrica region (BBSK), regional plan WFS area layers; CC BY 4.0 (RPI 199f2f37, c87404b6).
Licences checked in the ISO metadata of RPI on 2026-12-12. City services without a stated licence are not used.
WFS answers are asked in EPSG:4326 (GeoJSON lon, lat); WFS 2.0 treats several type names as a join, so the BBSK
layers go in one WFS 1.1.0 GetFeature with one CQL filter per type.
"""

import json
import re

from shapely.geometry import shape

from .. import geo
from ..envelope import KatasterError, now_iso

UUPV_WFS = "https://gis.geocloud.gov.sk/geoserver/uupv/wfs"
BBSK_WFS = "https://gis.geocloud.gov.sk/geoserver/bbsk/wfs"
BSK_URL = "https://gis.region-bsk.sk/server/rest/services/UPNR_BSK/02_Komplexny_navrh/MapServer/57"
SOURCE = "uupv_upd"

LIC_NC = "CC BY-NC 4.0"
LIC_BY = "CC BY 4.0"
NOTE = ("Approximate. Binding is only the approved land-use plan and its binding part (záväzná časť); the "
        "municipality or its building office confirms it.")
NONE = "A land-use plan in machine-readable form is not available here; see the planning documents (upd)."
BBSK_LAYERS = ("obytne_plochy", "polyfunkcne_plochy", "plochy_priemyselnej_vyroby_a_skladov",
               "plochy_rekreacie_cestovneho_ruchu_a_sportu", "plochy_rozptyleneho_osidlenia",
               "plochy_osobitneho_urcenia", "zariadenia_polnohospodarskej_vyroby", "specialne_kultury_vinice_sady")
BSK_FP = {100: "plocha obytného prostredia", 200: "plocha výrobného územia", 240: "logistické centrum",
          250: "poľnohospodárske zariadenie", 300: "plocha rekreačného územia",
          500: "občianske vybavenie nadregionálneho a regionálneho významu", 520: "plocha technickej infraštruktúry",
          600: "dopravná plocha", 700: "plocha špecifickej zelene", 840: "plocha vinohradníckej krajiny",
          850: "ovocný sad", 900: "plocha špeciálneho určenia", 910: "vodná plocha",
          9430: "zariadenia odpadového hospodárstva"}  # coded-value domain of FP_UPNR (layer 57, 2026-12-12)
BSK_STAV = {"E": "existujúci", "N": "návrh", "Z": "zámer", "X": "na zrušenie", "P": "prevádzka v polovičnom profile",
            "R": "rekonštrukcia"}
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_UUPV_TEXT = ("C_ENT", "C_IP", "SCH_DC", "SCH_PFC", "ND_FV", "S_ND_FV", "PD_FV", "S_ZD_FV")


def _point(t) -> str:
    return f"SRID=4326;POINT({t.lon} {t.lat})"


def _area(t) -> str:
    return geo.ewkt(t.polygon) if t.geom is not None else _point(t)


def wfs_params(type_name: str, cql: str, props: str | None = None, count: int = 50) -> dict:
    p = {"service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": type_name,
         "outputFormat": "application/json", "count": count, "srsName": "EPSG:4326", "CQL_FILTER": cql}
    if props:
        p["propertyName"] = props
    return p


def bbsk_params(t) -> dict:
    cql = f"INTERSECTS(geom,{_area(t)})"
    return {"service": "WFS", "version": "1.1.0", "request": "GetFeature",
            "typeName": ",".join(f"bbsk:{n}" for n in BBSK_LAYERS), "outputFormat": "application/json",
            "maxFeatures": 100, "srsName": "EPSG:4326", "CQL_FILTER": ";".join([cql] * len(BBSK_LAYERS))}


def bsk_params(t) -> dict:
    p = {"f": "json", "inSR": 4326, "outSR": 4326, "spatialRel": "esriSpatialRelIntersects", "outFields": "*",
         "returnGeometry": "true" if t.geom is not None else "false"}
    if t.geom is not None:
        p["geometry"] = json.dumps({"rings": geo.esri_rings(t.polygon), "spatialReference": {"wkid": 4326}})
        p["geometryType"] = "esriGeometryPolygon"
    else:
        p["geometry"] = f"{t.lon},{t.lat}"
        p["geometryType"] = "esriGeometryPoint"
    return p


def parse_muni(data: dict) -> dict | None:
    feats = data["features"]
    if not feats:
        return None
    p = feats[0]["properties"]
    links = [{"nazov": n.strip(), "url": u} for n, u in _LINK.findall(p.get("upd") or "")]
    return {"obec": p.get("nazov_zuj"), "obec_kod": p.get("ic_zuj"), "okres": p.get("nazov_okre"),
            "kraj": p.get("nazov_kraj"), "pocet_upd": p.get("pocet_upd"), "upd": links}


def _share(t, geometry) -> dict:
    if t.geom is None or not geometry:
        return {}
    s = geo.share(shape(geometry), t.geom)
    out = {"podiel": round(s, 4)}
    if t.vymera_m2:
        out["vymera_m2"] = round(s * t.vymera_m2)
    return out


def _clean(v):
    return None if v in (None, "", " ") else v


def parse_uupv(data: dict, t) -> list[dict]:
    rows = []
    for f in data["features"]:
        p = f["properties"]
        regs = {k: v for k, v in p.items() if k.startswith("R") and _clean(v) is not None}
        text = {k: p[k] for k in _UUPV_TEXT if _clean(p.get(k)) is not None}
        rows.append({"zdroj": "ÚÚPV, digitálny územný plán obce (vyhláška 153/2024)", "licencia": LIC_NC,
                     "funkcia": p.get("ZD_FV"), "kod": p.get("C_ENT"), "regulativy": regs, "atributy": text,
                     **_share(t, f.get("geometry"))})
    return rows


def parse_bsk(data: dict, t) -> list[dict]:
    if "error" in data:
        raise KatasterError("unavailable", f"BSK land-use plan: {data['error'].get('message')}")
    rows = []
    for f in data["features"]:
        a = f["attributes"]
        fp = a.get("FP_UPNR")
        row = {"zdroj": "BSK, ÚPN regiónu: funkčné využitie územia podľa platných ÚPN obcí (vrstva 57)",
               "licencia": LIC_BY, "funkcia": BSK_FP.get(fp, fp), "kod": fp,
               "regulativy": {k: v for k, v in {"stav": BSK_STAV.get(a.get("STAV"), a.get("STAV")),
                                                "verejnoprospesna_stavba": {"A": True, "N": False}.get(a.get("VPS")),
                                                "zmeny_a_doplnky": _clean(a.get("ZaD"))}.items() if v is not None},
               "atributy": {"obec": a.get("NAZOV_OBCE")}}
        if t.geom is not None and f.get("geometry", {}).get("rings"):
            s = geo.share(geo.esri_rings_to_shape(f["geometry"]["rings"]), t.geom)
            row["podiel"] = round(s, 4)
            if t.vymera_m2:
                row["vymera_m2"] = round(s * t.vymera_m2)
        rows.append(row)
    return rows


def parse_bbsk(data: dict, t) -> list[dict]:
    rows = []
    for f in data["features"]:
        p = f["properties"]
        layer = f["id"].split(".")[0]
        rows.append({"zdroj": f"BBSK, ÚPN regiónu, vrstva {layer}", "licencia": LIC_BY,
                     "funkcia": p.get("popis") or layer, "kod": layer, "regulativy": {},
                     "atributy": {k: v for k, v in {"nazov": _clean(p.get("nazov"))}.items() if v},
                     **_share(t, f.get("geometry"))})
    return rows


def merge(rows: list[dict]) -> list[dict]:
    """The same area cut into several polygons -> one row with summed share."""
    out: dict = {}
    for r in rows:
        k = (r["zdroj"], r["funkcia"], str(r["kod"]), repr(sorted(r["regulativy"].items())))
        if k in out:
            for f in ("podiel", "vymera_m2"):
                if f in r:
                    out[k][f] = round(out[k].get(f, 0) + r[f], 4 if f == "podiel" else None)
        else:
            out[k] = dict(r)
    return sorted(out.values(), key=lambda r: -r.get("podiel", 0))


async def upn(http, t) -> dict:
    try:
        muni = parse_muni(await http.get_json(UUPV_WFS, wfs_params(
            "uupv:upd_by_muni", f"INTERSECTS(geom,{_point(t)})",
            "ic_zuj,nazov_zuj,nazov_okre,nazov_kraj,pocet_upd,upd", count=1)))
    except (KeyError, TypeError, IndexError) as e:
        raise KatasterError("parser_drift", f"ÚÚPV WFS response changed: {e}") from e
    if muni is None:
        raise KatasterError("not_found", "No municipality of ÚÚPV at this place (outside Slovakia?).",
                            coverage="ÚÚPV WFS uupv:upd_by_muni")
    rows, failed, asked = [], [], []
    plans = [("ÚÚPV", UUPV_WFS, lambda: http.get_json(UUPV_WFS, wfs_params(
        "uupv:priestorovo_funkcna_entita_obec_obec", f"INTERSECTS(geom,{_area(t)})")), parse_uupv)]
    kraj = muni.get("kraj") or ""
    if kraj.startswith("Bratislav"):
        plans.append(("BSK", BSK_URL, lambda: http.get_json(f"{BSK_URL}/query", bsk_params(t)), parse_bsk))
    if kraj.startswith("Banskobystr"):
        plans.append(("BBSK", BBSK_WFS, lambda: http.get_json(BBSK_WFS, bbsk_params(t)), parse_bbsk))
    for name, url, fetch, parse in plans:
        try:
            got = parse(await fetch(), t)
        except KatasterError as e:
            failed.append({"zdroj": name, "chyba": e.message})
            continue
        except (KeyError, TypeError, ValueError, IndexError) as e:
            failed.append({"zdroj": name, "chyba": f"response changed: {e}"})
            continue
        asked.append({"zdroj": name, "url": url, "cas": now_iso()})
        rows += got
    out = {**muni, "funkcne_plochy": merge(rows), "prehladane_zdroje": asked, "poznamka": NOTE}
    if failed:
        out["chyby_zdrojov"] = failed
    if not rows:
        out["stav"] = NONE
    return out


def warnings(d: dict):
    msgs = []
    if any(r.get("licencia") == LIC_NC for r in d.get("funkcne_plochy") or []):
        msgs.append("upn: ÚÚPV data are CC BY-NC 4.0 (non-commercial use only, name the source).")
    if d.get("chyby_zdrojov"):
        msgs.append("upn: some land-use plan sources failed: " + ", ".join(x["zdroj"] for x in d["chyby_zdrojov"]))
    return " ".join(msgs) or None
