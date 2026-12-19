"""kataster_sprava: one-page parcel report (HTML for A4 print, or Markdown) from queries the server already makes.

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

from . import osoba
from .lv import ku_code
from .cache import O_BINARY, restrict, ts_iso
from .envelope import Envelope, KatasterError

LAYERS = ["zastavane_uzemie", "bpej", "zaplavy", "ochrana", "siete", "tarchy", "pozemkove_upravy", "les", "voda",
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


def constraints(v: dict) -> list[dict]:
    """Findings per topic from the layer results; a failed layer is 'nezistené' with its reason."""
    out: list[dict] = []

    def failed(name: str, tema: str, src: str) -> bool:
        d = v.get(name)
        if d is None or "chyba" in d:
            err = (d or {}).get("chyba")
            item = _item(tema, UNKNOWN, reason(err), src)
            if err and err.get("sprava"):
                item["chyba"] = err["sprava"]  # the provider's message for the model (English)
            out.append(item)
            return True
        return False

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
    if not failed("tarchy", "Ťarchy", "katastrálna mapa (neoficiálny odhad)"):
        drawn = v["tarchy"].get("zakreslena_tarcha")
        out.append(_item("Ťarchy", FOUND if drawn else NONE,
                         "V katastrálnej mape je zakreslená ťarcha cez parcelu; obsah je len na LV (časť C)." if drawn
                         else "V katastrálnej mape nie je zakreslená ťarcha; nezakreslené ťarchy (napr. záložné "
                              "právo) ukazuje len LV, časť C.", "katastrálna mapa (neoficiálny odhad)"))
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


def _lv_from_imports(app, parcel: dict) -> dict | None:
    for doc, _ts in osoba.imported(app):
        data = doc.get("lv") or {}
        if ku_code(data.get("hlavicka", {}).get("Katastrálne územie", "")) != parcel["ku_kod"]:
            continue
        for r in data.get("cast_a") or []:
            if (r.get("register"), r.get("cislo")) == (parcel["register"], parcel["cislo"]):
                return {"lv": data.get("lv"), "druh_pozemku": r.get("druh_pozemku"),
                        "platne_k": data["hlavicka"].get("Údaje platné k")}
    return None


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
@page {{ size: A4; margin: 12mm; }}
body {{ font-family: sans-serif; font-size: 8.5pt; line-height: 1.2; margin: 0; }}
h1 {{ font-size: 14pt; margin: 0 0 4px; }} h2 {{ font-size: 11pt; margin: 8px 0 3px; }}
.disc {{ font-style: italic; font-size: 8.5pt; }}
.top {{ display: flex; gap: 8px; align-items: flex-start; }} .top table {{ flex: 1; }}
.top td:first-child {{ width: 22mm; font-weight: bold; }}
.mapa {{ width: auto; height: auto; max-width: 70mm; max-height: 70mm; border: 1px solid #999; }}
.obm td:nth-child(1) {{ width: 30mm; }} .obm td:nth-child(2) {{ width: 15mm; }} .obm td:nth-child(4) {{ width: 28mm; }}
table {{ border-collapse: collapse; width: 100%; }} td, th {{ border: 1px solid #bbb; padding: 2px 4px; vertical-align: top; }}
th {{ background: #eee; text-align: left; }} .nez {{ color: #a00; }}
footer {{ font-size: 7.5pt; color: #444; margin-top: 6px; }}
</style></head><body>
<h1>{escape(title)}</h1><p class="disc">{escape(DISCLAIMER)}</p>
<div class="top"><table>{''.join(tr(r) for r in rows)}</table>{img}</div>
<h2>Zistené obmedzenia a informácie</h2>
<table class="obm">{tr(("Téma", "Stav", "Čo", "Zdroj"), "th")}{''.join(tr((i['tema'], i['stav'], i['text'], i['zdroj'])) for i in items)}</table>
{own}
<footer><b>Zdroje:</b> {escape('; '.join(f"{s['id']} ({s.get('cas')})" + (f", {s['autor']}" if s.get('autor') else '') for s in sources))}<br>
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
        format: Annotated[Literal["html", "markdown"], Field(description="html: one A4 page to print; markdown: text.")] = "html",
        vlastnici: Annotated[bool, Field(description="Include owners: one ESKN detail request, counts towards the "
                                                     "daily cap; the file then goes to the data directory, owner-only.")] = False,
        out_dir: Annotated[str | None, Field(description="Directory for the report without owners; default <data dir>/spravy.")] = None,
    ) -> dict:
        """One-page parcel report: identification, area, land type, map, BPEJ, slope, and a list of findings
        (nature protection, floods, line-object protection zones, encumbrance drawn in the cadastral map, land
        consolidation, forest, protected soil, water areas, geology, land-use plan), each with its source;
        a missing or failed source is listed as 'nezistené' with the reason. No verdict whether one can build.

        Uses the server's own queries (cached, same pace and limits): about 15-20 requests without cache.
        Not an LV extract nor an authority's statement. Owners only with vlastnici=true.
        """
        env = Envelope()
        try:
            parcel = await call(env, "kataster_parcela", {"ku": ku, "cislo": cislo, "register": register})
            ref = {"ku": parcel["ku_kod"], "cislo": f"{parcel['register']} {parcel['cislo']}"}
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
            lv_row = _lv_from_imports(app, parcel)
            items = constraints(layers)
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
            raise env.fail(KatasterError("not_found" if "not_found" in str(e) else "unavailable", _tool_error(e))) from e
