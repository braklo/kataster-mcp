"""Layer voda: chránené vodohospodárske oblasti (CHVO, VÚVH WFS, NV 527/2023) and what is not public.

CHVO: one WFS GetFeature by the box of the parcel (lat,lon order with the urn CRS; lon,lat with EPSG:4326 gives
nothing), share computed locally. Protection zones of water sources (PHO/OPVZ) are not publicly available
(restricted under INSPIRE Art. 13(1)(b)), so the layer says so with a guide; the IEP analytic buffer layer is
not a zone and is not used. EGMS ground motion: only a guide (download needs an EU Login token).
"""

from shapely.geometry import Point, shape

from .. import geo
from ..envelope import KatasterError

URL = "https://geoserver.vuvh.sk/arcgis/services/NIPI/ChraneneVodohospodarskeOblasti/MapServer/WFSServer"
SOURCE = "vuvh_chvo"
TYPE = "CHVO_2024"
LICENCE = "VÚVH, CC BY 4.0"
POINT_PAD_DEG = 0.00002
EGMS_URL = "https://egms.land.copernicus.eu/"

PHO = {
    "stav": "nezistene",
    "dovod": "Ochranné pásma vodárenských zdrojov nie sú verejne prístupné (VÚVH, prístup obmedzený podľa čl. 13 ods. 1 "
             "písm. b) smernice INSPIRE); verejná analytická vrstva IEP nie je vymedzenie pásma, preto sa nepoužíva.",
    "navod": [
        "O ochrannom pásme vodárenského zdroja rozhodol okresný úrad (odbor starostlivosti o životné prostredie, "
        "úsek štátnej vodnej správy): spýtaj sa okresného úradu, v ktorého obvode pozemok leží.",
        "Informáciu vie dať aj vodárenská spoločnosť, ktorá zdroj prevádzkuje, alebo obec (územný plán preberá "
        "ochranné pásma).",
    ],
}


def params(t) -> dict:
    if t.geom is not None:
        minx, miny, maxx, maxy = t.geom.bounds
    else:
        minx, miny, maxx, maxy = (t.lon - POINT_PAD_DEG, t.lat - POINT_PAD_DEG, t.lon + POINT_PAD_DEG, t.lat + POINT_PAD_DEG)
    return {"service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": TYPE, "outputFormat": "GEOJSON",
            "bbox": f"{miny:.7f},{minx:.7f},{maxy:.7f},{maxx:.7f},urn:ogc:def:crs:EPSG::4326"}


def parse_chvo(data: dict, t) -> list[dict]:
    out = []
    for f in data["features"]:
        g = shape(f["geometry"])
        name = f["properties"].get("Názov") or f["properties"].get("Nazov")
        if t.geom is not None:
            s = geo.share(g, t.geom)
            if s <= 0:
                continue  # the box touched the area, the parcel does not
            row = {"nazov": name, "podiel": round(s, 4)}
            if t.vymera_m2:
                row["vymera_m2"] = round(s * t.vymera_m2)
        else:
            if not g.covers(Point(t.lon, t.lat)):
                continue
            row = {"nazov": name}
        out.append(row)
    return out


def egms(t) -> dict:
    return {"navod": [
        f"Pohyby terénu (satelitné InSAR merania) ukazuje Copernicus EGMS Explorer: otvor {EGMS_URL} a nájdi bod "
        f"{t.lat:.5f}, {t.lon:.5f} (lat, lon).",
        "Prehliadanie je bez registrácie; sťahovanie dát vyžaduje EU Login. Server EGMS sám nesťahuje.",
    ], "odkaz": EGMS_URL}


async def voda(http, t) -> dict:
    data = await http.get_json(URL, params(t))
    try:
        chvo = parse_chvo(data, t)
    except (KeyError, TypeError, ValueError) as e:
        raise KatasterError("parser_drift", f"VÚVH CHVO WFS answer changed: {e}") from e
    return {"chvo": chvo, "v_chvo": bool(chvo), "ochranne_pasma_vodnych_zdrojov": PHO, "egms": egms(t),
            "poznamka": "CHVO podľa nariadenia vlády 527/2023 Z. z. (VÚVH, CC BY 4.0)."}
