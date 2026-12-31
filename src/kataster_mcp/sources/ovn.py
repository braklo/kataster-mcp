"""Usual rent of farmland (obvyklá výška nájomného) per cadastral unit: open data of MPRV SR.

One CSV a year in the national open data catalogue (NKOD, series "Obvyklá výška nájomného"), CC BY 4.0, one number in
€/ha for each cadastral unit, no split by kind of land (verified 2026-12-27: 3559 rows, all our units). Law:
§ 1 ods. 3 zákona č. 504/2003 Z. z., method § 5 vyhlášky č. 172/2018 Z. z.

A new year is published in July and corrected later: change YEAR and DIST_ID, and HEADER if it differs.
Pitfalls: the names and the order of columns differ between years, so the header must match exactly; an asterisk
marks a calculated value, not a reported rent; names of units differ from the cadastre, so rows pair by code only.
"""

import csv
import io
import re

from ..cache import DAY, parser_version
from ..envelope import KatasterError
from .pu import DOWNLOAD, _decode

SOURCE = "mprv_ovn"
URL = "https://data.slovensko.sk (MPRV SR: obvyklá výška nájomného)"
TTL_DAYS = 30
YEAR = 2025
DIST_ID = "2caf0ec5-93b1-49bc-ac43-7ee39ead63b4"
HEADER = ["cadastral_area_id", "kataster", "okres", "eur/ha", "poznámka"]
MIN_ROWS = 3000  # fewer readable rows: a cut or changed file, not a few bad rows

NOTE = (
    "average agreed rent for the whole cadastral unit, for farmland leased for farming by a business, without the "
    "land tax (§ 1 ods. 3 zákona č. 504/2003 Z. z., § 4 ods. 3 and § 5 vyhlášky č. 172/2018 Z. z.). Not the rent of "
    "this parcel or of its kind of land, and not a market offer")
CALCULATED = (
    "NOT a rent reported from leases but a calculation by § 5 ods. 4 vyhlášky č. 172/2018 Z. z.: 2 % of the value of "
    "arable land in the cadastral unit (annex 1 of zákon č. 582/2004 Z. z.; if it has none, the highest one of the "
    "neighbouring units), used when the reported leases cover less than a third of its farmland or there are none. For "
    "farmland leased for farming by a business; for the whole cadastral unit, not for this parcel or its kind of land, "
    "and not a market offer")
AREA_NOTE = ". prepocet_na_parcelu_eur_rok only multiplies it by the area of the parcel"
MISSING = "Katastrálne územie v súbore MPRV SR nie je."
UNREADABLE = "Riadok katastrálneho územia v súbore MPRV SR sa nedá spoľahlivo prečítať."


def _rate(eur: str, mark: str):
    """[€/ha, calculated] or None; the file writes a decimal comma, anything else is not guessed."""
    if not re.fullmatch(r"\d{1,4}(,\d{1,2})?", eur) or mark not in ("", "*"):
        return None
    value = float(eur.replace(",", "."))
    return [value, mark == "*"] if value > 0 else None


def parse_csv(raw: bytes) -> dict:
    """Cadastral unit code -> [€/ha, calculated], or None for a row that cannot be read."""
    rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(_decode(raw)), delimiter=";")]
    if not rows or rows[0] != HEADER:
        raise ValueError(f"columns are not {HEADER}: {rows[0] if rows else 'empty file'}")
    out: dict = {}
    for r in rows[1:]:
        if not r or not re.fullmatch(r"\d{6}", r[0]):
            continue
        rate = _rate(r[3], r[4]) if len(r) == len(HEADER) else None
        out[r[0]] = rate if out.get(r[0], rate) == rate else None  # two different rows: neither is certain
    readable = sum(v is not None for v in out.values())
    if readable < MIN_ROWS:
        raise ValueError(f"only {readable} readable rows")
    return out


VERSION = parser_version(parse_csv, _rate, _decode)


async def _table(http, store) -> dict:
    key = f"{YEAR}|{DIST_ID}"
    hit = store.get(SOURCE, VERSION, key, TTL_DAYS * DAY) if store is not None else None
    if hit is not None:
        return hit[0]
    resp = await http.get(DOWNLOAD + DIST_ID)
    try:
        table = parse_csv(resp.content)
    except ValueError as e:
        raise KatasterError("parser_drift", f"MPRV usual rent table ({YEAR}) changed: {e}") from e
    if store is not None:
        store.put(SOURCE, VERSION, key, table)
    return table


async def obvykle_najomne(http, t, store=None) -> dict:
    if not t.ku_kod:
        raise KatasterError("invalid_input", "The usual rent needs a parcel (ku + cislo), not a point.")
    table = await _table(http, store)
    rate = table.get(t.ku_kod)
    if rate is None:
        return {"ku_kod": t.ku_kod, "rok": YEAR, "stav": "nezistene",
                "dovod": UNREADABLE if t.ku_kod in table else MISSING}
    eur_ha, calculated = rate
    out = {"ku_kod": t.ku_kod, "rok": YEAR, "eur_ha": eur_ha, "vypocitane": calculated}
    note = CALCULATED if calculated else NOTE
    if t.vymera_m2:
        out["prepocet_na_parcelu_eur_rok"] = round(eur_ha * t.vymera_m2 / 10000, 2)
        note += AREA_NOTE
    return {**out, "poznamka": note}
