"""Step-by-step guides for what the server cannot do itself (CAPTCHA, the official search by person, eID).

The user is sent to the browser only where the server cannot go. A guide is a list of steps in Slovak for
the user, with links only to pages that have a fixed address (result pages carry session tokens).
"""

SEARCH_URL = "https://kataster.skgeodesy.sk/eskn-portal/vyhladavanie"
SLOVENSKO_SK = "https://www.slovensko.sk"

SAVE_PREVIEW = ("Ulož stránku Náhľadu LV: Ctrl+S → typ „Webová stránka, kompletná“ (nie „iba HTML“; adresa v prehliadači "
                "ostáva na predchádzajúcej stránke, uložil by sa nesprávny obsah). Všetky súbory ukladaj do jedného priečinka.")
SAVE_EXTRACT = "Ulož stránku: HTML výpis cez Ctrl+S → „Webová stránka, iba HTML“, PDF výpis ako súbor PDF."
CAPTCHA = ("Ak portál zobrazí „Nie som robot“ (reCAPTCHA), klikni ho sám; server CAPTCHA nikdy nerieši ani neobchádza.")


def _ku_text(unit: dict | None) -> str:
    return f"{unit['nazov']} ({unit['kod']})" if unit else "katastrálne územie"


def parcel(unit: dict | None, register: str | None, cislo: str | None, area_m2: int | None = None) -> list[str]:
    """Owners of one parcel by hand: parcel search -> detail -> LV preview -> import. With the area the user is told to check
    it: more parcels can have the number."""
    check = f" Skontroluj, že výmera je {area_m2} m²; to isté číslo môže mať viac parciel." if area_m2 is not None else ""
    button = (f"„Parcely registra {register}“" if register in ("C", "E")
              else "„Parcely registra C“ alebo „Parcely registra E“ (podľa registra parcely)")
    return [
        f"Otvor {SEARCH_URL} (Vyhľadávanie na portáli ESKN, bez prihlásenia).",
        f"Klikni {button}.",
        f"Do poľa „Obec alebo katastrálne územie“ zadaj {_ku_text(unit)} (alebo ho vyber cez Kraj → Okres → Obec → "
        f"K.ú.), do poľa „Číslo parcely registra {register or 'C/E'}“ číslo {cislo or 'parcely'} a vyhľadaj.",
        f"Otvor detail parcely: sú tam vlastníci, podiely a číslo listu vlastníctva (LV).{check}",
        "Klikni na číslo LV: otvorí sa „Náhľad listu vlastníctva“ (všetky parcely a vlastníci LV).",
        CAPTCHA,
        SAVE_PREVIEW,
        "Zavolaj kataster_lv_import s cestou k uloženému súboru alebo k priečinku.",
    ]


def building_lv(unit: dict | None, register: str, cislo: str, house: str | None, lv_no: str | None) -> list[str]:
    """Owners of the flats of a block of flats: the user opens the building's LV preview and imports it."""
    return [
        *parcel(unit, register, cislo)[:4],
        f"V sekcii „Stavby“ klikni na stavbu (súpisné číslo {house or '?'}): otvorí sa detail stavby.",
        f"Klikni na číslo LV stavby ({lv_no or '?'}): otvorí sa „Náhľad listu vlastníctva“ bytového domu so všetkými "
        "bytmi, nebytovými priestormi, ich vlastníkmi a podielmi.",
        CAPTCHA,
        SAVE_PREVIEW,
        "Zavolaj kataster_lv_import s cestou k uloženému súboru: byty vráti v `jednotky`, vlastníkov s `jednotka`.",
    ]


def lv(url: str) -> list[str]:
    """LV extract: preview vs. PDF extract vs. official extract."""
    return [
        "Vyber si, čo potrebuješ: (1) Náhľad LV na portáli ESKN: zadarmo, informatívny, bez častí so správcami "
        "a nájomcami. (2) Výpis LV (HTML alebo PDF) z tohto odkazu: zadarmo, informatívny („nepoužiteľný na právne "
        "úkony“), ako jediný verejný zdroj obsahuje ťarchy (časť C). (3) Úradný výpis LV na právne úkony: spoplatnený, "
        f"cez {SLOVENSKO_SK} s eID alebo na okresnom úrade, katastrálnom odbore; ten server nesprostredkúva.",
        f"Pre (2) otvor odkaz v prehliadači: {url}",
        CAPTCHA,
        SAVE_EXTRACT,
        "Zavolaj kataster_lv_import s cestou k súboru (alebo k priečinku, ak ich máš viac).",
    ]


def seal(url: str | None) -> list[str]:
    """Seals (plomba) for the parcel report: only the extract is read for them. url: of the extract, if the LV is known."""
    find = [f"Otvor výpis LV v prehliadači: {url}"] if url else [
        "Zisti číslo LV parcely: vráti ho kataster_vlastnici (ráta sa do denného limitu) alebo ho nájdeš v detaile "
        "parcely na portáli ESKN.",
        "Zavolaj kataster_lv s katastrálnym územím a číslom LV a otvor v prehliadači odkaz na výpis, ktorý vráti.",
    ]
    return [
        *find,
        CAPTCHA,
        SAVE_EXTRACT,
        "Zavolaj kataster_lv_import s cestou k uloženému súboru (náhľad LV nestačí, server z neho plombu nečíta).",
        "Zostav správu znova cez kataster_sprava.",
    ]


WATCH_URL = "https://kataster.skgeodesy.sk/eskn-portal/"
WATCH_TERMS = ("https://www.skgeodesy.sk/files/sk/novinky/oznamy/"
               "13-12-2018_podmienky-prevadzkovania-sluzby-sledovanie-zmien_eid.pdf")


def watch() -> list[str]:
    """The official ÚGKK change-tracking service; the server never re-checks the portal by itself."""
    return [
        "Zmeny na LV server sám opakovane nekontroluje. Oficiálne upozornenia dáva služba ÚGKK „Sledovanie zmien "
        "v katastri nehnuteľností“: pošle e-mail pri plombe, vklade, zázname alebo poznámke na sledovanej nehnuteľnosti.",
        f"Otvor {WATCH_URL} a klikni „Sledovanie zmien na LV“.",
        "Prihlás sa: buď eID (občiansky preukaz s čipom; sleduješ nehnuteľnosti, ktoré vlastníš, podľa rodného čísla "
        "v katastri), alebo si založ účet (overený e-mail a mobil; sleduješ aj iné nehnuteľnosti).",
        "Vyber nehnuteľnosti a obdobie a odošli objednávku. Služba je spoplatnená podľa cenníka VÚGK, objednávka je "
        "po odoslaní záväzná a upozornenia chodia až po zaplatení.",
        f"Podmienky prevádzkovania: {WATCH_TERMS}",
        "Keď príde upozornenie, ulož nový Náhľad alebo výpis LV a zavolaj kataster_lv_import: porovná ho s predchádzajúcim "
        "importom a vráti zmeny v `zmeny`.",
    ]


def other_units(unit: dict | None) -> list[dict]:
    """Other k.ú. of the same municipality (a town can have several)."""
    if not unit or not unit.get("obec_kod"):
        return []
    from .ku import table

    return [{"kod": r["kod"], "nazov": r["nazov"]} for r in table()["_rows"]
            if r["obec_kod"] == unit["obec_kod"] and r["kod"] != unit["kod"]]


def municipality_vs_unit(unit: dict | None) -> str:
    """Obec is not k.ú.: the search runs per k.ú., so repeat it for every k.ú. where the person may own something."""
    others = other_units(unit)
    town = (f" Obec {unit['obec']} má okrem zadaného ešte tieto k.ú.: "
            + ", ".join(f"{o['nazov']} ({o['kod']})" for o in others) + ": hľadaj v každom." if others else "")
    return ("Obec nie je to isté ako katastrálne územie (k.ú.): vyhľadávanie platí len pre zadané k.ú. Mesto môže mať "
            "viac k.ú. a nehnuteľnosť „v obci X“ môže ležať v k.ú. susednej obce." + town
            + " Hľadanie zopakuj pre každé k.ú., kde osoba môže niečo mať (k.ú. nájde kataster_ku).")


def person(unit: dict | None, typ: str, priezvisko: str | None, meno: str | None,
           nazov: str | None, ico: str | None) -> list[str]:
    """The official ESKN search by owner, done by the user; then import of the saved LV previews."""
    if typ == "pravnicka":
        who = " a ".join(x for x in (f"názov {nazov}" if nazov else "", f"IČO {ico}" if ico else "") if x)
        find = [
            "V bloku „Vlastníci a iné oprávnené osoby“ klikni „Právnické osoby“.",
            f"Do poľa „Obec alebo katastrálne územie“ zadaj {_ku_text(unit)}, potom vyplň jedno z polí „Názov“ alebo "
            f"„IČO“{f' ({who})' if who else ''} a vyhľadaj.",
            "Výsledok je zoznam zápisov osoba × list vlastníctva: jedna firma môže mať viac riadkov (jeden na každý LV). "
            "Pri rovnakých názvoch rozhoduje IČO a sídlo.",
        ]
    else:
        who = " ".join(x for x in (priezvisko, meno) if x)
        find = [
            "V bloku „Vlastníci a iné oprávnené osoby“ klikni „Fyzické osoby“.",
            f"Do poľa „Obec alebo katastrálne územie“ zadaj {_ku_text(unit)} (alebo ho vyber cez Kraj → Okres → Obec → "
            f"K.ú.), vyplň priezvisko a meno{f' ({who})' if who else ''} a vyhľadaj.",
            "Výsledok je zoznam zápisov osoba × list vlastníctva (10 na stranu, listuj ďalej). Môžu tam byť menovci: "
            "svoje riadky spoznáš podľa dátumu narodenia a trvalého pobytu.",
        ]
    return [
        f"Otvor {SEARCH_URL} (Vyhľadávanie na portáli ESKN, bez prihlásenia).",
        *find,
        CAPTCHA,
        "Pri každom svojom riadku klikni „Zobraziť“: zobrazí sa číslo LV a poradové číslo osoby na LV.",
        "Klikni na číslo LV: otvorí sa „Náhľad listu vlastníctva“.",
        SAVE_PREVIEW,
        "Vráť sa na zoznam a zopakuj to pre ďalšie riadky (každý LV stačí uložiť raz).",
        municipality_vs_unit(unit),
        "Zavolaj kataster_lv_import s cestou k priečinku a potom kataster_osoba_prehlad.",
    ]
