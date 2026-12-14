"""Layer geologia: ŠGÚDŠ registers via ArcGIS identify on ags.geology.sk (one request per service).

Services (WebServices/*/MapServer, capabilities Map,Query,Data; copyrightText: free public access, use requires
the ŠGÚDŠ copyright notice): SD slope deformations, RADON radon risk, LOZISKA deposits (OVL, CHLÚ, DP, non-reserved
minerals), SBD old mine works. Identify returns coded values already translated and fields under their aliases.
Personal fields (who processed a record) are not passed on.
"""

from .. import geo
from ..envelope import KatasterError

BASE = "https://ags.geology.sk/arcgis/rest/services/WebServices"
SOURCE = "sgudds_geology"
AUTHOR = "© ŠGÚDŠ (Štátny geologický ústav Dionýza Štúra)"
DEPOSIT_LAYERS = "all:0,1,2,3"  # OVL, CHLÚ, DP, non-reserved minerals (not reserve blocks or exploration)
NOTE = ("Registre ŠGÚDŠ (svahové deformácie, radónové riziko, ložiská, staré banské diela): prehľadné mapy, nie "
        "inžinierskogeologický prieskum pozemku. Prázdny zoznam znamená, že register tu nič nemá, nie že riziko nie je.")


def _attrs(r: dict) -> dict:
    return {k: v for k, v in r["attributes"].items() if v not in ("Null", "", " ", None)}


def _num(text: str | None) -> float | None:
    try:
        return float(str(text).replace(",", "."))
    except (TypeError, ValueError):
        return None


def parse_landslides(results: list, t, share) -> list[dict]:
    out = []
    for r in results:
        a = _attrs(r)
        row = {"registracne_cislo": a.get("Registračné číslo"), "typ": a.get("Typ svahovej deformácie"),
               "stupen_aktivity": a.get("Stupeň aktivity"), "plocha_ha": _num(a.get("Celková plocha [ha]")),
               "lokalita": a.get("Lokalita")}
        rings = (r.get("geometry") or {}).get("rings")
        row.update(share(t, rings))
        out.append({k: v for k, v in row.items() if v is not None})
    return out


def parse_radon(results: list) -> list[str]:
    return sorted({_attrs(r).get("Radónové riziko") for r in results} - {None})


def parse_deposits(results: list) -> list[dict]:
    out = []
    for r in results:
        a = _attrs(r)
        row = {"vrstva": r.get("layerName"), "lozisko": a.get("Názov ložiska"), "nerast": a.get("Nerast"),
               "surovina": a.get("Surovina"), "dobyvaci_priestor": a.get("Názov DP"), "chlu": a.get("Názov CHLÚ"),
               "organizacia": a.get("Organizácia"), "vyuzitie": a.get("Znak využitia")}
        row = {k: v for k, v in row.items() if v not in (None, "-")}
        if row not in out:
            out.append(row)
    return out


def parse_mine_works(results: list) -> list[dict]:
    return [{k: v for k, v in {"nazov": a.get("Názov"), "typ": a.get("Typ objektu"), "surovina": a.get("Špecifikácia suroviny"),
                                "prejav": a.get("Prejav na povrchu")}.items() if v is not None}
            for a in (_attrs(r) for r in results)]


async def geologia(http, t) -> dict:
    from .layers import _check_ags, _share_and_area, identify_params  # late: layers imports this module

    point = t.geom is None

    async def identify(service: str, layers: str, geometry: bool) -> list:
        data = await http.get_json(f"{BASE}/{service}/MapServer/identify",
                                   identify_params(t, layers, geometry, point_only=point))
        return _check_ags(data, f"ŠGÚDŠ {service}")

    try:
        out = {
            "svahove_deformacie": parse_landslides(await identify("SD", "all", True), t, _share_and_area),
            "radonove_riziko": parse_radon(await identify("RADON", "all", False)),
            "loziska": parse_deposits(await identify("LOZISKA", DEPOSIT_LAYERS, False)),
            "stare_banske_diela": parse_mine_works(await identify("SBD", "all", False)),
        }
    except (KeyError, TypeError, AttributeError) as e:
        raise KatasterError("parser_drift", f"ŠGÚDŠ identify answer changed: {e}") from e
    out["v_dobyvacom_priestore"] = any(d.get("vrstva", "").endswith("DP") for d in out["loziska"])
    out["poznamka"] = NOTE
    out["copyright"] = AUTHOR
    return out
