"""Parser of the LV extract (výpis z listu vlastníctva) saved as HTML from GeneratePrfPublic.

The page is a sequence of tables. We linearise it into rows of cells (a <p> outside a table
is a one-cell row) and walk them with a small state machine keyed on the section headings.
Column meaning in part A comes from the table header, codes from the legend.
"""

import html as htmllib
import re
from html.parser import HTMLParser

_DATE = re.compile(r"\b\d{1,2}\.\d{1,2}\.\d{4}\b")


class _Rows(HTMLParser):
    """keep_seals: text outside cells and paragraphs is dropped, unless it mentions a seal: then it is a row."""

    def __init__(self, keep_seals: bool = False):
        super().__init__(convert_charrefs=True)
        self._keep_seals = keep_seals
        self._outside: list[str] = []
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._p: list[str] | None = None
        self._skip = 0

    def end_outside(self, tag: str = "div") -> None:
        """A block tag (or the end of the page) closes the text collected outside cells and paragraphs."""
        if tag in ("table", "tr", "td", "p", "div", "br"):
            t = _clean("".join(self._outside))
            if self._keep_seals and mentions_seal(t):
                self.rows.append([t])
            self._outside = []

    def handle_starttag(self, tag, attrs):
        self.end_outside(tag)
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "tr":
            self._row = []
        elif tag == "td" and self._row is not None:
            self._cell = []
        elif tag in ("div", "br") and self._cell is not None:
            self._cell.append("\n")
        elif tag == "p" and self._cell is None:
            self._p = []

    def handle_endtag(self, tag):
        self.end_outside(tag)
        if tag in ("script", "style"):
            self._skip -= 1
        elif tag == "td" and self._cell is not None and self._row is not None:
            self._row.append(_clean("".join(self._cell)))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if any(self._row):
                self.rows.append(self._row)
            self._row = None
        elif tag == "p" and self._p is not None:
            t = _clean("".join(self._p))
            if t:
                self.rows.append([t])
            self._p = None

    def handle_data(self, data):
        if self._skip:
            return
        if self._cell is not None:
            self._cell.append(data)
        elif self._p is not None:
            self._p.append(data)
        else:
            self._outside.append(data)


def _clean(text: str) -> str:
    lines = [re.sub(r"[ \t\r\f\v\xa0]+", " ", ln).strip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def rows_of(page: str, keep_seals: bool = False) -> list[list[str]]:
    p = _Rows(keep_seals)
    p.feed(page)
    p.close()
    p.end_outside()
    return p.rows


# Seal (plomba): the land registry marks it on the LV while a proceeding is pending. The extract writes it on a line of
# its own: under a parcel, under an owner, or above part A for the whole LV ("Plomba na list vlastníctva ...").

def mentions_seal(text: str) -> bool:
    return re.search(r"\bplomb", text, re.I) is not None


def starts_seal(text: str) -> bool:
    return re.match(r"\s*plomb", text, re.I) is not None


def shown_text(page: str) -> str:
    """Text of a saved web page as one line, with the tips of its icons (title, alt); without scripts and styles."""
    page = re.sub(r"(?is)<(script|style)\b.*?</\1\s*>|<!--.*?-->", " ", page)
    tips = [a or b for a, b in re.findall(r"""(?is)\b(?:title|alt|aria-label)\s*=\s*(?:"([^"]*)"|'([^']*)')""", page)]
    return " ".join(htmllib.unescape(" ".join([re.sub(r"<[^>]+>", " ", page), *tips])).split())


def page_mentions_seal(page: str, persons: list[dict]) -> bool:
    """The page has the word for a seal anywhere, also outside the tables that are read. The names of the persons read from
    it do not count, unless such a "name" may itself be a seal (one word, a number, "plomba na ..."): then rather a false
    alarm than silence."""
    text = shown_text(page)
    for name in {" ".join((p.get("meno") or "").split()) for p in persons}:
        if " " in name and mentions_seal(name) and not re.search(r"\d|\bplomb\w*\s+(?:na\b|vyznač)", name, re.I):
            text = text.replace(name, " ")
    return mentions_seal(text)


def split_seals(rows: list[list[str]]) -> list[list[str]]:
    """A seal on a line of its own inside a cell (also several of them) becomes a row after the row it was in, so it
    never ends up in the text of an owner."""
    out: list[list[str]] = []
    for cells in rows:
        parts = [re.split(r"(?:^|\n)\s*(?=plomba\s+(?:na\s+list|vyznačen))", c, flags=re.I) for c in cells]
        if any(first.strip() for first, *_ in parts):
            out.append([first.strip() if seals else first for first, *seals in parts])
        out += [[s.strip()] for _, *seals in parts for s in seals]
    return out


def read_seal(text: str) -> dict:
    """'Plomba vyznačená na základe V-1/2025 (Kúpna zmluva)' -> proceeding, its register and the kind of document.
    Any other wording is kept as it is and marked unread."""
    flat = " ".join(text.split())
    m = re.fullmatch(r"Plomba (na list vlastníctva )?vyznačená na základe ([A-Z]{1,2}) ?[-–] ?(\d+) ?/ ?(\d{4})"
                     r"(?: ?\((.+)\))?", flat, re.I)
    if m is None or open_brackets(m.group(5) or ""):
        return {"stav": "unread", "text": flat}
    register = m.group(2).upper()
    return {"stav": "read", "konanie": f"{register}-{m.group(3)}/{m.group(4)}", "register": register,
            "druh_listiny": m.group(5), **({"tyka_sa": {"druh": "lv"}} if m.group(1) else {})}


def open_brackets(text: str) -> bool:
    """Round brackets that do not pair up."""
    depth = 0
    for c in text:
        depth += (c == "(") - (c == ")")
        if depth < 0:
            return True
    return depth > 0


def seal_subject(section: str | None, parcel: dict | None, owner: dict | None) -> dict:
    """What a seal row belongs to by its place: the parcel or the owner above it, the whole LV above part A.
    Anywhere else (e.g. under a building or a unit) no layout has been verified: unknown, with the part."""
    if section is None:
        return {"druh": "lv"}
    if section == "A" and parcel is not None:
        return {"druh": "parcela", "register": parcel["register"], "cislo": parcel["cislo"]}
    if section == "B" and owner is not None:
        return {"druh": "vlastnik", "poradie": owner["poradie"],
                **({"jednotka": owner["jednotka"]} if "jednotka" in owner else {})}
    return {"druh": "unknown", "cast": section[0]}


def seal_result(seals: list[dict], date: str | None) -> dict:
    """Seals of an extract. None found is a statement about this document and its date, never about the LV."""
    unread = sum(s["stav"] == "unread" for s in seals)
    out = {"plomby": seals, "plomby_stav": "not_found" if not seals else "unread" if unread == len(seals) else "found"}
    if not seals:
        out["plomby_poznamka"] = (f"No seal (plomba) was found in this extract, data valid as of {date or 'an unknown date'}; "
                                  "it does not prove that the LV has none.")
    elif unread:
        out["plomby_poznamka"] = f"{unread} row(s) mention a seal (plomba) but were not read; their text is kept as it is."
    return out


def split_person(text: str) -> dict:
    """'NAME First, street, town, PSČ 000 00, SR, Dátum narodenia: dd.mm.yyyy' or '..., IČO: n'."""
    parts = [s.strip() for s in text.replace("\n", ", ").split(",") if s.strip()]
    out = {"text": text.replace("\n", ", "), "meno": parts[0] if parts else None,
           "datum_narodenia": None, "ico": None, "adresa": None}
    rest = []
    for s in parts[1:]:
        if s.lower().startswith("dátum narodenia"):
            m = _DATE.search(s)
            out["datum_narodenia"] = m.group(0) if m else s.split(":", 1)[-1].strip()
        elif s.upper().startswith("IČO"):
            out["ico"] = s.split(":", 1)[-1].strip()
        elif out["datum_narodenia"] is None and not rest and _DATE.fullmatch(s):
            out["datum_narodenia"] = s  # LV preview: bare date right after the name
        else:
            rest.append(s)
    out["adresa"] = ", ".join(rest) or None
    return out


def split_spouses(text: str) -> list[dict] | None:
    """Joint property of spouses in the extract: 'NAME1 a NAME2, address, Dátum narodenia: d1, Dátum narodenia: d2'
    (one row, one share). Returns both persons, or None when the row is not such a pair."""
    flat = text.replace("\n", ", ")
    dates = re.findall(r"Dátum narodenia:\s*([\d.]+)", flat)
    if len(dates) != 2:
        return None
    parts = [p.strip() for p in flat.split(",") if p.strip()]
    i = next((k for k, p in enumerate(parts) if " a " in p), None)
    if i is None:
        return None
    left, right = parts[i].split(" a ", 1)
    first = ", ".join([*parts[:i], left])
    rest = [p for p in parts[i + 1:] if not p.lower().startswith("dátum narodenia")]
    return [split_person(", ".join([name, *rest, f"Dátum narodenia: {d}"])) for name, d in ((first, dates[0]),
                                                                                                (right, dates[1]))]


def _kv(cells: list[str]) -> dict:
    """['Okres', ':', '503', 'Dolný Kubín', 'Dátum vyhotovenia', ':', '07.10.2026'] -> pairs."""
    out = {}
    i = 0
    while i < len(cells):
        if i + 1 < len(cells) and cells[i + 1] == ":":
            label = cells[i]
            vals = []
            j = i + 2
            while j < len(cells) and not (j + 1 < len(cells) and cells[j + 1] == ":"):
                vals.append(cells[j])
                j += 1
            out[label] = vals
            i = j
        else:
            i += 1
    return out


_HEADER_KEYS = {
    "Parcelné číslo": "cislo",
    "Výmera v m²": "vymera_m2",
    "Výmera v m2": "vymera_m2",
    "Druh pozemku": "druh_pozemku",
    "Spôsob využívania pozemku": "sposob_vyuzivania",
    "Pôvodné katastrálne územie": "povodne_ku",
    "Spoločná nehnuteľnosť": "spolocna_nehnutelnost",
    "Umiestnenie pozemku": "umiestnenie",
    "Druh chránenej nehnuteľnosti": "chranena_nehnutelnost",
    "Druh právneho vzťahu": "pravny_vztah",
}
_LEGEND_KEYS = {"Umiestnenie pozemku": "umiestnenie", "Spoločná nehnuteľnosť": "spolocna_nehnutelnost",
                "Spoločná nehnutelnosť": "spolocna_nehnutelnost", "Spôsob využívania pozemku": "sposob_vyuzivania",
                "Druh chránenej nehnuteľnosti": "chranena_nehnutelnost", "Druh právneho vzťahu": "pravny_vztah",
                "Pôvodné katastrálne územie": "povodne_ku"}
_PARCEL_NO = re.compile(r"^\d+(/\d+)?$")
_BUILDING_KEYS = {"Súpisné číslo": "supisne_cislo", "Druh stavby": "druh_stavby", "Popis stavby": "popis_stavby",
                  "Druh chránenej nehnuteľnosti": "chranena_nehnutelnost", "Umiestnenie stavby": "umiestnenie_stavby"}
_BUILDING_LEGEND = {"Druh stavby": "druh_stavby", "Umiestnenie stavby": "umiestnenie_stavby"}
_LAND_LV = re.compile(r"vlastníctva\s*č\.\s*(\d[\d ]*\d|\d)")


def _coded_cell(value: str) -> str:
    """A code cell of the buildings table may carry the portal's tooltip ("9", "Druh stavby", "9 Bytový dom"):
    keep the description from the tooltip, else the bare code (translated later through the legend)."""
    lines = [line.strip() for line in value.split("\n") if line.strip()]
    if len(lines) < 2:
        return value
    code, last = lines[0], lines[-1]
    return last[len(code):].strip() if last.startswith(code + " ") else code


# Units of a building divided into flats (block of flats): a header per unit (label + newline + value cells),
# then its owners. The preview has one header row; the extract splits it in two rows (house number apart).
_UNIT_KINDS = {"Číslo bytu": "byt", "Číslo nebytového priestoru": "nebytovy_priestor"}
_UNIT_KEYS = {"Vchod (číslo)": "vchod", "Poschodie": "poschodie", "Súpisné číslo": "supisne_cislo",
              "Druh nebytového priestoru": "druh_nebytoveho_priestoru"}
_UNIT_COUNT = re.compile(r"Počet bytov:\s*(\d+)")
_PREMISES_COUNT = re.compile(r"Počet nebytových priestorov:\s*(\d+)")
_SHARE = re.compile(r"\d+\s*/\s*\d+")


def unit_fields(cells: list[str]) -> dict:
    """Known unit labels of one row -> fields (kind and number, entrance, floor, house number, kind of premises,
    share of the common parts)."""
    unit: dict = {}
    for cell in cells:
        label, _, value = cell.partition("\n")
        label, lines = label.strip(), [ln.strip() for ln in value.splitlines() if ln.strip()]
        if label in _UNIT_KINDS:
            unit["druh"], unit["cislo"] = _UNIT_KINDS[label], lines[0] if lines else None
        elif label == "Druh nebytového priestoru":
            unit["druh_nebytoveho_priestoru"] = _coded_cell("\n".join(lines)) if lines else None
        elif label in _UNIT_KEYS:
            unit[_UNIT_KEYS[label]] = lines[-1] if lines else None
        elif label.startswith("Podiel priestoru na spoločných častiach"):
            m = _SHARE.search(" ".join(lines))
            unit["podiel_spolocne"] = m.group(0).replace(" ", "") if m else None
    return unit


def unit_header(cells: list[str]) -> dict | None:
    """A row that starts a unit ('Číslo bytu' / 'Číslo nebytového priestoru') -> its fields, else None."""
    unit = unit_fields(cells)
    return unit if "druh" in unit else None


def units_summary(result: dict, units: list[dict], text: str, paged: bool = False) -> bool:
    """Put the units and their counts into result; True when the document shows fewer units than it states."""
    flats = sum(u["druh"] == "byt" for u in units)
    stated = _UNIT_COUNT.search(text)
    stated_p = _PREMISES_COUNT.search(text)
    partial = paged or (stated is not None and int(stated.group(1)) != flats) or (
        stated_p is not None and int(stated_p.group(1)) != len(units) - flats)
    result["jednotky"] = units
    result["jednotky_pocet"] = {"byty": flats, "nebytove_priestory": len(units) - flats,
                                "byty_podla_hlavicky": int(stated.group(1)) if stated else None}
    if partial:
        result["jednotky_poznamka"] = ("The document does not show all units (paging, or fewer units than its header "
                                       "states); owners of the missing units are not in this result.")
    return partial


def buildings(rows: list[list[str]], notes: bool = True) -> tuple[list[dict], int, int]:
    """Buildings table of part A (header 'Súpisné číslo', 'Na pozemku parcelné číslo', ...) -> (rows, how many were
    not read because the parcel is not in the form 123 or 123/4, how many 'Iné údaje' rows have no building above); the
    rows 'Právny vzťah k pozemku ...' (it names the LV of the land) and 'Iné údaje' are attached to the building above
    them, never past a building that was not read. notes: read 'Iné údaje' (no preview with such a row was seen)."""
    out: list[dict] = []
    above: dict | None = None  # the building the next labelled row belongs to
    skipped = unplaced = 0
    columns: list[str] = []
    for cells in rows:
        text = " ".join(c for c in cells if c)
        if cells and cells[0].startswith("Súpisné"):
            columns = ["parcela" if c.lower().startswith(("na pozemku", "na parcele")) else
                       _BUILDING_KEYS.get(" ".join(c.split()), c) for c in cells]
            continue
        if columns and len(cells) == len(columns):
            row = dict(zip(columns, cells))
            for key in _BUILDING_LEGEND.values():
                if row.get(key):
                    row[key] = _coded_cell(row[key])
            if _PARCEL_NO.match(row.get("parcela", "")):
                out.append(row)
                above = row
                continue
            if not text.startswith(("Právny vzťah", "Iné údaje")):  # in a narrow table a note may be as wide
                skipped += 1
                above = None
                continue
        if text.startswith("Právny vzťah") and above is not None:
            add_line([above], "pravny_vztah_k_pozemku", text.replace("\n", " "))
            m = _LAND_LV.search(text)
            if m:
                numbers = above["lv_pozemku"].split(", ") if above.get("lv_pozemku") else []
                above["lv_pozemku"] = ", ".join(dict.fromkeys([*numbers, m.group(1).replace(" ", "")]))
        if notes and text.startswith("Iné údaje:"):
            add_line([above] if above is not None else [], "ine_udaje", text.split(":", 1)[1].strip())
            unplaced += above is None
    return out, skipped, unplaced


def translate(rows: list[dict], legend: dict) -> None:
    for row in rows:
        for key, mapping in legend.items():
            if row.get(key) in mapping:
                row[key] = mapping[row[key]]


def parse_lv(page: str) -> dict:
    """LV extract saved as HTML."""
    return {**parse_rows(rows_of(page, keep_seals=True)), "zdroj_typ": "vypis_lv_html"}


def unread_parcel(cells: list[str], columns: list[str]) -> bool:
    """A full-width row of the parcel table left over after the header and the readable parcels: its parcel number
    is not in the form 123 or 123/4. Such rows are only counted, their text is not kept."""
    return len(columns) > 1 and len(cells) == len(columns)


def stated_count(heading: str, what: str = "parciel") -> int | None:
    """N of 'Počet parciel: N' (or 'Počet stavieb: N') that closes a heading of part A; None when it is missing or
    unreadable."""
    m = re.search(rf"Počet {what}\s*:\s*(\d{{1,3}}(?:\s\d{{3}})+|\d+)\s*$", heading)
    return int(re.sub(r"\s", "", m.group(1))) if m else None


def against_heading(values: set[int | None], read: int) -> dict:
    """The number stated by a heading against the rows read: match / mismatch / unknown (no readable number, or several
    different ones)."""
    told = next(iter(values)) if len(values) == 1 else None
    return {"uvedene": told, "precitane": read,
            "stav": "unknown" if told is None else "match" if told == read else "mismatch"}


def parcel_counts(rows: list[dict], stated: dict[str, set[int | None]]) -> dict:
    """Parcels stated by the heading of each register against the rows read. A match proves nothing: what the number
    means in a partial extract and in a long preview is not verified."""
    return {reg: against_heading(values, sum(r.get("register") == reg for r in rows))
            for reg, values in sorted(stated.items())}


def coverage(data: dict, present: set[str], *, skipped: int, skipped_buildings: int,
             stated: dict[str, set[int | None]], stated_buildings: set[int | None], partial: bool = False) -> dict:
    """Reading evidence per part (missing / unread / read), never a claim that every page was supplied.
    skipped: rows of part A that look like parcels but were not read (unread_parcel); skipped_buildings: the same for
    the buildings table (buildings); stated: parcel_counts; stated_buildings: the same number for buildings, empty when
    the document does not give it (whether it counts buildings or rows is not verified)."""
    read = {
        "A": bool(data.get("cast_a") or data.get("stavby")),
        "B": bool(data["cast_b"]["vlastnici"] or data["cast_b"]["ine_opravnene_osoby"]),
        "C": bool(data["cast_c"]),
    }
    return {
        **{f"cast_{s.lower()}": "missing" if s not in present else "read" if read[s] else "unread"
           for s in ("A", "B", "C")},
        "cast_a_neprecitane_riadky": skipped,
        "stavby_neprecitane_riadky": skipped_buildings,
        "parcely_podla_hlavicky": parcel_counts(data.get("cast_a") or [], stated),
        "stavby_podla_hlavicky": against_heading(stated_buildings, len(data.get("stavby") or [])) if stated_buildings
        else None,
        "rozsah": "partial" if partial else "unverified",
    }


def encumbrances(lines: list[str]) -> str:
    """Extract: 'none' only for the explicit 'Bez tiarch.'; a missing or empty part C is unknown."""
    if not lines:
        return "unknown"
    return "none" if lines == ["Bez tiarch."] else "see cast_c"


def partial_heading(flat: list[str]) -> bool:
    """Partial extract (čiastočný výpis) by its heading only: the word anywhere else (e.g. in part C) does not count."""
    for t in flat:
        if t.startswith("ČASŤ"):
            return False
        if "čiastočný výpis" in t.casefold():
            return True
    return False


def _owner_row(cells: list[str]) -> bool:
    return len(cells) == 3 and cells[0].isdigit() and "/" in cells[2]


def add_line(rows: list[dict], field: str, text: str) -> None:
    """Text of a labelled row below a parcel, a building, a unit or an entry of owners (both spouses of a joint one). The
    label may repeat: every row is kept, in the order of the document, one below the other."""
    for row in rows:
        row[field] = f"{row[field]}\n{text}" if row.get(field) else text


def parse_rows(rows: list[list[str]]) -> dict:
    """State machine over rows of cells; shared by the HTML and the PDF extract."""
    rows = split_seals(rows)
    flat = [" ".join(r) for r in rows]
    if not any("LISTU VLASTNÍCTVA" in t for t in flat):
        raise ValueError("not an LV extract (no 'VÝPIS Z LISTU VLASTNÍCTVA')")
    head: dict = {}
    result: dict = {"hlavicka": head, "cast_a": [], "cast_b": {"vlastnici": [], "ine_opravnene_osoby": []},
                    "cast_c": [], "legenda": {}}
    section = None
    present: set[str] = set()
    register = None
    columns: list[str] = []
    legend_key = None
    owner = None
    entry: list[dict] = []  # what a labelled row of part B belongs to: the unit, or the persons of one entry (spouses)
    units: list[dict] = []
    building_rows: list[list[str]] | None = None  # part A buildings table (not verified on a real extract)
    skipped = unplaced = 0
    stated: dict[str, set[int | None]] = {}
    stated_buildings: set[int | None] = set()
    seals: list[dict] = []
    parcel: dict | None = None  # the parcel a seal row below it belongs to
    for cells in rows:
        text = " ".join(cells)
        if mentions_seal(text) and not (section == "B" and _owner_row(cells)):  # an owner may be called Plomba
            seals.append({"tyka_sa": seal_subject(section, parcel, owner), **read_seal(text)})
            if starts_seal(text) and section != "C":
                continue  # else the word is inside another row, which is read as usual
        m = re.search(r"LISTU VLASTNÍCTVA č\.\s*(\d+)", text)
        if m:
            result["lv"] = m.group(1)
            continue
        if any(c == ":" for c in cells):
            for label, vals in _kv(cells).items():
                head[label] = " ".join(vals)
            continue
        if text.startswith("ČASŤ A"):
            present.add("A")
            section = "A"
            continue
        if text.startswith("ČASŤ B"):
            present.add("B")
            section, owner, entry = "B", None, []
            continue
        if text.startswith("ČASŤ C"):
            present.add("C")
            section = "C"
            continue
        if text.startswith("Iné údaje:") and section != "C" and not (section == "A" and building_rows is not None):
            below = [parcel] if section == "A" and parcel is not None else entry if section == "B" else []
            add_line(below, "ine_udaje", text.split(":", 1)[1].strip())
            unplaced += not below  # e.g. under a parcel that was not read: counted, never given to the one above it
            continue
        if section == "A":
            if "Počet stavieb" in text:
                stated_buildings.add(stated_count(text, "stavieb"))
            mreg = re.search(r"Parcely registra\s*[„\"“]?([CE])", text)
            if mreg:
                register, building_rows, parcel = mreg.group(1), None, None
                stated.setdefault(register, set()).add(stated_count(text))
                continue
            if re.match(r"\s*Stavby\b", text) or cells[0].startswith("Súpisné"):  # the HTML heading has an empty first cell
                building_rows, parcel = [] if building_rows is None else building_rows, None
                if cells[0].startswith("Súpisné"):
                    building_rows.append(cells)
                continue
            if building_rows is not None and text != "Legenda":
                building_rows.append(cells)
                continue
            if cells[0] in _HEADER_KEYS or cells[0] == "Parcelné číslo":
                columns = [_HEADER_KEYS.get(c, c) for c in cells]
                continue
            if text == "Legenda":
                section = "A-legend"
                continue
            if _PARCEL_NO.match(cells[0]) and columns:
                row = {"register": register}
                for k, v in zip(columns, cells):
                    row[k] = v
                if "vymera_m2" in row and row["vymera_m2"].isdigit():
                    row["vymera_m2"] = int(row["vymera_m2"])
                result["cast_a"].append(row)
                parcel = row
                continue
            if unread_parcel(cells, columns):
                skipped, parcel = skipped + 1, None
        if section == "A-legend":
            if len(cells) == 1 and (cells[0] in _LEGEND_KEYS or cells[0] in _BUILDING_LEGEND):
                legend_key = _LEGEND_KEYS.get(cells[0]) or _BUILDING_LEGEND[cells[0]]
                result["legenda"].setdefault(legend_key, {})
                continue
            if len(cells) == 2 and legend_key:
                result["legenda"][legend_key][cells[0]] = cells[1]
                continue
        if section == "B-legend":  # legend of the units (kind of non-residential premises) closes part B
            if len(cells) == 1 and cells[0] == "Druh nebytového priestoru":
                legend_key = "druh_nebytoveho_priestoru"
                result["legenda"].setdefault(legend_key, {})
                continue
            if len(cells) == 2 and legend_key == "druh_nebytoveho_priestoru":
                result["legenda"][legend_key][cells[0]] = cells[1]
                continue
        if section == "B":
            unit = unit_fields(cells)
            if "druh" in unit:
                units.append({**unit, "vlastnici_pocet": 0})
                owner, entry = None, [units[-1]]
                continue
            if unit and units and owner is None:  # second header row of the unit in the extract: house number etc.
                units[-1].update(unit)
                continue
            if text == "Legenda":
                section = "B-legend"
                continue
            if _owner_row(cells):
                share = cells[2].replace(" ", "")
                pair = split_spouses(cells[1])
                persons = ([{"poradie": int(cells[0]), **p, "podiel": share, "bsm": True} for p in pair] if pair
                           else [{"poradie": int(cells[0]), **split_person(cells[1]), "podiel": share}])
                if units:
                    for person in persons:
                        person["jednotka"] = {k: units[-1].get(k) for k in ("druh", "vchod", "cislo")}
                    units[-1]["vlastnici_pocet"] += len(persons)
                result["cast_b"]["vlastnici"].extend(persons)
                entry, owner = persons, persons[-1]
                continue
            if owner is None and text.startswith(("Titul nadobudnutia", "Poznámk")):
                unplaced += 1  # under a unit, an administrator or a tenant: such a row was not seen, so it is only counted
                continue
            if text.startswith("Titul nadobudnutia"):
                add_line(entry, "titul_nadobudnutia", text.split(":", 1)[1].strip().replace("\n", " "))
                continue
            if text.startswith("Poznámk"):
                add_line(entry, "poznamka", text.split(":", 1)[-1].strip() if ":" in text else text)
                continue
            mo = re.match(r"^(Správca|Nájomca|Iná oprávnená osoba)\s*-\s*(.*)$", text, re.S)
            if mo:
                other = {"typ": mo.group(1), "text": mo.group(2).strip()}
                if units:
                    other["jednotka"] = {k: units[-1].get(k) for k in ("druh", "vchod", "cislo")}
                result["cast_b"]["ine_opravnene_osoby"].append(other)
                owner, entry = None, []
                continue
        if section == "C":
            if text.startswith("Výpis je nepoužiteľný"):
                continue
            result["cast_c"].append(text.replace("\n", " "))
    result["stavby"], skipped_buildings, no_building = buildings(building_rows or [])
    if not result["stavby"] and any("Súpisné" in t for t in flat):
        result["stavby_neprecitane"] = True
    # translate coded columns by the legend
    translate(result["cast_a"], {k: v for k, v in result["legenda"].items() if k not in _BUILDING_LEGEND.values()})
    translate(result["stavby"], {k: v for k, v in result["legenda"].items() if k != "umiestnenie"})
    if "lv" not in result:
        raise ValueError("LV number not found")
    partial = partial_heading(flat)
    heads = sum(t.count("Vchod (číslo)") for t in flat)  # every unit header has an entrance cell
    if heads != len(units):  # also a layout (e.g. the PDF) whose unit headers this parser does not read
        raise ValueError(f"LV extract: {heads} unit headers but {len(units)} units parsed")
    if units:
        translate(units, {"druh_nebytoveho_priestoru": result["legenda"].get("druh_nebytoveho_priestoru", {})})
        partial = units_summary(result, units, " ".join(flat)) or partial
    result["tarchy"] = encumbrances(result["cast_c"])
    result.update(seal_result(seals, head.get("Údaje platné k")))
    result["uplnost"] = coverage(result, present, skipped=skipped, skipped_buildings=skipped_buildings, stated=stated,
                                 stated_buildings=stated_buildings, partial=partial)
    result["uplnost"]["nezaradene_riadky"] = unplaced + no_building
    return result


PARSERS = (parse_lv, parse_rows, rows_of, split_person, split_spouses, buildings, _coded_cell, translate, _kv, _clean, _Rows,
           unread_parcel, stated_count, against_heading, parcel_counts, coverage, encumbrances, partial_heading, add_line, unit_fields, unit_header, units_summary,
           mentions_seal, starts_seal, shown_text, page_mentions_seal, split_seals, read_seal, open_brackets, seal_subject, seal_result, _owner_row)
