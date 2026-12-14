"""Protection zones (ochranné pásma) of roads and power lines from ZBGIS line objects.

Widths as the law gives them (wording checked 2026-12-12):
- power lines, § 43 ods. 2 zákona č. 251/2012 Z. z., measured from the outermost conductor on both sides:
  1-35 kV 10 m (7 m in a continuous forest aisle; insulated conductors 4 m / 2 m, hung cable 1 m), over 35 to
  110 kV 15 m, over 110 to 220 kV 20 m, over 220 to 400 kV 25 m, over 400 kV 35 m. ZBGIS has the line axis and
  not the conductor type, so the zone is computed from the axis and is wider by the spacing of the conductors.
- roads, § 11 zákona č. 135/1961 Zb. with § 15 ods. 3 vyhlášky č. 35/1984 Zb., measured from the road axis on both
  sides, only outside the built-up area (or the area meant for continuous building): motorway and expressway
  100 m, class I 50 m, class II 25 m, class III 20 m, local roads of class I and II 15 m. Class from the official
  road number (§ 3 of the decree: 1-2 digits I, 3 digits II, 4-5 digits III), else from `Typ cesty`.
Railways, gas and water are out of scope. Everything here is approximate.
"""

import re

LAW_POWER = "§ 43 ods. 2 zákona č. 251/2012 Z. z."
LAW_ROAD = "§ 11 zákona č. 135/1961 Zb., § 15 ods. 3 vyhlášky č. 35/1984 Zb."
FROM_POWER = ("outermost conductor; ZBGIS has the line axis, so the real zone is wider by the conductor spacing "
              "(1-35 kV: 7 m in a continuous forest aisle, less for insulated conductors or a hung cable)")
FROM_ROAD = "road axis, only outside the built-up area of the municipality"
NOTE = ("Protection zones are approximate (widths by law, lines from ZBGIS). Binding data: the line operator, "
        "or the road administration authority (cestný správny orgán) for roads.")

_POWER = ((35, 10), (110, 15), (220, 20), (400, 25))


def power_width(kv: float | None) -> int | None:
    if kv is None or kv < 1:
        return None  # below 1 kV § 43 ods. 2 sets no zone; unknown voltage: not determined
    for limit, width in _POWER:
        if kv <= limit:
            return width
    return 35


def road_class(number: str | None, typ: str | None) -> str | None:
    """'D' motorway or expressway, 'I', 'II', 'III', 'MK' local road of unknown class, or None (no zone)."""
    n = (number or "").strip().upper()
    if re.fullmatch(r"[DR]\d+", n):
        return "D"
    if n.isdigit():
        return {1: "I", 2: "I", 3: "II", 4: "III", 5: "III"}.get(len(n))
    t = (typ or "").lower()
    if "diaľnic" in t or "rýchlostn" in t:
        return "D"
    m = re.search(r"([123])\.\s*triedy", t)
    if m:
        return {"1": "I", "2": "II", "3": "III"}[m.group(1)]
    if "ulica" in t or "miestn" in t:
        return "MK"
    return None  # forest and field roads (účelové komunikácie): no statutory zone


_ROAD = {"D": 100, "I": 50, "II": 25, "III": 20}


def zone(desc: dict) -> dict | None:
    """The zone rule for one described line object (zbgis.describe), without the parcel."""
    if desc["druh"] == "elektricke_vedenie":
        w = power_width(desc.get("napatie_kv"))
        z = {"sirka_m": w, "meria_sa_od": FROM_POWER, "predpis": LAW_POWER}
        if w is None:
            z["poznamka"] = "voltage unknown or below 1 kV: zone not determined"
        return z
    if desc["druh"] == "cesta":
        cls = road_class(desc.get("cislo_cesty"), desc.get("typ"))
        if cls is None:
            return None
        z = {"trieda": cls, "sirka_m": _ROAD.get(cls), "meria_sa_od": FROM_ROAD, "predpis": LAW_ROAD,
             "zavisi_od_zastavaneho_uzemia": True}
        if cls == "MK":
            z["poznamka"] = "local road: its class (I/II have 15 m) is not in ZBGIS, zone not determined"
        return z
    return None


def reach(z: dict, geom_m, parcel_m) -> dict:
    """Does the zone (axis buffer) reach the parcel, and over how many m²."""
    w = z.get("sirka_m")
    if w is None:
        return {"zasahuje": None, "plocha_zasahu_m2": None}
    area = float(geom_m.buffer(w, cap_style="flat").intersection(parcel_m).area)
    return {"zasahuje": area > 0, "plocha_zasahu_m2": round(area, 1)}


def apply_built_up(z: dict, in_built_up: bool | None) -> dict:
    """Road zones hold only outside the built-up area; unknown position makes them conditional."""
    if not z.get("zavisi_od_zastavaneho_uzemia") or z.get("sirka_m") is None:
        return z
    if in_built_up is True:
        return {**z, "plati": False, "zasahuje": False, "plocha_zasahu_m2": 0.0,
                "poznamka": "parcel lies in the built-up area: road zones do not apply there"}
    if in_built_up is None:
        return {**z, "plati": None, "poznamka": "built-up area not determined: the zone holds only if the parcel "
                                                "lies outside it"}
    return {**z, "plati": True}
