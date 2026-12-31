"""Parser of the ESKN portal page 'Náhľad listu vlastníctva' (LV preview, no CAPTCHA),
saved by the user as 'Web page, complete' (the URL stays on the parcel detail, so
'HTML only' re-downloads the detail instead).

Output has the same shape as parsers.lv.parse_lv so kataster_lv_import treats both alike.
"""

import html as htmllib
import re

from .lv import (
    _BUILDING_LEGEND,
    _HEADER_KEYS,
    _coded_cell,
    add_line,
    against_heading,
    buildings,
    coverage,
    page_mentions_seal,
    parcel_counts,
    rows_of,
    shown_text,
    split_person,
    stated_count,
    translate,
    unit_fields,
    unit_header,
    units_summary,
    unread_parcel,
)

_TOOLTIP = re.compile(
    r'<div class="m-bottom-xs">\s*([^<]+?)\s*</div>\s*<div class="display-table">\s*'
    r'<span[^>]*>\s*([^<]*?)\s*</span>\s*<span[^>]*>\s*([^<]*?)\s*</span>', re.S)
_LEGEND_KEYS = {"Umiestnenie pozemku": "umiestnenie", "Spoločná nehnuteľnosť": "spolocna_nehnutelnost",
                "Pôvodné katastrálne územie": "povodne_ku", "Spôsob využívania pozemku": "sposob_vyuzivania",
                "Druh chránenej nehnuteľnosti": "chranena_nehnutelnost"}
_PARCEL_NO = re.compile(r"^\d+(/\d+)?$")


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def _section(page: str, start: str, end: str | None) -> str:
    i = page.find(f'class="{start}"')
    if i < 0:
        return ""
    j = page.find(f'class="{end}"', i) if end else -1
    return page[i: j if j > 0 else None]


def parse_nahlad(page: str) -> dict:
    m = re.search(r"Náhľad listu vlastníctva\s*(?:č\.)?\s*(\d+)", _text(page))
    if not m:
        raise ValueError("not an LV preview (no 'Náhľad listu vlastníctva')")
    head_text = _text(page[: page.find('class="cast-a"')] if 'class="cast-a"' in page else page)
    head = {}
    hm = re.search(r"Katastrálne územie\s+(.+?)\s+Údaje platné k\s+([\d.]+(?: [\d:]+)?)", head_text)
    if hm:
        head["Katastrálne územie"] = hm.group(1)
        head["Údaje platné k"] = hm.group(2)

    legend: dict = {}
    for label, code, text in _TOOLTIP.findall(page):
        key = _LEGEND_KEYS.get(_text(label)) or _BUILDING_LEGEND.get(_text(label))
        if key and code:
            legend.setdefault(key, {})[code] = _text(text)

    cast_a = []
    skipped = 0
    stated: dict[str, set[int | None]] = {}
    # part A is a list of accordions: parcels of register C, of register E, buildings (class i_stavba)
    whole_a = _section(page, "cast-a", "cast-b")
    stated_buildings = {stated_count(_text(t), "stavieb") for t in re.findall(r"Počet stavieb[^<]*", whole_a)}
    pieces = re.split(r'(?=<div[^>]*pf-accordion-header-h3)', whole_a)
    is_building = ["i_stavba" in piece.split(">", 1)[0] for piece in pieces]
    part_a = "".join(piece for piece, b in zip(pieces, is_building) if not b)
    part_buildings = "".join(piece for piece, b in zip(pieces, is_building) if b)
    stavby, skipped_buildings, _ = buildings(rows_of(part_buildings), notes=False)
    # rows below the column headings; a note ("Právny vzťah ...") fills one cell, a building more
    listed = any(sum(map(bool, cells)) > 1 for cells in rows_of(re.sub(r"(?s)<thead\b.*?</thead>", "", part_buildings)))
    translate(stavby, {k: v for k, v in legend.items() if k in _BUILDING_LEGEND.values()})
    chunks = re.split(r"Parcely registra\s*[„\"“]?([CE])", part_a)
    for reg, chunk in zip(chunks[1::2], chunks[2::2]):
        columns = []
        count = re.search(r"Počet parciel\s*:[^<]*", chunk)
        stated.setdefault(reg, set()).add(stated_count(_text(count.group(0))) if count else None)
        for cells in rows_of(chunk):
            if cells and cells[0] == "Parcelné číslo":
                columns = [_HEADER_KEYS.get(c.replace("m2", "m²"), _HEADER_KEYS.get(c, c)) for c in cells]
                continue
            if cells and _PARCEL_NO.match(cells[0]) and columns:
                row = {"register": reg}
                for k, v in zip(columns, cells):
                    row[k] = v
                vm = re.match(r"^(\d+)", str(row.get("vymera_m2", "")))
                if vm:
                    row["vymera_m2"] = int(vm.group(1))
                translate([row], {k: v for k, v in legend.items() if k not in _BUILDING_LEGEND.values()})
                cast_a.append(row)
            else:
                skipped += unread_parcel(cells, columns)

    owners = []
    before = 0  # where the last entry of owners starts; spouses in joint ownership are two persons
    units: list[dict] = []
    part_b = _section(page, "cast-b", "cast-c")
    for cells in rows_of(part_b):
        nonempty = [c for c in cells if c]
        unit = unit_header(cells)
        if unit is not None:
            units.append({**unit, "vlastnici_pocet": 0})
            continue
        if len(nonempty) >= 3 and re.search(r"(?m)^\d+\.$", nonempty[0]):
            before = len(owners)
            order = int(nonempty[0].splitlines()[-1].rstrip("."))
            lines = nonempty[1].splitlines()[1:] or [nonempty[1]]
            share = nonempty[2].splitlines()[-1].replace(" ", "")
            if lines[0] == "BSM":  # joint property of spouses: one line per spouse, the share belongs to both
                owners += [{"poradie": order, **split_person(ln), "podiel": share, "bsm": True} for ln in lines[1:]]
            else:
                owners.append({"poradie": order, **split_person(", ".join(lines)), "podiel": share})
            if units:  # owners of the last unit header (a share of the unit, not of the building)
                ref = {k: units[-1].get(k) for k in ("druh", "vchod", "cislo")}
                for owner in owners[before:]:
                    owner["jednotka"] = ref
                units[-1]["vlastnici_pocet"] += len(owners) - before
        elif nonempty and nonempty[0].startswith("Titul nadobudnutia") and owners:
            add_line(owners[before:], "titul_nadobudnutia", " ".join(nonempty[0].splitlines()[1:]))
    cast_c = [" ".join(c for c in cells if c) for cells in rows_of(_section(page, "cast-c", None).split("</table>")[0])]
    cast_c = [t for t in cast_c if t]
    present = {s.upper() for s in ("a", "b", "c") if f'class="cast-{s}"' in page}
    result = {
        "zdroj_typ": "nahlad_lv",
        "lv": m.group(1),
        "hlavicka": head,
        "cast_a": cast_a,
        "stavby": stavby,
        "cast_b": {"vlastnici": owners, "ine_opravnene_osoby": []},
        "cast_c": cast_c,
        "legenda": legend,
        "tarchy": encumbrances_preview(cast_c, "C" in present),
        "plomby": None,
        "plomby_stav": "unknown",
        "plomby_poznamka": ("Seals (plomba) are not read from the LV preview: how it shows them has not been verified. "
                            "Check the page itself or import the extract (výpis z LV)."),
        "poznamka": "LV preview from the ESKN portal: no administrators/tenants section; encumbrances as shown on the page.",
    }
    if page_mentions_seal(page, owners):
        result |= {"plomby_stav": "mentioned",
                   "plomby_poznamka": ("The page of the LV preview mentions a seal (plomba); it was not evaluated. Check the "
                                       "page itself or import the extract (výpis z LV).")}
    if re.search(r"\biné\s+údaje\b", shown_text(page), re.I):  # rows of the extract; no preview with them was seen yet
        result["ine_udaje_neprecitane"] = True
    if listed and not stavby:
        result["stavby_neprecitane"] = True
    if result["tarchy"] == "none":
        result["tarchy_poznamka"] = ("Per the LV preview: part C is present with an empty table. The preview never "
                                     "writes 'Bez tiarch.'; only the extract (výpis z LV) states it explicitly.")
    partial = False
    if units or "table-byt-data" in part_b:
        tables = part_b.count("table-byt-data")
        if tables != len(units):
            raise ValueError(f"LV preview: {tables} unit tables but {len(units)} units parsed")
        paged = "ui-paginator" in part_b or "Zobraziť viac" in part_b
        partial = units_summary(result, units, _text(part_b), paged)
    result["uplnost"] = coverage(result, present, skipped=skipped, skipped_buildings=skipped_buildings, stated=stated,
                                 stated_buildings=stated_buildings, partial=partial)
    return result


def encumbrances_preview(lines: list[str], present: bool) -> str:
    """Preview: a present part C with an empty table means no encumbrances as shown by the portal
    (verified on a preview without and one with encumbrances); a missing part C is unknown."""
    if not present:
        return "unknown"
    return "see cast_c" if lines else "none"


PARSERS = (parse_nahlad, page_mentions_seal, shown_text, add_line, unit_header, unit_fields, units_summary, _text, _section, encumbrances_preview, buildings, _coded_cell,
           unread_parcel, stated_count, against_heading, parcel_counts, coverage, rows_of,
           split_person, translate)
