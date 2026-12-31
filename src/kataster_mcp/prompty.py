"""MCP prompts: ready-made procedures built from the server's tools. Text in Slovak, for the user's client.

A prompt only describes steps; every query still goes through the tools and their limits. Owners are looked up
only where the prompt is about owners and the user asked for them.
"""

NO_VERDICT = ("Nedávaj verdikt typu „dá sa stavať“ ani semafor: vymenuj zistené obmedzenia, pri každom zdroj a čas, "
              "a pri zdroji, ktorý chýba alebo neodpovedal, napíš výslovne „nezistené“ a prečo.")
NOT_OFFICIAL = "Pripomeň, že údaje sú informatívne: nejde o výpis z LV ani o stanovisko úradu."


def check_parcel(ku: str, parcela: str) -> str:
    return "\n".join([
        f"Preveríme pozemok {parcela} v katastrálnom území {ku}, napríklad pred kúpou.",
        f"1. kataster_parcela (ku={ku!r}, cislo={parcela!r}): výmera, druh pozemku, register. Ak je číslo v C aj E, "
        "spýtaj sa ma, ktorý register myslím. Ak má číslo viac parciel, ukáž mi ich výmery a body, spýtaj sa, ktorú myslím, a "
        "k číslu všade pridaj lat a lon jej bodu.",
        "2. kataster_vrstvy pre tú istú parcelu: bpej, zaplavy, ochrana, pamiatky, siete (ochranné pásma a susedia "
        "„cesta“), upn, zastavane_uzemie, tarchy, pozemkove_upravy, les.",
        "3. kataster_mapa s touto parcelou a podkladom orto, aby som videl polohu.",
        "4. Ťarchy (vecné bremená, záložné práva) ukazuje len výpis z LV: ponúkni kataster_lv a jeho navod.",
        "Vlastníkov nezisťuj, kým o nich výslovne nepožiadam (dotaz sa ráta do denného limitu).",
        NO_VERDICT,
        NOT_OFFICIAL,
    ])


def owners_of_parcel(ku: str, parcela: str) -> str:
    return "\n".join([
        f"Chcem vedieť vlastníkov parcely {parcela} v katastrálnom území {ku}.",
        f"1. kataster_vlastnici (ku={ku!r}, cislo={parcela!r}). Dotaz sa ráta do denného limitu; ak ho server "
        "odmietne (limit, CAPTCHA), prejdi so mnou krok po kroku jeho navod. Ak má číslo viac parciel, ukáž mi ich výmery a "
        "body, spýtaj sa, ktorú myslím, a zopakuj ho s lat a lon jej bodu.",
        "2. Uveď vlastníkov s podielmi a číslo LV, so zdrojom a časom.",
        "Mená nikam neukladaj ani neposielaj ďalej.",
        NOT_OFFICIAL,
    ])


def person_overview(ku: str, priezvisko: str, meno: str) -> str:
    return "\n".join([
        f"Chcem prehľad nehnuteľností osoby {meno} {priezvisko} v katastrálnom území {ku}.",
        "Server podľa osoby sám nehľadá: vyhľadanie urobím ja na portáli ESKN.",
        f"1. kataster_osoba_navod (ku={ku!r}, priezvisko={priezvisko!r}, meno={meno!r}) a preveď ma ním po jednom "
        "kroku. CAPTCHA kliknem sám.",
        "2. Keď uložím náhľady LV, kataster_lv_import s cestou k priečinku.",
        "3. kataster_osoba_prehlad: parcely, podiely, výmery po LV.",
        NOT_OFFICIAL,
    ])


def lv_changes(ku: str, lv: str) -> str:
    return "\n".join([
        f"Chcem vedieť, čo sa zmenilo na LV {lv} v katastrálnom území {ku}.",
        f"1. kataster_lv (ku={ku!r}, lv={lv!r}) a preveď ma navodom: výpis si stiahnem a uložím sám.",
        "2. kataster_lv_import s uloženým súborom. Ak už bol rovnaký LV importovaný, výsledok má `zmeny` "
        "(vlastníci, podiely, parcely, stavby, ťarchy, plomby); vysvetli mi ich. Keď je v ňom `plomby_neporovnane` "
        "alebo `tarchy_neporovnane`, povedz, že plomby alebo ťarchy sa porovnať nedali. Pri `ciastocne_porovnanie` "
        "povedz, ktorý výpis je čiastočný; čo je v `mimo_porovnania`, nezaniklo ani nepribudlo, len sa neporovnalo. "
        "Ak sa v ňom píše, že sa zmenili parcely s rovnakým číslom, povedz to a dodaj, že sa nedá určiť, ktorej sa zmena "
        "týka. "
        "Keď je `bez_zmien` null, nehovor „bez zmien“. Plomba, ktorá v novšom výpise už nie je, neznamená, že "
        "konanie skončilo zápisom.",
        "3. Ak chcem upozornenia aj v budúcnosti, ukáž mi `sledovanie_zmien` (oficiálna služba ÚGKK). Server sám "
        "portál opakovane nekontroluje.",
        NOT_OFFICIAL,
    ])


def register(mcp, app) -> None:
    mcp.prompt(name="preverenie_pozemku", title="Preverenie pozemku (napr. pred kúpou)",
               description="Parcel check from public layers, with sources and 'nezistené'; no owners, no verdict.")(
        check_parcel)
    mcp.prompt(name="vlastnici_parcely", title="Vlastníci parcely",
               description="Owners of one given parcel; counts towards the daily owner-lookup limit.")(owners_of_parcel)
    mcp.prompt(name="nehnutelnosti_osoby", title="Nehnuteľnosti osoby",
               description="Guided official ESKN search by person, import of saved LV previews and an overview.")(
        person_overview)
    mcp.prompt(name="zmeny_na_lv", title="Zmeny na liste vlastníctva",
               description="Import a new LV extract, compare it with the previous import, guide to the official "
                           "change-tracking service.")(lv_changes)
