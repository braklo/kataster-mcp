"""kataster_kontrola_prilohy: compare parcels listed in a contract annex with an imported LV.

The agent picks the rows from the annex; the tool compares them with the LV that kataster_lv_import stored.
No network request, nothing is written, owners are neither read from the input nor returned.
"""

import re
import warnings
from typing import Annotated

from pydantic import BaseModel, Field

from . import ku as ku_mod
from . import navod
from .cache import PERSONAL_TTL, ts_iso
from .envelope import Envelope, KatasterError
from .lv import IMPORT, LV_VER, lv_url, part_c_notes, seal_notes
from .normalize import fold, parcel_number

MAX_ROWS = 500
MAX_LABEL = 40
NOTE = "Informatívne porovnanie s dodaným výpisom, nie overenie zmluvy."

ABSENT = "Parcela na tomto LV nie je."
ABSENT_PARTIAL = "Parcela v dodanom čiastočnom výpise nie je. Doplň úplný výpis LV."
ABSENT_CUT = "Parcela sa v uloženom dokumente nenašla, ale dokument nie je celý (časť A alebo B chýba). Doplň úplný výpis LV."
ABSENT_PREVIEW = ("Parcela v uloženom náhľade LV nie je. Či náhľad ukazuje pri dlhom LV všetky parcely, nie je overené. "
                  "Doplň výpis LV.")
ABSENT_SKIPPED = ("Parcela sa medzi prečítanými riadkami nenašla, ale časť A obsahuje aj riadky, ktoré sa pre neobvyklý "
                  "tvar čísla parcely neprečítali (počet: {n}). Over ju priamo vo výpise.")
ABSENT_COUNT = ("Parcela sa medzi prečítanými nenašla, ale dokument uvádza iný počet parciel, než sa prečítalo ({counts}). "
                "Over ju priamo vo výpise.")
ABSENT_NO_COUNT = ("Parcela sa medzi prečítanými nenašla a dokument neuvádza čitateľný počet parciel (register {regs}), "
                   "takže sa nedá skontrolovať, či sa prečítali všetky. Over ju priamo vo výpise.")
ABSENT_UNKNOWN = ("Parcela sa nenašla, ale pri uloženom LV chýba údaj, či sa prečítali všetky riadky časti A. "
                  "Naimportuj výpis znova.")

with warnings.catch_warnings():
    # "register" shadows BaseModel.register (ABC helper); the field name is part of the public API.
    warnings.filterwarnings("ignore", message='Field name "register"')

    class AnnexRow(BaseModel):
        """Types are loose on purpose: an unreadable row is reported as neoverene, it does not fail the call."""
        riadok: int | str | None = Field(None, description=f"Where the row is in the annex, e.g. 7 or 'str. 2, r. 7' (at most {MAX_LABEL} characters). Never a person's name.")
        register: str | None = Field(None, description="C or E, as the annex says; never guess it.")
        cislo: int | str | None = Field(None, description="Whole parcel number, e.g. '12/3'.")
        vymera_m2: int | float | str | None = Field(None, description="Area in whole m² as written in the annex; null when it is missing or unreadable.")
        povodne_ku: str | None = Field(None, description="Original cadastral unit (pôvodné k.ú.) of the parcel, only when the annex states it.")


def area(value) -> int | None:
    """Whole m² or None; 291, 291.0 and '291' are the same area, '291 m²' or 291.5 is not readable."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, float):
        return int(value) if value.is_integer() and value >= 0 else None
    if isinstance(value, str):
        return int(value) if re.fullmatch(r"\s*[0-9]+\s*", value) else None
    return value if value >= 0 else None


def absence(data: dict) -> tuple[str, str, bool]:
    """(state, reason, would a new extract help) of a parcel the document does not list. The parser recognises a
    partial extract, it never proves a full one: 'rozdiel' needs an extract without the partial heading that goes on
    past part A, has no unread parcel rows and states, under each register heading it has, the number of parcels that
    was read. A missing count of unread rows is unknown, not zero; a stated number that matches proves nothing."""
    cover = data.get("uplnost") or {}
    skipped, stated = cover.get("cast_a_neprecitane_riadky"), cover.get("parcely_podla_hlavicky")
    if cover.get("rozsah") == "partial":
        return "neoverene", ABSENT_PARTIAL, True
    if cover.get("cast_b") in (None, "missing") or (cover.get("cast_a") != "read" and not skipped):
        return "neoverene", ABSENT_CUT, True
    if data.get("zdroj_typ") == "nahlad_lv":
        return "neoverene", ABSENT_PREVIEW, True
    if skipped is None or stated is None:
        return "neoverene", ABSENT_UNKNOWN, True
    if skipped:
        return "neoverene", ABSENT_SKIPPED.format(n=skipped), False
    differ = [f"register {reg}: uvedené {n['uvedene']}, prečítané {n['precitane']}"
              for reg, n in stated.items() if n["stav"] == "mismatch"]
    if differ:
        return "neoverene", ABSENT_COUNT.format(counts="; ".join(differ)), False
    untold = [reg for reg, n in stated.items() if n["stav"] == "unknown"]
    if untold:
        return "neoverene", ABSENT_NO_COUNT.format(regs=", ".join(untold)), False
    return "rozdiel", ABSENT, False


def original_units(rows: list[dict]) -> str:
    names = sorted({(r.get("povodne_ku") or "").strip() for r in rows})
    return ", ".join(n or "neuvedené" for n in names)


def same_unit(wanted: str, row: dict, legend: dict) -> bool:
    """The LV shows the original k.ú. as a code explained by its legend; the annex may give either of them."""
    value = (row.get("povodne_ku") or "").strip()
    names = {value, *(t for pair in legend.items() if value in pair for t in pair)} if value else set()
    return fold(wanted) in {fold(n) for n in names}


def check_row(row: AnnexRow, data: dict, index: dict[tuple[str, str], list[dict]]) -> dict:
    """State of one annex row: {stav} for a match, else also pole, priloha, lv and dovod."""
    def out(stav: str, pole: str, priloha, lv, dovod: str | None = None) -> dict:
        return {**({"parcela": label} if label else {}), "stav": stav, "pole": pole, "priloha": priloha, "lv": lv,
                **({"dovod": dovod} if dovod else {})}

    label = None
    try:
        reg, num = parcel_number(str(row.cislo if row.cislo is not None else ""), (row.register or "").strip() or "auto")
    except KatasterError:  # the text itself is not repeated: it may be anything from the annex
        return out("neoverene", "parcela", None, None, "Register alebo číslo parcely sa v riadku nedá prečítať.")
    if reg == "auto":
        return out("neoverene", "register", None, None, "Riadok neuvádza register (C alebo E); C a E sú rôzne parcely.")
    label = f"{reg} {num}"
    found = index.get((reg, num), [])
    if not found:
        stav, dovod, _ = absence(data)
        other = "E" if reg == "C" else "C"
        if (other, num) in index:
            dovod += f" Rovnaké číslo má na LV parcela registra {other}."
        return out(stav, "parcela", label, None, dovod)
    wanted = (row.povodne_ku or "").strip()
    unconfirmed = False  # the only parcel of that number, but its original k.ú. is not the one the annex states
    if wanted:
        hits = [r for r in found if same_unit(wanted, r, (data.get("legenda") or {}).get("povodne_ku") or {})]
        unconfirmed = not hits and len(found) == 1
        if not hits and not unconfirmed:
            return out("neoverene", "povodne_ku", wanted if len(wanted) <= MAX_LABEL else None, original_units(found),
                       "Parcela s týmto registrom a číslom na LV je, ale pôvodné katastrálne územie sa nezhoduje "
                       "alebo ho LV neuvádza.")
        found = hits or found
    if len(found) > 1:
        return out("neoverene", "povodne_ku", None, original_units(found),
                   f"Parcela s týmto registrom a číslom je na LV {len(found)}×; vyber pôvodné katastrálne územie: "
                   f"{original_units(found)}.")
    ours, theirs = area(row.vymera_m2), found[0].get("vymera_m2")
    theirs = theirs if isinstance(theirs, int) else None
    if unconfirmed:  # the area is compared all the same: a different one is a difference whatever the k.ú. is
        if None not in (ours, theirs) and ours != theirs:
            return out("rozdiel", "vymera_m2", ours, theirs, "Pôvodné katastrálne územie z prílohy sa nedalo overiť "
                       f"(na LV: {original_units(found)}).")
        return out("neoverene", "povodne_ku", wanted if len(wanted) <= MAX_LABEL else None, original_units(found),
                   ("Výmera sa nedala porovnať" if None in (ours, theirs) else "Výmera sedí")
                   + " a pôvodné katastrálne územie sa nedalo overiť: na LV je iné alebo nie je uvedené.")
    if ours is None:
        return out("neoverene", "vymera_m2", None, theirs, "Výmera v riadku chýba alebo to nie je celé číslo v m².")
    if theirs is None:
        return out("neoverene", "vymera_m2", ours, None, "Výmera parcely sa na LV neprečítala.")
    if ours != theirs:
        return out("rozdiel", "vymera_m2", ours, theirs)
    return {"parcela": label, "stav": "zhoda"}


def compare(rows: list[AnnexRow], data: dict) -> tuple[dict, list[dict], list[str]]:
    """(counts by state, details of everything but matches in annex order, warnings)."""
    index: dict[tuple[str, str], list[dict]] = {}
    for r in data.get("cast_a") or []:
        index.setdefault((r.get("register"), r.get("cislo")), []).append(r)
    counts = {"zhoda": 0, "rozdiel": 0, "neoverene": 0}
    details, notes, places = [], [], {}
    for i, row in enumerate(rows, 1):
        place = row.riadok.strip() if isinstance(row.riadok, str) else row.riadok
        if place in (None, "") or len(str(place)) > MAX_LABEL:
            place = f"položka {i}"
            notes.append(f"Some rows have no usable 'riadok' (missing or over {MAX_LABEL} characters); they are "
                         "called 'položka N' by their order in the input.")
        res = check_row(row, data, index)
        counts[res["stav"]] += 1
        if res.get("parcela"):
            places.setdefault((res["parcela"], fold(row.povodne_ku or "")), []).append(str(place))
        if res["stav"] != "zhoda":
            details.append({"riadok": place, **res})
    for (parcel, _), where in places.items():
        if len(where) > 1:
            notes.append(f"{parcel} is in the annex {len(where)} times (riadok {', '.join(where)}); "
                         "each row was compared separately.")
    return {**counts, "spolu": len(rows)}, details, notes


def seal_warnings(lv_no: str, data: dict) -> list[str]:
    """A seal (plomba) never changes the state of a row: the rows are compared with the document as it is."""
    state = data.get("plomby_stav")
    late = data.get("neulozene_ciastocne_vypisy") or []  # not stored, but their seals are known
    if state == "not_found" and not late:
        return []
    if state != "found" and late:
        state = "found" if any(n["plomby"] for n in late) else "unread"
    name = f"LV {lv_no}"
    if state == "found":
        more = ("the proceeding marked by the seal (plomba) may change the data the annex was compared with; the states of the "
                "rows do not reflect it.")
    elif state in ("unread", "mentioned"):
        more = "whether a proceeding is pending (seal, plomba) could not be verified."
    else:
        more = ("whether a proceeding is pending (seal, plomba) could not be verified: the stored LV preview is not read "
                "for seals. Check the page itself or import the extract (výpis z LV).")
    return [*seal_notes(name, data), *part_c_notes([(name, data)]), f"{name}: {more}"]


def stored_lv(app, unit: dict, lv_no: str, url: str) -> tuple[dict, float]:
    """The LV kept by kataster_lv_import, or an error that guides to the import. Reads only."""
    hit = app.osoby.get(IMPORT, LV_VER, f"{unit['kod']}|{lv_no}", PERSONAL_TTL)
    if hit:
        return hit[0]["lv"], hit[1]
    if app.osoby.get(IMPORT, LV_VER, f"{unit['nazov']}|{lv_no}", PERSONAL_TTL):
        raise KatasterError(
            "ambiguous", f"The imported preview of LV {lv_no} names its k.ú. only as '{unit['nazov']}' and several k.ú. "
            "share that name, so it cannot be matched to the code. Import the LV extract, which carries the code.",
            navod=navod.lv(url))
    raise KatasterError(
        "not_found", f"LV {lv_no} in k.ú. {unit['kod']} {unit['nazov']} is not among the imported LVs (not imported, "
        "older than 7 days, or read by an earlier version of this server). Save the extract (or use the saved file "
        "again) and call kataster_lv_import, then repeat this call.",
        navod=navod.lv(url))


def register(mcp, app) -> None:

    @mcp.tool()
    async def kataster_kontrola_prilohy(
        ku: Annotated[str, Field(description="Cadastral unit (k.ú.) of the LV: name or 6-digit code.")],
        lv: Annotated[str, Field(description="LV number (číslo listu vlastníctva).")],
        riadky: Annotated[list[AnnexRow], Field(description=f"Rows of the annex to check, at most {MAX_ROWS} per call.")],
    ) -> dict:
        """Compare parcels and areas listed in a contract annex with an LV imported by kataster_lv_import.

        Pick only the rows to check from the annex: place in the annex, register, whole parcel number, area in m².
        Do not send the contract or any names. Import the LV first; without it the error carries a guide (navod).
        Rows are paired by register and whole number (C 12/3 and E 12/3 are different parcels) and, when the row
        states it, by the original k.ú.; the area must be equal to the m². An original k.ú. that the LV does not
        confirm is neoverene, but a different area of the only such parcel is still rozdiel.
        `pocty` counts the rows by state: zhoda (match), rozdiel (difference), neoverene (not verified).
        `podrobnosti` lists only the last two, with the field, the value in the annex and on the LV. A parcel missing
        from the LV is rozdiel only for an extract not marked as partial, with all rows of part A read and
        the stated number of parcels equal to the number read; otherwise it is neoverene (a partial extract or a
        preview needs a full extract, an unread row or number needs a look into the saved one). An annex may cover
        several LVs, so a parcel not on this LV is not by itself an error of the annex: check the other LV. Other
        parcels on the LV are not reported.
        A seal (plomba: a pending land registry proceeding) on the LV is a warning, it changes no state; without that
        warning say only that none was found in this extract as of its date, never that the LV has none. For a preview
        that replaced an extract with a seal, a warning tells the seal and the date of that older extract. The same for the
        seal of a newer partial extract that was not stored: the annex was compared with the older data of the whole LV.
        Informative comparison with the supplied extract, not a verification of the contract. Land type, owners and
        encumbrances are not compared. Makes no network request and stores nothing.
        """
        env = Envelope()
        try:
            unit = ku_mod.resolve(ku)
            lv_no = lv.strip()
            if not lv_no.isdigit():
                raise KatasterError("invalid_input", f"LV must be a number, not '{lv}'.")
            if not riadky:
                raise KatasterError("invalid_input", "Give at least one row of the annex.")
            if len(riadky) > MAX_ROWS:
                raise KatasterError("invalid_input", f"{len(riadky)} rows; at most {MAX_ROWS} per call. Split the list.")
            url = lv_url(unit["kod"], lv_no, "html", [])
            data, ts = stored_lv(app, unit, lv_no, url)
            counts, details, notes = compare(riadky, data)
            env.source(IMPORT, "local cache (kataster_lv_import)", oficialny=False, z_cache=True, cas=ts_iso(ts))
            for n in [*seal_warnings(lv_no, data), *notes]:
                env.warn(n)
            missing = [d for d in details if d["pole"] == "parcela" and d.get("parcela")]
            if missing:
                env.warn(f"{len(missing)} parcel(s) of the annex are not in this document. The annex may cover several "
                         "LVs; check which LV each of them belongs to.")
            partial = (data.get("uplnost") or {}).get("rozsah") == "partial"
            return env.ok({
                "ku": {k: unit[k] for k in ("kod", "nazov")},
                "lv": lv_no,
                "udaje_platne_k": data["hlavicka"].get("Údaje platné k"),
                "zdroj_typ": data.get("zdroj_typ"),
                "rozsah_vypisu": "čiastočný" if partial else "bez označenia čiastočný",
                "importovane": ts_iso(ts),
                "pocty": counts,
                "podrobnosti": details,
                **({"navod": navod.lv(url)} if missing and absence(data)[2] else {}),
                "poznamka": NOTE,
            })
        except KatasterError as e:
            raise env.fail(e) from e
