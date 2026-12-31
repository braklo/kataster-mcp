"""kataster_sprava: parcel report, usually one A4 page (HTML for print, or Markdown), from queries the server already makes.

It calls the server's own tools (kataster_parcela, kataster_vrstvy, kataster_mapa, optionally kataster_vlastnici),
so caching, pace and the daily owner cap apply unchanged. Every finding names its source; a layer that failed or
has no public source is listed as 'nezistené' with the reason. No verdict ('one can build here') and no traffic
light. Owners only on explicit request: they count towards the daily cap and the file goes to the data directory
with owner-only permissions and '_osobne-udaje' in its name.
"""

import base64
import json
import os
import re
import time
from html import escape
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from . import navod, osoba
from .lv import IMPORT, _date_key, has_seal, ku_code, lv_url, part_c_state
from .cache import O_BINARY, restrict, ts_iso
from .envelope import Envelope, KatasterError

LAYERS = ["zastavane_uzemie", "bpej", "zaplavy", "ochrana", "pamiatky", "siete", "tarchy", "pozemkove_upravy", "les", "voda",
          "geologia", "upn", "sklon"]
DISCLAIMER = ("Informatívny súhrn z verejných a neoficiálnych zdrojov. Nejde o výpis z listu vlastníctva ani o "
              "stanovisko úradu; záväzné údaje dáva kataster, stavebný úrad a dotknuté orgány.")
PRINT_NOTE = "PDF: v prehliadači Ctrl+P → Uložiť ako PDF."
FOUND, NONE, UNKNOWN = "zistené", "bez záznamu", "nezistené"
OUTSIDE_NOTE = ("Hranica zastavaného územia v katastri je stav k 1. 1. 1990 (§ 29e ods. 2 zákona 220/2004 Z. z.); "
                "platnú hranicu pre stavbu určuje územný plán obce (§ 22 ods. 3 písm. a) zákona 200/2022 Z. z.).")
_HOST = re.compile(r"\(([a-z0-9-]+(?:\.[a-z0-9-]+)+)\)", re.IGNORECASE)
AREA_KIND = {"CHVÚ": "chránené vtáčie územie (Natura 2000)", "ÚEV": "územie európskeho významu (Natura 2000)",
             "VCHÚ": "veľkoplošné chránené územie (národný park, CHKO)", "MCHÚ": "maloplošné chránené územie"}


def _tool_error(e: Exception) -> str:
    text = str(e)
    try:
        body = json.loads(text[text.index("{"):])
        return (body.get("chyba") or {}).get("sprava") or text[:300]
    except (ValueError, AttributeError):
        return text[:300]


def _failed(e: Exception) -> KatasterError:
    """Error of the inner parcel lookup; the list of parcels that have the number must reach the user."""
    text = str(e)
    try:
        err = json.loads(text[text.index("{"):])["chyba"]
    except (ValueError, KeyError, TypeError):
        err = {}
    if err.get("typ") in ("ambiguous", "not_found"):
        return KatasterError(err["typ"], err["sprava"], coverage=err.get("coverage"), details=err.get("detail"))
    return KatasterError("not_found" if "not_found" in text else "unavailable", _tool_error(e))


def _item(tema: str, stav: str, text: str, zdroj: str) -> dict:
    return {"tema": tema, "stav": stav, "text": text, "zdroj": zdroj}


def reason(chyba: dict | None) -> str:
    """Short Slovak reason for a failed layer, from the error kind and the provider's host; the English message
    of the error stays in the item's `chyba` for the model."""
    if not chyba:
        return "Vrstva nebola dostupná."
    msg = chyba.get("sprava") or ""
    m = _HOST.search(msg)
    host = f" ({m.group(1)})" if m else ""
    kind = chyba.get("typ")
    if kind == "unavailable":
        if "request may be invalid" in msg:
            return f"Zdroj vrátil chybu{host}; príčina môže byť v dotaze alebo u poskytovateľa."
        if "internet connection" in msg:
            return f"Zdroj neodpovedal{host}; over pripojenie, inak je to pravdepodobne výpadok u poskytovateľa."
        return f"Zdroj neodpovedal{host}, pravdepodobne výpadok u poskytovateľa."
    return {
        "blocked": f"Zdroj dočasne obmedzil prístup{host}; skús neskôr.",
        "captcha_required": f"Zdroj vyžaduje overenie v prehliadači (CAPTCHA){host}.",
        "limit_reached": "Denný limit dotazov je vyčerpaný.",
        "parser_drift": f"Zdroj vrátil odpoveď v nečakanom tvare{host}; server treba upraviť.",
        "not_found": f"Zdroj pre parcelu nevrátil údaje{host}.",
        "invalid_input": "Dotaz na zdroj nebol platný.",
        "ambiguous": f"Odpoveď zdroja nie je jednoznačná{host}.",
    }.get(kind, f"Zdroj zlyhal{host}.")


def _failed_item(d: dict | None, tema: str, src: str) -> dict | None:
    """The 'nezistené' item of a layer that failed or is missing; None when the layer answered."""
    if d is not None and "chyba" not in d:
        return None
    err = (d or {}).get("chyba")
    item = _item(tema, UNKNOWN, reason(err), src)
    if err and err.get("sprava"):
        item["chyba"] = err["sprava"]  # the provider's message for the model (English)
    return item


def _part_c_text(data: dict, state: str) -> str:
    """Sentence about part C (encumbrances) of an imported LV, with its date; never the text of an entry."""
    preview = data.get("zdroj_typ") == "nahlad_lv"
    partial = (data.get("uplnost") or {}).get("rozsah") == "partial"
    kind = "Náhľad" if preview else "Čiastočný výpis" if partial else "Výpis"
    date = data["hlavicka"].get("Údaje platné k")
    doc = f"{kind} LV {data.get('lv')} k {date.split()[0] if date else 'neuvedenému dátumu'}"
    if state == "see cast_c":
        return f"{doc} má v časti C zápisy; môžu patriť aj iným parcelám alebo vlastníkom."
    if state == "none":
        if not preview:
            return f"{doc} uvádza „Bez tiarch.“"
        older = data.get("starsi_vypis") or {}
        if older.get("tarchy") != "none":
            return f"{doc} nemá v časti C zápis; výslovne „Bez tiarch.“ uvádza len výpis."
        date = older["udaje_platne_k"]
        return f"{doc} nemá v časti C zápis; výpis k {date.split()[0] if date else 'neuvedenému dátumu'} uvádzal „Bez tiarch.“"
    return f"{doc} stav tiarch neukázal (časť C chýba alebo je nejasná)."


def encumbrances(layer: dict | None, imports: list[tuple[dict, dict, float]] = (), lv_no: str | None = None) -> dict:
    """One item: the line drawn in the cadastral map and part C of the imported LVs with the parcel. Found when either
    shows an encumbrance. Without a drawn line the state stays what the map gives; only the text of an extract may
    say 'Bez tiarch.'. With lv_no (the LV the owners were read from) an import of another LV says nothing."""
    src = "katastrálna mapa (neoficiálny odhad)"
    docs = [(data, part_c_state(data)) for data, _row, _ts in imports if not lv_no or data.get("lv") == lv_no]
    failed = _failed_item(layer, "Ťarchy", src)
    drawn = not failed and bool(layer.get("zakreslena_tarcha"))
    if not docs:
        return failed or _item(
            "Ťarchy", FOUND if drawn else NONE,
            "V katastrálnej mape je zakreslená ťarcha cez parcelu; obsah je len na LV (časť C)." if drawn
            else "V katastrálnej mape nie je zakreslená ťarcha; nezakreslené ťarchy (napr. záložné právo) ukazuje len "
                 "LV, časť C.", src)
    # all of it short, so that the row stays on two lines and the report, when it can, on one A4 page
    in_map = (f"Mapa: {re.split('[,;(]', failed['text'])[0].rstrip('. ')}." if failed
              else "V mape je zakreslená ťarcha cez parcelu." if drawn
              else "V mape nie je zakreslená ťarcha.")
    listed = any(state == "see cast_c" for _, state in docs)
    return {**(failed or {}), **_item(
        "Ťarchy", FOUND if listed or drawn else UNKNOWN if failed else NONE,
        " ".join([*(_part_c_text(data, state) for data, state in docs), in_map]),
        ", ".join(f"LV {data.get('lv')}" for data, _ in docs) + "; kat. mapa (neoficiálny odhad)")}


def constraints(v: dict, imports: list[tuple[dict, dict, float]] = (), lv_no: str | None = None) -> list[dict]:
    """Findings per topic from the layer results; a failed layer is 'nezistené' with its reason. The imported LVs with
    the parcel only add to the encumbrances."""
    out: list[dict] = []

    def failed(name: str, tema: str, src: str) -> bool:
        item = _failed_item(v.get(name), tema, src)
        if item:
            out.append(item)
        return item is not None

    if not failed("ochrana", "Ochrana prírody", "ŠOP SR"):
        areas = v["ochrana"].get("chranene_uzemia") or []
        for a in areas:
            kind = str(a.get("typ") or "").split(" ")[0]
            out.append(_item("Ochrana prírody", FOUND, f"{kind} – {AREA_KIND.get(kind, a.get('typ'))}: "
                             f"{a.get('nazov')} ({a.get('kod')})", "ŠOP SR"))
        if not areas:
            out.append(_item("Ochrana prírody", NONE, "Parcela neleží v chránenom území ani v lokalite Natura 2000.", "ŠOP SR"))
        degrees = v["ochrana"].get("stupen_ochrany")
        if isinstance(degrees, list) and degrees:
            for d in degrees:
                out.append(_item("Stupeň ochrany", FOUND, f"{d.get('stupen')}. stupeň: {d.get('nazov')} ({d.get('kod')})",
                                 "ŠOP SR"))
        else:
            out.append(_item("Stupeň ochrany", NONE, "Územie so 2. až 5. stupňom ochrany nie je; platí 1. stupeň "
                             "(všeobecná ochrana).", "ŠOP SR"))
    src = "PÚ SR (Geocloud)"
    if not failed("pamiatky", "Pamiatkové územie", src):
        for a in v["pamiatky"]["uzemia"]:
            pct = round(a["podiel"] * 100) if a.get("podiel") is not None else None
            out.append(_item("Pamiatkové územie", FOUND, f"{a['druh']}: {a['nazov']}" + (
                "" if pct is None else f", {pct} % parcely" if pct else ", menej ako 1 % parcely"), src))
        if not v["pamiatky"]["uzemia"]:
            out.append(_item("Pamiatkové územie", NONE, "Rezervácie, zóny a UNESCO: k času dotazu sa prekrytie "
                             "nenašlo.", src))
    out.append(_item("Iná pamiatková ochrana", UNKNOWN, "Ochranné pásma, pamiatky a archeologické náleziská: over na "
                     "www.pamiatky.sk alebo na krajskom pamiatkovom úrade.", "PÚ SR"))
    if not failed("zaplavy", "Záplavy", "SVP (mapy povodňového ohrozenia)"):
        z = v["zaplavy"].get("zaplavove_uzemie") or []
        if z:
            out.append(_item("Záplavy", FOUND, "; ".join(json.dumps(x, ensure_ascii=False) for x in z),
                             "SVP (mapy povodňového ohrozenia)"))
        else:
            out.append(_item("Záplavy", NONE, "Mimo zmapovaného záplavového územia (mapy pokrývajú len úseky "
                             "s významným povodňovým rizikom; nezmapovaný úsek toku tiež vráti prázdno).", "SVP"))
    if not failed("siete", "Ochranné pásma vedení a ciest", "ZBGIS (ÚGKK)"):
        hits = [r for r in v["siete"].get("liniove_objekty") or [] if (r.get("ochranne_pasmo") or {}).get("zasahuje")]
        for r in hits:
            z = r["ochranne_pasmo"]
            out.append(_item("Ochranné pásmo", FOUND, f"{r.get('typ') or r.get('druh')}: pásmo {z.get('sirka_m')} m "
                             f"zasahuje {z.get('plocha_zasahu_m2')} m² ({z.get('predpis')})", "ZBGIS (ÚGKK)"))
        unknown = [r for r in v["siete"].get("liniove_objekty") or []
                   if "ochranne_pasmo" in r and (r["ochranne_pasmo"] or {}).get("zasahuje") is None]
        for r in unknown:
            out.append(_item("Ochranné pásmo", UNKNOWN, f"{r.get('typ') or r.get('druh')}: šírka pásma sa nedá určiť "
                             "(napätie alebo trieda neznáma).", "ZBGIS (ÚGKK)"))
        if not hits and not unknown:
            out.append(_item("Ochranné pásmo", NONE, "Ochranné pásmo vedenia ani cesty zo ZBGIS parcelu nezasahuje.",
                             "ZBGIS (ÚGKK)"))
        if v["siete"].get("uplne") is False:
            out.append(_item("Ochranné pásmo", UNKNOWN, "Zoznam objektov v okolí nie je úplný.", "ZBGIS (ÚGKK)"))
    out.append(encumbrances(v.get("tarchy"), imports, lv_no))
    if not failed("pozemkove_upravy", "Pozemkové úpravy", "MPRV SR"):
        pu = v["pozemkove_upravy"]
        out.append(_item("Pozemkové úpravy", FOUND if pu.get("prebiehaju") else NONE,
                         ("V katastrálnom území prebiehajú pozemkové úpravy: "
                          + "; ".join(p.get("nazov", "") for p in pu.get("projekty") or []))
                         if pu.get("prebiehaju") else "V katastrálnom území nie sú evidované prebiehajúce pozemkové úpravy.",
                         "MPRV SR (celé k.ú., nie hranica projektu)"))
    if not failed("les", "Les", "NLC"):
        out.append(_item("Les", FOUND if v["les"].get("lesny_pozemok") else NONE,
                         "Lesný pozemok (JPRL)." if v["les"].get("lesny_pozemok") else "Nie je v lesnom porastovom pláne.",
                         "NLC"))
    if not failed("bpej", "Chránená pôda", "VÚPOP"):
        prot = [b for b in v["bpej"] or [] if b.get("chranena_poda")]
        out.append(_item("Chránená pôda", FOUND if prot else NONE,
                         "Najkvalitnejšia pôda chránená podľa zákona 220/2004 (BPEJ " + ", ".join(b["bpej"] for b in prot) + ")."
                         if prot else "Žiadna BPEJ parcely nie je chránená pôda.", "VÚPOP"))
    if not failed("voda", "Voda", "VÚVH"):
        w = v["voda"]
        for c in w.get("chvo") or []:
            out.append(_item("Chránená vodohospodárska oblasť", FOUND, f"{c.get('nazov')}", "VÚVH (CC BY 4.0)"))
        if not w.get("chvo"):
            out.append(_item("Chránená vodohospodárska oblasť", NONE, "Mimo CHVO.", "VÚVH (CC BY 4.0)"))
        pho = w.get("ochranne_pasma_vodnych_zdrojov") or {}
        out.append(_item("Ochranné pásmo vodného zdroja", UNKNOWN, pho.get("dovod", "Údaje nie sú verejne prístupné."),
                         "VÚVH"))
    if not failed("geologia", "Geológia", "ŠGÚDŠ"):
        g = v["geologia"]
        for s in g.get("svahove_deformacie") or []:
            out.append(_item("Svahová deformácia", FOUND, f"{s.get('typ')}, {s.get('stupen_aktivity')}"
                             + (f", {round(s['podiel'] * 100)} % parcely" if s.get("podiel") is not None else ""), "© ŠGÚDŠ"))
        for d in g.get("loziska") or []:
            out.append(_item("Ložisko / dobývací priestor", FOUND,
                             f"{d.get('vrstva')}: {d.get('lozisko') or ''} {d.get('nerast') or ''}".strip(), "© ŠGÚDŠ"))
        for m in g.get("stare_banske_diela") or []:
            out.append(_item("Staré banské dielo", FOUND, f"{m.get('nazov')} ({m.get('typ')})", "© ŠGÚDŠ"))
        if not (g.get("svahove_deformacie") or g.get("loziska") or g.get("stare_banske_diela")):
            out.append(_item("Geológia", NONE, "Registre ŠGÚDŠ tu nemajú zosuv, ložisko ani staré banské dielo "
                             "(nie je to prieskum pozemku).", "© ŠGÚDŠ"))
        if g.get("radonove_riziko"):
            out.append(_item("Radónové riziko", FOUND, ", ".join(g["radonove_riziko"]), "© ŠGÚDŠ"))
    if not failed("upn", "Územný plán", "ÚÚPV, BSK, BBSK"):
        u = v["upn"]
        areas = u.get("funkcne_plochy") or []
        for a in areas[:6]:
            out.append(_item("Územný plán", FOUND, json.dumps({k: a[k] for k in a if k not in ("geometria",)},
                                                              ensure_ascii=False)[:300], "ÚÚPV / BSK / BBSK"))
        if not areas:
            docs = "; ".join(f"{d.get('nazov')}: {d.get('url')}" for d in u.get("upd") or [])
            out.append(_item("Územný plán", UNKNOWN, "Strojovo čitateľný územný plán pre parcelu nie je. "
                             f"Dokumenty ÚPD obce {u.get('obec') or ''} (počet {u.get('pocet_upd', 0)})"
                             + (f": {docs}" if docs else "."), "ÚÚPV"))
    egms = ((v.get("voda") or {}).get("egms") or {}).get("navod") or []
    out.append(_item("Pohyby terénu (InSAR)", UNKNOWN, "Server ich nesťahuje. " + (egms[0] if egms else
                     "Pozri EGMS Explorer, https://egms.land.copernicus.eu/."), "Copernicus EGMS"))
    return out


def facts(parcel: dict, v: dict, lv_row: dict | None, owners: dict | None) -> list[tuple[str, str]]:
    zu = v.get("zastavane_uzemie") or {}
    sk = v.get("sklon") or {}
    druh = (lv_row or {}).get("druh_pozemku") or (owners or {}).get("druh_pozemku")
    bpej = v.get("bpej") if isinstance(v.get("bpej"), list) else []
    rows = [
        ("Parcela", f"{parcel['register']} {parcel['cislo']}, k.ú. {parcel.get('ku_nazov')} ({parcel['ku_kod']})"),
        ("Výmera", f"{parcel.get('vymera_m2')} m² (INSPIRE WFS)"),
        ("Druh pozemku", druh or f"{UNKNOWN}: je na LV alebo v detaile parcely (importuj LV cez kataster_lv, "
                                 "alebo vyžiadaj vlastníkov)"),
        ("Umiestnenie", (f"{zu['nazov']}. {OUTSIDE_NOTE}" if zu.get("v_zastavanom_uzemi") is False
                         else zu["nazov"]) if zu.get("nazov") else UNKNOWN),
        ("BPEJ", ", ".join(f"{b['bpej']} (skupina {b.get('skupina_kvality')}, {round(b.get('podiel', 0) * 100)} %)"
                           for b in bpej) or UNKNOWN),
        ("Sklon", f"{sk['sklon_celkovy_pct']} % ({sk.get('smer_klesania', {}).get('smer', '')}), výšky "
                  f"{sk.get('vyska_min_m')}–{sk.get('vyska_max_m')} m" if "sklon_celkovy_pct" in sk else UNKNOWN),
    ]
    if lv_row and lv_row.get("lv"):
        rows.insert(2, ("LV", f"{lv_row['lv']} (z importu, údaje platné k {lv_row.get('platne_k')})"))
    if owners and owners.get("lv"):
        rows.insert(2, ("LV", str(owners["lv"])))
    return rows


def _imports_of(app, parcel: dict) -> list[tuple[dict, dict, float]]:
    """Imported LVs that list the parcel: (LV, its row of the parcel, time of the import).

    When more parcels have the number, the area must tell the row; an LV where it does not is left out."""
    out = []
    for doc, ts in osoba.imported(app):
        data = doc.get("lv") or {}
        if ku_code(data.get("hlavicka", {}).get("Katastrálne územie", "")) != parcel["ku_kod"]:
            continue
        rows = [r for r in data.get("cast_a") or []
                if (r.get("register"), r.get("cislo")) == (parcel["register"], parcel["cislo"])]
        if parcel.get("pocet_s_rovnakym_cislom"):
            rows = [r for r in rows if r.get("vymera_m2") == parcel["vymera_m2"]]
            rows = rows if len(rows) == 1 else []
        if rows:
            out.append((data, rows[0], ts))
    return out


def _seal_text(seal: dict, parcel: dict) -> str:
    """'V-1/2025 (celý LV)'; owners only by their order number, the report may be passed on."""
    about = seal["tyka_sa"]
    this = "parcela s týmto číslom, môže byť iná" if parcel.get("pocet_s_rovnakym_cislom") else "táto parcela"
    where = {"lv": "celý LV", "parcela": this, "vlastnik": f"vlastník č. {about.get('poradie')}"}.get(
        about["druh"], "miesto na LV neurčené")
    unit = about.get("jednotka") or {}
    return f"{seal['konanie']} ({where}{', jednotka č. ' + str(unit['cislo']) if unit.get('cislo') else ''})"


def _split_seals(read: list[dict], parcel: dict) -> tuple[str, int]:
    """(list of the seals that concern this parcel, its owners or the whole LV; how many are at other parcels)."""
    about = {"druh": "parcela", "register": parcel["register"], "cislo": parcel["cislo"]}
    mine = [s for s in read if s["tyka_sa"]["druh"] != "parcela" or s["tyka_sa"] == about]
    more = f" a ďalšie (počet: {len(mine) - 5})" if len(mine) > 5 else ""
    return "; ".join(_seal_text(s, parcel) for s in mine[:5]) + more, len(read) - len(mine)


def _older_seal_text(older: dict | None, parcel: dict) -> str:
    """Sentence about the seals of an extract older than the imported preview; never as the current state."""
    if not older or not has_seal(older):
        return ""
    return f" Starší výpis k {_day(older['udaje_platne_k'])} {_seals_said(older, parcel, 'mal', 'spomínal')}."


def _seals_said(note: dict, parcel: dict, has: str, mentions: str) -> str:
    """What a note about another extract (older or not stored) says of its seals; those of other parcels as a number."""
    mine, others = _split_seals(note["plomby"], parcel)
    where = ", ".join([*([mine] if mine else []), *([f"pri iných parcelách (počet: {others})"] if others else [])])
    said = [f"{has} plombu: {where}"] if where else []
    if note["neprecitane_riadky"]:
        said.append(f"{mentions} {'ju' if where else 'plombu'} v neprečítaných riadkoch (počet: {note['neprecitane_riadky']})")
    return " a ".join(said)


def _day(date: str | None) -> str:
    return date.split()[0] if date else "neuvedenému dátumu"


def _left_out_seal_text(lv: str, data: dict, parcel: dict) -> str:
    """The seals of partial extracts that were not stored; their data are newer than the stored ones, or as new."""
    date = data["hlavicka"].get("Údaje platné k")
    said = [f"{'Čiastočný' if _date_key(n['udaje_platne_k']) == _date_key(date) else 'Novší čiastočný'} výpis LV {lv} "
            f"k {_day(n['udaje_platne_k'])}, ktorý sa neuložil, {_seals_said(n, parcel, 'má', 'spomína')}."
            for n in data["neulozene_ciastocne_vypisy"]]
    return " ".join(said) + f" Uložené údaje celého LV sú k {_day(date)}, treba nový výpis."


def seals(parcel: dict, imports: list[tuple[dict, dict, float]], lv_no: str | None, detail: dict | None = None) -> list[dict]:
    """Seals (plomba) of the parcel's LV, only from an imported extract: an LV preview does not tell, its text only
    mentions the seals of an older extract. Where the page of a preview or the parcel detail (the owners) has the word,
    the item says so ("mentioned") and nothing says "nenájdená" beside it. With lv_no (the LV the owners were read from) an import of another LV says
    nothing. Not found has a state of its own, which names the extract and its date; `stav_kod` holds the same values as plomby_stav of an imported LV."""
    out: list[dict] = []

    def add(code: str, state: str, text: str, src: str, **extra) -> None:
        out.append({**_item("Plomba", state, text, src), "stav_kod": code, **extra})

    def unknown(why: str, lv: str | None) -> None:
        add("unknown", UNKNOWN, f"{why} Stiahni výpis (kataster_lv), importuj ho (kataster_lv_import) "
            "a zostav správu znova.", "výpis LV",
            navod=navod.seal(lv_url(parcel["ku_kod"], lv, "html", []) if lv else None))

    def mentioned(where: str, more: str, src: str, lv: str | None) -> None:
        add("mentioned", UNKNOWN, f"{where} spomína plombu, server ju nevyhodnotil. Pozri ju tam alebo importuj nový výpis LV."
            + more, src, navod=navod.seal(lv_url(parcel["ku_kod"], lv, "html", []) if lv else None))

    on_detail = (detail or {}).get("plomby_stav") == "mentioned"
    if on_detail:
        mentioned("Detail parcely na portáli", "", "ESKN, detail parcely", lv_no)
    for data, _row, ts in imports:
        lv = data.get("lv")
        if lv_no and lv != lv_no:
            continue
        late = data.get("neulozene_ciastocne_vypisy")
        if late:
            known = any(n["plomby"] for n in late)
            add("found" if known else "unread", FOUND if known else UNKNOWN, _left_out_seal_text(lv, data, parcel)
                + _older_seal_text(data.get("starsi_vypis"), parcel), f"čiastočný výpis LV {lv}, neuložený",
                navod=navod.seal(lv_url(parcel["ku_kod"], lv, "html", [])))
        if data.get("plomby") is None:
            older = _older_seal_text(data.get("starsi_vypis"), parcel)
            if data.get("plomby_stav") == "mentioned" and not late:
                mentioned(f"Importovaný náhľad LV {lv}", older, f"náhľad LV {lv}, import {ts_iso(ts)[:10]}", lv)
            elif not late and (older or not on_detail):
                unknown(f"LV {lv} je importovaný len ako náhľad, z neho sa plomba nečíta." + older, lv)
            continue
        date = data["hlavicka"].get("Údaje platné k")
        when, src = f"k dátumu {date}" if date else "k neuvedenému dátumu", f"výpis LV {lv}, import {ts_iso(ts)[:10]}"
        read = [s for s in data["plomby"] if s["stav"] == "read"]
        mine, others = _split_seals(read, parcel)
        if mine:
            add("found", FOUND, f"Na LV {lv} bola {when} vyznačená plomba (prebiehajúce katastrálne konanie): "
                + f"{mine}. Údaje na LV sa môžu zmeniť."
                + (f" Plomby pri iných parcelách LV: {others}." if others else ""), src)
        elif others:
            add("found", FOUND, f"Na LV {lv} boli {when} vyznačené plomby pri iných parcelách (počet: "
                f"{others}); pri tejto parcele sa vo výpise nenašla.", src)
        unread = len(data["plomby"]) - len(read)
        if unread:
            add("unread", UNKNOWN, f"Výpis LV {lv} {when} spomína plombu v riadkoch, ktoré sa neprečítali "
                f"(počet: {unread}). Pozri ich priamo vo výpise.", src)
        if not data["plomby"] and not late and not on_detail:
            day = f" k {date.split()[0]}" if date else ""
            add("not_found", f"vo výpise{day} nenájdená",
                f"V tomto výpise LV {lv} {when} sa plomba nenašla; nedokazuje to, že na LV nie je.", src)
    if not out:
        why = f"Výpis LV {lv_no} nie je importovaný" if lv_no else "Výpis LV s touto parcelou nie je importovaný"
        if parcel.get("pocet_s_rovnakym_cislom"):
            why += " alebo sa v ňom nedá odlíšiť od iných parciel s rovnakým číslom"
        unknown(f"{why}.", lv_no)
    return out


def markdown(title: str, rows, items, owners, sources, created: str) -> str:
    md = [f"# {title}", "", f"*{DISCLAIMER}*", "", "## Identifikácia", ""]
    md += [f"- **{k}:** {val}" for k, val in rows]
    md += ["", "## Zistené obmedzenia a informácie", "", "| Téma | Stav | Čo | Zdroj |", "|---|---|---|---|"]
    md += [f"| {i['tema']} | {i['stav']} | {i['text'].replace('|', '/')} | {i['zdroj']} |" for i in items]
    if owners is not None:
        md += ["", "## Vlastníci (osobné údaje)", ""]
        md += [f"- {o.get('meno')}, podiel {o.get('podiel')}" for o in owners.get("vlastnici") or []] or ["- nezistené"]
    md += ["", "## Zdroje", ""] + [f"- {s['id']}: {s['url']} ({s.get('cas')}{', cache' if s.get('z_cache') else ''})"
                                   + (f", {s['autor']}" if s.get("autor") else "") for s in sources]
    md += ["", f"Zostavené {created} nástrojom kataster-mcp. {DISCLAIMER}", ""]
    return "\n".join(md)


def _minute(cas: str | None) -> str | None:
    """'2026-12-27T09:40:12+01:00' -> '2026-12-27 09:40': a short footer helps the report to stay on one page."""
    return cas[:16].replace("T", " ") if cas else cas


def html(title: str, rows, items, owners, sources, created: str, png: bytes | None) -> str:
    def tr(cells, tag="td"):
        return "<tr>" + "".join(f"<{tag}>{escape(str(c))}</{tag}>" for c in cells) + "</tr>"

    img = (f'<img class="mapa" alt="mapa parcely" src="data:image/png;base64,{base64.b64encode(png).decode()}">'
           if png else f"<p class='nez'>Mapa: {UNKNOWN}.</p>")
    own = ""
    if owners is not None:
        own = ("<h2>Vlastníci (osobné údaje)</h2><ul>" + "".join(
            f"<li>{escape(str(o.get('meno')))}, podiel {escape(str(o.get('podiel')))}</li>"
            for o in owners.get("vlastnici") or []) + "</ul>")
    return f"""<!DOCTYPE html>
<html lang="sk"><head><meta charset="utf-8"><title>{escape(title)}</title>
<style>
@page {{ size: A4; margin: 10mm; }}
body {{ font-family: sans-serif; font-size: 8.5pt; line-height: 1.2; margin: 0; }}
h1 {{ font-size: 14pt; margin: 0 0 4px; }} h2 {{ font-size: 11pt; margin: 8px 0 3px; }}
.disc {{ font-style: italic; font-size: 8.5pt; }}
.top {{ display: flex; gap: 8px; align-items: flex-start; }} .top table {{ flex: 1; }}
.top td:first-child {{ width: 22mm; font-weight: bold; }}
.mapa {{ width: auto; height: auto; max-width: 70mm; max-height: 70mm; border: 1px solid #999; }}
.obm td:nth-child(1) {{ width: 30mm; }} .obm td:nth-child(2) {{ width: 20mm; }} .obm td:nth-child(4) {{ width: 28mm; }}
table {{ border-collapse: collapse; width: 100%; }} td, th {{ border: 1px solid #bbb; padding: 1.5px 4px; vertical-align: top; }}
th {{ background: #eee; text-align: left; }} .nez {{ color: #a00; }}
footer {{ font-size: 7.5pt; color: #444; margin-top: 6px; }}
/* one page is the aim; a longer report breaks between rows and repeats the head of the table */
tr, li, footer {{ break-inside: avoid; }} thead {{ display: table-header-group; break-inside: avoid; }} h2 {{ break-after: avoid; }}
</style></head><body>
<h1>{escape(title)}</h1><p class="disc">{escape(DISCLAIMER)}</p>
<div class="top"><table>{''.join(tr(r) for r in rows)}</table>{img}</div>
<h2>Zistené obmedzenia a informácie</h2>
<table class="obm"><thead>{tr(("Téma", "Stav", "Čo", "Zdroj"), "th")}</thead><tbody>{''.join(tr((i['tema'], i['stav'], i['text'], i['zdroj'])) for i in items)}</tbody></table>
{own}
<footer><b>Zdroje:</b> {escape('; '.join(f"{s['id']} ({_minute(s.get('cas'))})" + (f", {s['autor']}" if s.get('autor') else '') for s in sources))}<br>
Zostavené {escape(created)} nástrojom kataster-mcp. {escape(PRINT_NOTE)}</footer>
</body></html>
"""


def register(mcp, app) -> None:

    async def call(env: Envelope, name: str, args: dict) -> dict:
        res = await mcp.call_tool(name, args)
        out = res.structured_content or json.loads(res.content[0].text)
        for s in out.get("zdroje") or []:
            env.source(s["id"], s["url"], oficialny=s["oficialny"], z_cache=s["z_cache"], cas=s.get("cas"),
                       autor=s.get("autor"))
        for w in out.get("varovania") or []:
            env.warn(w)
        return out["data"]

    @mcp.tool()
    async def kataster_sprava(
        ku: Annotated[str, Field(description="Cadastral unit (k.ú.): name or 6-digit code.")],
        cislo: Annotated[str, Field(description="Parcel number, e.g. '503', 'E 503'.")],
        register: Annotated[Literal["auto", "C", "E"], Field(description="Register C or E.")] = "auto",
        format: Annotated[Literal["html", "markdown"], Field(description="html: to print, usually one A4 page; markdown: text.")] = "html",
        vlastnici: Annotated[bool, Field(description="Include owners: one ESKN detail request, counts towards the "
                                                     "daily cap; the file then goes to the data directory, owner-only.")] = False,
        out_dir: Annotated[str | None, Field(description="Directory for the report without owners; default <data dir>/spravy.")] = None,
        lat: Annotated[float | None, Field(description="Only when more parcels have the number: latitude WGS84 of a point inside the one meant (kataster_parcela lists them).")] = None,
        lon: Annotated[float | None, Field(description="Longitude WGS84, together with lat.")] = None,
    ) -> dict:
        """Short parcel report, usually one A4 page: identification, area, land type, map, BPEJ, slope, and a list of findings
        (nature protection, monument areas, floods, line-object protection zones, encumbrances, land
        consolidation, forest, protected soil, water areas, geology, land-use plan), each with its source;
        a missing or failed source is listed as 'nezistené' with the reason. No verdict whether one can build.
        'Plomba' (a pending land registry proceeding) comes only from an LV extract imported with kataster_lv_import;
        without one, or with a preview only, it is 'nezistené' and the item carries `navod`: walk the user through it.
        A seal of an older extract that the preview replaced is only mentioned in the text, with the date of that extract.
        A seal of a partial extract that was not stored, with data not older than the stored ones, is an item of its own:
        repeat its date.
        stav_kod "mentioned": the page of the preview or of the parcel detail has the word, the server did not evaluate it.
        Its state 'vo výpise k <date> nenájdená' (stav_kod not_found) speaks only of that extract: never report the LV
        as free of seals.
        'Ťarchy' (encumbrances) joins the line drawn in the cadastral map with part C of an LV imported with
        kataster_lv_import (its date is in the text, the entries are not: read them in the LV). 'bez záznamu' means free
        of encumbrances only when the text quotes „Bez tiarch.“ from an extract, and only as of its date.

        Uses the server's own queries (cached, same pace and limits): about 20-25 requests without cache.
        Not an LV extract nor an authority's statement. Owners only with vlastnici=true.
        """
        env = Envelope()
        try:
            asked = {"ku": ku, "cislo": cislo, "register": register}
            parcel = await call(env, "kataster_parcela", asked if lat is None and lon is None else {**asked, "lat": lat, "lon": lon})
            ref = {"ku": parcel["ku_kod"], "cislo": f"{parcel['register']} {parcel['cislo']}"}
            if parcel.get("pocet_s_rovnakym_cislom"):
                ref |= parcel["referencny_bod"]
            layers = (await call(env, "kataster_vrstvy", {**ref, "register": parcel["register"], "vrstvy": LAYERS}))["vrstvy"]
            png = None
            tmp = app.data_dir / "spravy" / "_mapa"
            try:
                m = await call(env, "kataster_mapa", {"parcely": [{**ref, "register": parcel["register"]}],
                                                      "format": ["png"], "out_dir": str(tmp)})
                path = Path(m["subory"]["png"])
                png = path.read_bytes()
                path.unlink(missing_ok=True)
            except Exception as e:  # noqa: BLE001 - a missing map must not stop the report
                env.warn(f"Map not drawn: {_tool_error(e)}")
            owners = None
            if vlastnici:
                try:
                    owners = await call(env, "kataster_vlastnici", {**ref, "register": parcel["register"]})
                except Exception as e:  # noqa: BLE001 - the report states owners were not found
                    owners = {"vlastnici": [], "chyba": _tool_error(e)}
                    env.warn(f"Owners not found: {owners['chyba']}")
            imports = _imports_of(app, parcel)
            for _data, _row, ts in imports:
                env.source(IMPORT, "local cache (kataster_lv_import)", oficialny=False, z_cache=True, cas=ts_iso(ts))
            lv_row = {"lv": imports[0][0].get("lv"), "druh_pozemku": imports[0][1].get("druh_pozemku"),
                      "platne_k": imports[0][0]["hlavicka"].get("Údaje platné k")} if imports else None
            lv_no = (owners or {}).get("lv")
            items = [*seals(parcel, imports, lv_no, owners), *constraints(layers, imports, lv_no)]
            rows = facts(parcel, layers, lv_row, owners)
            created = ts_iso(time.time())
            title = f"Parcela {parcel['register']} {parcel['cislo']}, k.ú. {parcel.get('ku_nazov')}"
            text = (html(title, rows, items, owners, env.zdroje, created, png) if format == "html"
                    else markdown(title, rows, items, owners, env.zdroje, created))
            if vlastnici:
                directory = app.data_dir / "spravy"
                if out_dir:
                    env.warn("A report with owners is always saved in the data directory; out_dir was ignored.")
            else:
                directory = Path(out_dir).expanduser() if out_dir else app.data_dir / "spravy"
            directory.mkdir(parents=True, exist_ok=True)
            name = (f"sprava_{parcel['ku_kod']}_{parcel['register']}{parcel['cislo'].replace('/', '-')}_"
                    f"{time.strftime('%Y%m%d-%H%M%S')}{'_osobne-udaje' if vlastnici else ''}"
                    f".{'html' if format == 'html' else 'md'}")
            path = directory / name
            if vlastnici:  # owner-only from the first byte, not chmod after a write under the umask
                fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | O_BINARY, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                    f.write(text)
                restrict(path, 0o600)  # O_CREAT mode is ignored when the file already existed
            else:
                path.write_text(text, encoding="utf-8")
                restrict(path, 0o644)
            out = {"subor": str(path), "zistene_obmedzenia": items,
                   "nezistene": [i["tema"] for i in items if i["stav"] == UNKNOWN]}
            if format == "markdown":
                out["text"] = text
            return env.ok(out)
        except KatasterError as e:
            raise env.fail(e) from e
        except Exception as e:  # a failed inner tool (parcel not found) carries its own message
            raise env.fail(_failed(e)) from e
