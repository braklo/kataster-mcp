"""Layer pamiatky: monument reserves and zones, UNESCO world heritage sites and their protection zones.

Data of the Monuments Board (Pamiatkový úrad SR) read from the state copy on Geocloud (MŽP SR), one WFS GetFeature
per layer by the parcel polygon, share computed locally. The copy states no date of the data. srsName is required:
without it the service answers in S-JTSK (EPSG:5514), every share would be 0 and look like 'nothing found', so an
answer in another CRS is an error. Nothing found is only said about these four layers at the time of the query. What
the copy does not have (protection zones of monuments, reserves and zones; single monuments; archaeological sites) is
always 'nezistene' with a guide.
"""

from shapely import make_valid
from shapely.geometry import Point, shape

from .. import geo
from ..envelope import KatasterError

URL = "https://gis.geocloud.gov.sk/geoserver/pusr/wfs"
SOURCE = "geocloud_pusr"
AUTHOR = "Pamiatkový úrad SR; kópia na Geocloude MŽP SR, dátum aktuálnosti neuvedený, údaje sú informatívne"
REGISTERS_URL = "https://www.pamiatky.sk/online-sluzby/registre-evidencie"
CRS = "EPSG:4326"  # GeoJSON comes in lon, lat

# type name, kind shown to the user, output field -> field of the service (the first one is the name, required)
LAYERS = [
    ("pamiatkove_rezervacie", "pamiatková rezervácia", {"nazov": "názov", "typ": "typ_pamiat", "cislo_uzpf": "Číslo_uz"}),
    ("pamiatkove_zony", "pamiatková zóna", {"nazov": "nazov_pz", "typ": "typ_pz", "cislo_uzpf": "cislo_uzpf"}),
    ("svk_unesco", "lokalita svetového dedičstva UNESCO", {"nazov": "nazov", "rok_zapisu": "zapis_rok"}),
    ("svk_unesco_op", "ochranné pásmo lokality UNESCO",
     {"nazov": "op_op_nazo", "predmet_ochrany": "op_op_enti", "rozhodnutie": "op_op_c_vy"}),
]
CHECKED = "pamiatkové rezervácie, pamiatkové zóny, lokality UNESCO a ich ochranné pásma"
NOT_FOUND = (f"V týchto vrstvách sa k času dotazu prekrytie nenašlo: {CHECKED}. Ostatné druhy pamiatkovej ochrany "
             "sa tu nezisťujú, pozri `nezistene`.")
NOTE = ("Hranice sú informatívne, nie na právne účely. Pri malom podiele môže ísť o nepresnosť hranice; "
        "over to na krajskom pamiatkovom úrade.")

UNKNOWN = {
    "ochranne_pasma_pamiatok": "Ochranné pásma pamiatok, pamiatkových rezervácií a zón táto kópia údajov neobsahuje "
                               "(okrem pásiem lokalít UNESCO).",
    "pamiatkove_objekty": "Jednotlivé národné kultúrne pamiatky (budovy a pozemky) táto kópia údajov neobsahuje.",
    "archeologicke_naleziska": "Archeologické náleziská táto kópia údajov neobsahuje.",
}
GUIDE = [
    f"Otvor evidencie Pamiatkového úradu SR: {REGISTERS_URL} (ochranné pásma, pamiatky, rezervácie, zóny) a hľadaj "
    "podľa obce a katastrálneho územia.",
    "Krajského pamiatkového úradu, v ktorého obvode pozemok leží, sa spýtaj, či sa parcely týka ochranné pásmo, "
    "pamiatka alebo archeologické nálezisko.",
]


def params(layer: str, fields: dict, t) -> dict:
    g = t.polygon if t.geom is not None else Point(t.lon, t.lat)
    return {"service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": f"pusr:{layer}",
            "outputFormat": "application/json", "srsName": CRS, "propertyName": ",".join([*fields.values(), "geom"]),
            "CQL_FILTER": f"INTERSECTS(geom,{geo.ewkt(g)})"}


def _text(v):
    v = " ".join(v.split()) if isinstance(v, str) else v
    return None if v in ("", "---") else v


def parse(data: dict, kind: str, fields: dict, t) -> list[dict]:
    """Rows of one layer that really overlap the parcel (or cover the point)."""
    features = data["features"]
    matched = data.get("numberMatched")
    if isinstance(matched, int) and matched > len(features):
        raise ValueError(f"{len(features)} of {matched} areas returned")
    if features:
        crs = ((data.get("crs") or {}).get("properties") or {}).get("name") or "none"
        if not crs.endswith("4326"):
            raise ValueError(f"coordinates in {crs}, expected {CRS}")
    out = []
    for f in features:
        p = f["properties"]
        name, *others = fields.items()
        row = {"druh": kind, name[0]: _text(p[name[1]])}
        if not row[name[0]]:
            raise ValueError(f"an area without a name ({f.get('id')})")
        row |= {k: _text(p[src]) for k, src in others if _text(p[src]) is not None}
        area = make_valid(shape(f["geometry"]))  # zone 13 of the copy crosses itself; intersection would fail
        if t.geom is not None:
            s = geo.share(area, t.geom)
            if s <= 0:
                continue  # common boundary only
            row["podiel"] = round(s, 4)
            if t.vymera_m2:
                row["vymera_m2"] = round(s * t.vymera_m2)
        elif not area.covers(Point(t.lon, t.lat)):
            continue
        out.append(row)
    return out


async def pamiatky(http, t) -> dict:
    areas = []
    for layer, kind, fields in LAYERS:
        data = await http.get_json(URL, params(layer, fields, t))
        try:
            areas += parse(data, kind, fields, t)
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            raise KatasterError("parser_drift", f"Geocloud monuments WFS answer changed ({layer}): {e}") from e
    return {
        "uzemia": areas,
        **({} if areas else {"vysledok": NOT_FOUND}),
        "nezistene": {k: {"stav": "nezistene", "dovod": why} for k, why in UNKNOWN.items()},
        "navod": GUIDE,
        "poznamka": NOTE,
    }
