"""kataster_lv: build the URL of an LV extract (výpis z listu vlastníctva). No network.

The extract is behind Google reCAPTCHA; the user opens it in a browser and solves it
(the server never bypasses CAPTCHA), saves the page and imports it with kataster_lv_import.
"""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlencode

from pydantic import Field

from . import ku as ku_mod
from . import navod
from .cache import PERSONAL_TTL, Cache, parser_version, ts_iso
from .envelope import Envelope, KatasterError
from .normalize import parcel_number
from .parsers import lv as lv_parser
from .parsers import lv_pdf
from .parsers import nahlad as nahlad_parser

GENERATE_URL = "https://kataster.skgeodesy.sk/Portal45/api/Bo/GeneratePrfPublic"
LV_VER = parser_version(*lv_parser.PARSERS, *nahlad_parser.PARSERS, *lv_pdf.PARSERS)
MAX_BYTES = 20 * 1024 * 1024
MAX_FILES = 300
SUFFIXES = (".html", ".htm", ".xhtml", ".pdf")
IMPORT = "lv_import"


def lv_url(ku_kod: str, lv: str, output: str, parcels: list[tuple[str, str]]) -> str:
    params = {"prfNumber": lv, "cadastralUnitCode": ku_kod, "outputType": output}
    if parcels:
        by_reg: dict[str, list[str]] = {}
        for reg, num in parcels:
            by_reg.setdefault(reg, []).append(num)
        params["filter"] = "".join(f"parcels{reg}:{','.join(nums)};" for reg, nums in sorted(by_reg.items()))
    return f"{GENERATE_URL}?{urlencode(params, safe=':;,/')}"


def ku_code(header: str) -> str:
    """k.ú. code from the header: the extract has '871541 Vyšný Kubín', the preview only the name."""
    if header[:6].isdigit():
        return header[:6]
    hits = [u["kod"] for u in ku_mod.table()["_by_code"].values() if u["nazov"] == header.strip()]
    return hits[0] if len(hits) == 1 else header.strip() or "?"


def parse_page(raw: bytes) -> dict:
    """One saved page or PDF -> parsed LV (extract or preview), or KatasterError."""
    is_pdf = raw.startswith(b"%PDF")
    page = "" if is_pdf else raw.decode("utf-8", errors="replace")
    is_preview = "Náhľad listu vlastníctva" in page
    try:
        if is_pdf:
            return lv_pdf.parse_lv_pdf(raw)
        return nahlad_parser.parse_nahlad(page) if is_preview else lv_parser.parse_lv(page)
    except ValueError as e:
        if is_pdf:
            raise KatasterError("parser_drift", f"Not a readable LV extract PDF: {e}.") from e
        known = is_preview or "LISTU VLASTN" in page
        raise KatasterError(
            "parser_drift" if known else "invalid_input",
            f"Not a readable LV page: {e}. Save the extract (GeneratePrfPublic) as 'HTML only', "
            "or the 'Náhľad listu vlastníctva' page as 'Web page, complete'.",
        ) from e


def _files(path: str) -> list[Path]:
    fp = Path(path).expanduser()
    if fp.is_dir():  # 'web page, complete' adds a *_files folder next to each page: not descended into
        return sorted(f for f in fp.iterdir() if f.is_file() and f.suffix.lower() in SUFFIXES)
    if not fp.is_file():
        raise KatasterError("not_found", f"File or folder not found: {fp}")
    return [fp]


def _rank(data: dict) -> tuple:
    """Which of two copies of one LV wins: newer data date, then the extract over the preview."""
    raw = data["hlavicka"].get("Údaje platné k", "").strip()
    date: tuple = ()
    for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y"):
        try:
            p = datetime.strptime(raw, fmt)
            date = (p.year, p.month, p.day, p.hour, p.minute, p.second)
            break
        except ValueError:
            continue
    return date, data.get("zdroj_typ") != "nahlad_lv"


def _norm(text: str | None) -> str:
    return " ".join((text or "").casefold().split())


def lost(candidate: dict, previous: dict) -> dict[str, int]:
    """What the candidate no longer has compared with the stored LV: owners (name, birth date, IČO),
    parcels (register, number), buildings (súpisné číslo, parcel) and read parts. Counts only, no names."""
    def owners(d: dict) -> set:
        return {tuple(_norm(o.get(k)) for k in ("meno", "datum_narodenia", "ico")) for o in d["cast_b"]["vlastnici"]}

    def rows(d: dict, key: str, fields: tuple[str, ...]) -> set:
        return {tuple(r.get(k) for k in fields) for r in d.get(key) or []}

    old_u, new_u = previous.get("uplnost") or {}, candidate.get("uplnost") or {}
    out = {
        "vlastnici": len(owners(previous) - owners(candidate)),
        "parcely": len(rows(previous, "cast_a", ("register", "cislo")) - rows(candidate, "cast_a", ("register", "cislo"))),
        "stavby": len(rows(previous, "stavby", ("supisne_cislo", "parcela"))
                      - rows(candidate, "stavby", ("supisne_cislo", "parcela"))),
        "casti": sum(old_u.get(p) == "read" and new_u.get(p) != "read" for p in ("cast_a", "cast_b", "cast_c")),
    }
    return {k: v for k, v in out.items() if v}


NO_ENCUMBRANCE = {"bez tiarch.", "bez tiarch", "bez zápisu"}


def _owner_key(o: dict) -> tuple:
    unit = o.get("jednotka") or {}
    return (_norm(o.get("meno")), _norm(o.get("datum_narodenia")), _norm(o.get("ico")),
            tuple(_norm(str(unit.get(k) or "")) for k in ("druh", "vchod", "cislo")))


def _owner_out(o: dict, **extra) -> dict:
    out = {k: o[k] for k in ("meno", "datum_narodenia", "ico", "podiel", "jednotka") if o.get(k)}
    return {**out, **extra}


def _added_removed(old: dict, new: dict, show) -> dict:
    out = {"pribudli": [show(new[k]) for k in new.keys() - old.keys()],
           "ubudli": [show(old[k]) for k in old.keys() - new.keys()]}
    return {k: sorted(v, key=str) for k, v in out.items() if v}


def changes(first: dict, second: dict) -> dict:
    """What changed between two imports of the same LV, older -> newer by 'Údaje platné k' (then extract over
    preview). Owners by name, birth date or IČO and unit; parcels by register and number; buildings by súpisné
    číslo and parcel; encumbrances by text, only when both documents are of the same kind (the preview and the
    extract word part C differently). Local data only, no portal request."""
    old, new = (first, second) if _rank(first) <= _rank(second) else (second, first)

    def owners(d: dict) -> dict:
        return {_owner_key(o): o for o in (d.get("cast_b") or {}).get("vlastnici") or []}

    o_old, o_new = owners(old), owners(new)
    vl = _added_removed(o_old, o_new, _owner_out)
    shares = [_owner_out(o_new[k], podiel=[o_old[k].get("podiel"), o_new[k].get("podiel")])
              for k in o_old.keys() & o_new.keys()
              if (o_old[k].get("podiel") or "").replace(" ", "") != (o_new[k].get("podiel") or "").replace(" ", "")]
    if shares:
        vl["zmeneny_podiel"] = sorted(shares, key=str)

    def parcels(d: dict) -> dict:
        return {(r.get("register"), r.get("cislo")): r for r in d.get("cast_a") or []}

    def label(r: dict) -> str:
        return f"{r.get('register')} {r.get('cislo')}"

    p_old, p_new = parcels(old), parcels(new)
    pa = _added_removed(p_old, p_new, label)
    edited = []
    for k in sorted(p_old.keys() & p_new.keys(), key=str):
        diff = {f: [p_old[k].get(f), p_new[k].get(f)] for f in ("vymera_m2", "druh_pozemku")
                if p_old[k].get(f) != p_new[k].get(f)}
        if diff:
            edited.append({"parcela": label(p_new[k]), **diff})
    if edited:
        pa["zmenene"] = edited

    def buildings(d: dict) -> dict:
        return {(r.get("supisne_cislo"), r.get("parcela")): r for r in d.get("stavby") or []}

    st = _added_removed(buildings(old), buildings(new),
                        lambda r: f"súpisné číslo {r.get('supisne_cislo')} na parcele {r.get('parcela')}")
    out: dict = {
        "od": {"udaje_platne_k": old["hlavicka"].get("Údaje platné k"), "zdroj_typ": old.get("zdroj_typ")},
        "do": {"udaje_platne_k": new["hlavicka"].get("Údaje platné k"), "zdroj_typ": new.get("zdroj_typ")},
        **({"vlastnici": vl} if vl else {}), **({"parcely": pa} if pa else {}), **({"stavby": st} if st else {}),
    }
    if old.get("zdroj_typ") != new.get("zdroj_typ"):
        out["tarchy_neporovnane"] = "different document kinds (LV preview vs. extract word part C differently)"
    elif "unknown" in (old.get("tarchy"), new.get("tarchy")):
        out["tarchy_neporovnane"] = "part C missing or unreadable in one of the documents"
    else:
        def enc(d: dict) -> dict:
            return {_norm(t): t for t in d.get("cast_c") or [] if _norm(t) not in NO_ENCUMBRANCE}
        ta = _added_removed(enc(old), enc(new), lambda t: t)
        if ta:
            out["tarchy"] = ta
    out["bez_zmien"] = not any(k in out for k in ("vlastnici", "parcely", "stavby", "tarchy"))
    return out


def replace_decision(candidate: dict, previous: dict) -> tuple[bool, dict[str, int]]:
    """Does the candidate replace the stored copy of the same LV?
    A newer 'Údaje platné k' always wins (an owner may really have left: the loss is reported, not blocking);
    an older or unknown date never replaces a dated copy; a partial extract never replaces a full one;
    at the same date nothing may be lost (a truncated save) and the extract beats the preview."""
    old_partial = (previous.get("uplnost") or {}).get("rozsah") == "partial"
    if (candidate.get("uplnost") or {}).get("rozsah") == "partial" and not old_partial:
        return False, {}
    gone = lost(candidate, previous)
    (new_date, new_kind), (old_date, old_kind) = _rank(candidate), _rank(previous)
    if new_date != old_date:
        return (bool(new_date) and new_date > old_date), gone
    return (not gone and new_kind >= old_kind), gone


def store_import(cache: Cache, data: dict, names: list[str]) -> tuple[float, bool, dict[str, int], dict | None]:
    """Decide and write under one SQLite write lock; a rejected candidate keeps the stored row and its time.
    Also returns the copy that was stored before (None if there was none), for the comparison."""
    key = f"{ku_code(data['hlavicka'].get('Katastrálne územie', ''))}|{data['lv']}"
    with cache.db:
        cache.db.execute("BEGIN IMMEDIATE")
        previous = cache.get(IMPORT, LV_VER, key, PERSONAL_TTL)
        gone: dict[str, int] = {}
        before = previous[0]["lv"] if previous else None
        if previous:
            ok, gone = replace_decision(data, before)
            if not ok:
                return previous[1], False, gone, before
        ts = cache.put(IMPORT, LV_VER, key, {"zdroj": names[0], "subory": names, "lv": data})
    return ts, True, gone, before


def _coverage_warnings(env: Envelope, lv_no: str, data: dict) -> None:
    """Say what the document does not prove: unknown encumbrances, missing parts, a partial extract."""
    if data.get("tarchy") == "unknown":
        env.warn(f"LV {lv_no}: part C (encumbrances) is missing or empty; absence of encumbrances is not confirmed.")
    u = data.get("uplnost") or {}
    missing = [p[-1].upper() for p in ("cast_a", "cast_b", "cast_c") if u.get(p) == "missing"]
    if missing:
        env.warn(f"LV {lv_no}: part(s) {', '.join(missing)} not in the document; it may be incomplete (truncated save).")
    if data.get("jednotky_poznamka"):
        env.warn(f"LV {lv_no}: {data['jednotky_poznamka']}")
    elif u.get("rozsah") == "partial":
        env.warn(f"LV {lv_no}: partial extract (čiastočný výpis): it lists only selected parcels.")


def _summary(ku: str, data: dict, files: list[str], ts: float) -> dict:
    b = data.get("cast_b") or {}
    return {
        "ku_kod": ku, "lv": data["lv"], "zdroj_typ": data.get("zdroj_typ"), "subory": files,
        "udaje_platne_k": data["hlavicka"].get("Údaje platné k"), "parcely": len(data.get("cast_a") or []),
        "stavby": len(data.get("stavby") or []),
        **({"jednotky": data["jednotky_pocet"]} if data.get("jednotky_pocet") else {}),
        "vlastnici": len(b.get("vlastnici") or []), "tarchy": data.get("tarchy"), "uplnost": data.get("uplnost"),
        "importovane": ts_iso(ts),
    }


def register(mcp, app) -> None:

    @mcp.tool()
    async def kataster_lv(
        ku: Annotated[str, Field(description="Cadastral unit (k.ú.): name or 6-digit code.")],
        lv: Annotated[str, Field(description="LV number (číslo listu vlastníctva), e.g. from kataster_vlastnici.")],
        parcely: Annotated[list[str] | None, Field(description="Optional parcels for a partial extract (čiastočný výpis), e.g. ['E 503']. Register prefix required.")] = None,
        format: Annotated[Literal["html", "pdf"], Field(description="html can be imported with kataster_lv_import; pdf is for printing.")] = "html",
    ) -> dict:
        """URL of the LV extract (výpis z LV) on the ESKN portal and a guide (navod) for the user.

        Makes no network request. The portal shows a reCAPTCHA ('Nie som robot') that only the user
        may solve; this tool never bypasses it. The extract is the only public source of
        encumbrances (ťarchy, časť C), administrators and tenants. The guide explains LV preview vs.
        extract vs. official extract (eID, paid); walk the user through it one step at a time.
        sledovanie_zmien guides to the official ÚGKK change-tracking service (paid, account or eID); the server
        itself never re-checks the portal.
        """
        env = Envelope()
        try:
            unit = ku_mod.resolve(ku)
            if not lv.strip().isdigit():
                raise KatasterError("invalid_input", f"LV must be a number, not '{lv}'.")
            parsed = []
            for p in parcely or []:
                reg, num = parcel_number(p)
                if reg == "auto":
                    raise KatasterError("invalid_input", f"Give the register for '{p}', e.g. 'E {p}' or 'C {p}'.")
                parsed.append((reg, num))
            url = lv_url(unit["kod"], lv.strip(), format, parsed)
            env.source("eskn_vypis_lv", GENERATE_URL, oficialny=False, z_cache=False)
            if parsed:
                env.warn("Partial-extract filter syntax is verified only for one E parcel (parcelsE:503;); "
                         "for other combinations check that the extract lists the expected parcels.")
            return env.ok({
                "url": url,
                "ku": unit,
                "lv": lv.strip(),
                "ciastocny": bool(parsed),
                "navod": navod.lv(url),
                "sledovanie_zmien": navod.watch(),
            })
        except KatasterError as e:
            raise env.fail(e) from e

    @mcp.tool()
    async def kataster_lv_import(
        path: Annotated[str | None, Field(description="Saved LV page or PDF, or a FOLDER with several of them.")] = None,
        paths: Annotated[list[str] | None, Field(description="Several files or folders at once.")] = None,
        html: Annotated[str | None, Field(description="The HTML itself, instead of a path.")] = None,
    ) -> dict:
        """Read LV extracts (výpis z LV, HTML or PDF) and LV previews (Náhľad LV, HTML) saved from the browser.

        One file: returns the parsed LV: header (district, municipality, k.ú., date of data), part A (parcels with
        area, land type, location; codes translated by the legend; buildings in `stavby` with súpisné číslo,
        the parcel under the building, kind and the LV of the land), part B (owners with shares, acquisition titles,
        notes; administrators and tenants) and part C (encumbrances, ťarchy). A block of flats lists its units in
        `jednotky` (flat or non-residential premises, entrance, floor, share of the common parts) and each owner
        of a unit carries `jednotka`. zdroj_typ tells the input:
        vypis_lv_html, vypis_lv_pdf or nahlad_lv (the preview has no administrators/tenants section).
        A folder or several paths: a summary per LV (the same LV twice is merged: newer data, extract before
        preview), unreadable files are listed in varovania.
        When an earlier copy of the same LV exists (stored by a previous import, or another file of this call),
        `zmeny` lists what changed from the older to the newer data: owners added/removed and changed shares,
        parcels added/removed and changed area or land type, buildings, and encumbrances (only between documents
        of the same kind); `bez_zmien` is true when nothing changed. Makes no network request. Results are kept in the
        local personal-data cache for 7 days (owner-only permissions on POSIX); kataster_osoba_prehlad reads them.
        """
        env = Envelope()
        try:
            if sum(bool(x) for x in (path, paths, html)) != 1:
                raise KatasterError("invalid_input", "Give exactly one of path, paths or html.")
            if html:
                items = [("inline html", html.encode("utf-8"))]
            else:
                files = [f for p in ([path] if path else paths) for f in _files(p)]
                if not files:
                    raise KatasterError("not_found", "No .html, .htm or .pdf files there.")
                if len(files) > MAX_FILES:
                    raise KatasterError("invalid_input", f"{len(files)} files; import at most {MAX_FILES} at once.")
                items = []
                for f in files:
                    if f.stat().st_size > MAX_BYTES:
                        if len(files) == 1:
                            raise KatasterError("invalid_input", f"File too large ({f.stat().st_size} B).")
                        env.warn(f"{f.name}: skipped, too large ({f.stat().st_size} B).")
                        continue
                    items.append((str(f), f.read_bytes()))
            single = len(items) == 1 and not (path and Path(path).expanduser().is_dir()) and not paths
            best: dict[tuple[str, str], tuple[dict, list[str]]] = {}
            others: dict[tuple[str, str], list[dict]] = {}  # copies of the same LV in this call that lost
            for origin, raw in items:
                try:
                    data = parse_page(raw)
                except KatasterError as e:
                    if single:
                        raise
                    env.warn(f"{Path(origin).name}: not read ({e.kind}: {e.message})")
                    continue
                key = (ku_code(data["hlavicka"].get("Katastrálne územie", "")), data["lv"])
                if key in best:
                    old, names = best[key]
                    if replace_decision(data, old)[0]:
                        best[key] = (data, [origin, *names])  # names[0] is the stored document
                        others.setdefault(key, []).append(old)
                    else:
                        names.append(origin)
                        others.setdefault(key, []).append(data)
                else:
                    best[key] = (data, [origin])
            out = []
            for (ku, lv_no), (data, names) in best.items():
                if data.get("stavby_neprecitane"):
                    env.warn(f"LV {lv_no}: the extract lists buildings (stavby) that could not be read; "
                             "the LV preview (Náhľad LV) of the same LV is read reliably.")
                ts, saved, gone, before = store_import(app.osoby, data, names)
                data["ulozenie"] = {"stav": "stored" if saved else "preserved_existing"}
                bases = [*others.get((ku, lv_no), []), *([before] if before else [])]
                if bases:  # compare with the newest other copy: the stored one or another file of this call
                    data["zmeny"] = changes(max(bases, key=_rank), data)
                    data["sledovanie_zmien"] = navod.watch()
                what = ", ".join(f"{n} {k}" for k, n in gone.items())
                if saved:
                    env.source(IMPORT, names[0], oficialny=False, z_cache=False, cas=ts_iso(ts))
                    if gone:
                        env.warn(f"LV {lv_no}: newer data replaced the stored copy; no longer listed: {what} "
                                 "(a change of ownership, or check the document is complete).")
                else:
                    env.source(IMPORT, names[0], oficialny=False, z_cache=False)
                    env.warn(f"LV {lv_no}: not stored; the stored copy is kept (older or unknown date, partial "
                             "extract over a full one, or same date with less content"
                             + (f": {what}" if what else "") + "). The result describes the input; "
                             "kataster_osoba_prehlad keeps using the stored copy.")
                _coverage_warnings(env, lv_no, data)
                env.warn("Informative extract ('Výpis je nepoužiteľný na právne úkony'); data valid as of "
                         + data["hlavicka"].get("Údaje platné k", "?") + ".")
                summary = _summary(ku, data, names, ts)
                summary["ulozenie"] = data["ulozenie"]
                if "zmeny" in data:
                    summary["zmeny"] = data["zmeny"]
                if not saved:
                    summary["importovane"] = None
                out.append(summary)
            if single:
                return env.ok(next(iter(best.values()))[0])
            if not out:
                raise KatasterError("invalid_input", "None of the files is a readable LV page or PDF.",
                                    details=env.varovania)
            return env.ok({"lv": sorted(out, key=lambda x: (x["ku_kod"], int(x["lv"]) if x["lv"].isdigit() else 0)),
                           "pocet_lv": len(out), "pocet_suborov": len(items)})
        except KatasterError as e:
            raise env.fail(e) from e
