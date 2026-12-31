"""kataster_lv: build the URL of an LV extract (výpis z listu vlastníctva). No network.

The extract is behind Google reCAPTCHA; the user opens it in a browser and solves it
(the server never bypasses CAPTCHA), saves the page and imports it with kataster_lv_import.
"""

import json
from collections import Counter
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
MAX_BYTES = 20 * 1024 * 1024
MAX_FILES = 300
MAX_ASIDE = 30  # parcels, buildings and seals listed per document in `mimo_porovnania`; `pocet` counts all of them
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


def _date_key(raw: str | None) -> tuple:
    """'Údaje platné k' for ordering; () (before every date) when it is missing or unreadable."""
    for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y"):
        try:
            return datetime.strptime((raw or "").strip(), fmt).timetuple()[:6]
        except ValueError:
            continue
    return ()


def _rank(data: dict) -> tuple:
    """Which of two copies of one LV wins: newer data date, then the extract over the preview."""
    return _date_key(data["hlavicka"].get("Údaje platné k")), data.get("zdroj_typ") != "nahlad_lv"


def _norm(text: str | None) -> str:
    return " ".join((text or "").casefold().split())


def lost(candidate: dict, previous: dict) -> dict[str, int]:
    """What the candidate no longer has compared with the stored LV: owners (name, birth date, IČO),
    parcels (register, number), buildings (súpisné číslo, parcel) and read parts. Counts only, no names.
    Entries are counted, not distinct values: a person may be entered more than once, two parcels of one LV may have the
    same number and several buildings on a parcel may have no súpisné číslo, and one of them missing is a loss too."""
    def owners(d: dict) -> Counter:
        return Counter(tuple(_norm(o.get(k)) for k in ("meno", "datum_narodenia", "ico")) for o in d["cast_b"]["vlastnici"])

    def rows(d: dict, key: str, fields: tuple[str, ...]) -> Counter:
        return Counter(tuple(r.get(k) for k in fields) for r in d.get(key) or [])

    old_u, new_u = previous.get("uplnost") or {}, candidate.get("uplnost") or {}
    out = {
        "vlastnici": (owners(previous) - owners(candidate)).total(),
        "parcely": (rows(previous, "cast_a", ("register", "cislo")) - rows(candidate, "cast_a", ("register", "cislo"))).total(),
        "stavby": (rows(previous, "stavby", ("supisne_cislo", "parcela"))
                   - rows(candidate, "stavby", ("supisne_cislo", "parcela"))).total(),
        "casti": sum(old_u.get(p) == "read" and new_u.get(p) != "read" for p in ("cast_a", "cast_b", "cast_c")),
    }
    return {k: v for k, v in out.items() if v}


def part_c_state(data: dict) -> str:
    """none / see cast_c / unknown, as `tarchy` of the LV, but a row of part C that is a seal (plomba) or only says that
    there is no entry does not count as an encumbrance. No number of entries: a PDF extract gives one row per line."""
    state = data.get("tarchy") or "unknown"
    if state != "see cast_c":
        return state
    if _encumbrances(data):
        return state
    return "none" if any(_norm(t).rstrip(".") == "bez tiarch" for t in data["cast_c"]) else "unknown"


def _encumbrances(data: dict) -> dict[str, str]:
    """Rows of part C that are encumbrances, by their normalised text: no seals and no 'Bez tiarch.' or 'Bez zápisu.'"""
    return {_norm(t): t for t in data.get("cast_c") or []
            if not lv_parser.starts_seal(t) and _norm(t).rstrip(".") not in ("bez tiarch", "bez zápisu")}


def with_state(data: dict) -> dict:
    """The LV as the tools show it: `tarchy` by part_c_state. The stored import keeps the value of the parser."""
    return {**data, "tarchy": part_c_state(data)}


def has_seal(older: dict) -> bool:
    return bool(older["plomby"] or older["neprecitane_riadky"])


def _partial(d: dict) -> bool:
    """The document shows only a part of the LV: a partial extract, or not all units of a block of flats."""
    return (d.get("uplnost") or {}).get("rozsah") == "partial"


def _extract_note(d: dict) -> dict:
    """What a preview cannot tell and this extract does, see older_extract."""
    read = [s for s in d["plomby"] if s["stav"] == "read"]
    partial, state = _partial(d), part_c_state(d)
    return {"udaje_platne_k": d["hlavicka"].get("Údaje platné k"), **({"ciastocny": True} if partial else {}),
            "plomby": [{"konanie": s["konanie"], "tyka_sa": s["tyka_sa"]} for s in read],
            "neprecitane_riadky": len(d["plomby"]) - len(read),
            "tarchy": "unknown" if partial and state == "none" else state,
            "poznamka": "From an older extract, not the current state: the newer LV preview is not read for "
                        "seals (plomba) and never writes 'Bez tiarch.'."}


def sealed_partials(stored: dict, copies: list[dict], kept: list[dict]) -> list[dict]:
    """Notes of the partial extracts with a seal, kept beside the stored copy: a document of the whole LV takes the
    place of such an extract, but a preview imported later still has to learn of the seal, in whatever order the files
    came. Not needed once an extract of the whole LV with newer data is stored."""
    notes = kept + [_extract_note(d) for d in copies if _partial(d) and d.get("plomby")]
    if stored.get("plomby") is not None and not _partial(stored):
        notes = [n for n in notes if _date_key(n["udaje_platne_k"]) >= _rank(stored)[0]]
    return [json.loads(n) for n in sorted({json.dumps(n, sort_keys=True) for n in notes})]


def left_out_seals(stored: dict, kept: list[dict]) -> list[dict]:
    """Of sealed_partials those that are not older than the stored copy of the whole LV, the newest first, with the seals
    the stored copy does not show itself. All such extracts, because each may list other parcels."""
    shown = [(s.get("konanie"), s["tyka_sa"]) for s in stored.get("plomby") or []]
    late = [] if _partial(stored) else [
        {"udaje_platne_k": n["udaje_platne_k"],
         "plomby": [s for s in n["plomby"] if (s["konanie"], s["tyka_sa"]) not in shown],
         "neprecitane_riadky": n["neprecitane_riadky"],
         "poznamka": "From a partial extract that was not stored; the stored data of the whole LV do not tell of this seal "
                     "(plomba) and are not newer."}
        for n in kept if _date_key(n["udaje_platne_k"]) >= _rank(stored)[0]]
    return sorted((n for n in late if has_seal(n)), key=lambda n: _date_key(n["udaje_platne_k"]), reverse=True)


def _note_left_out(stored: dict, kept: list[dict]) -> None:
    notes = left_out_seals(stored, kept)
    if notes:
        stored["neulozene_ciastocne_vypisy"] = notes


def older_extract(preview: dict, copies: list[dict], kept: list[dict] | tuple = ()) -> dict | None:
    """Note for a preview about the newest older extract of the same LV: what the preview cannot tell. The date of data
    of that extract, its seals (the proceedings and what they concern, an owner by the order number in that extract; of
    unread rows only their number) and the state of part C by part_c_state; no text of an entry and no names. A preview
    among the copies hands over the note it carries, with the original date; a note is kept even when that extract
    showed nothing, or an extract still older would take its place. A partial extract lists only selected parcels:
    without a seal it leaves no note, and its 'Bez tiarch.' is not taken over. kept: sealed_partials."""
    known = []
    for note in [*(_extract_note(d) if d.get("plomby") is not None else d.get("starsi_vypis") for d in copies), *kept]:
        if note and _date_key(note["udaje_platne_k"]) < _rank(preview)[0]:
            sealed = has_seal(note)
            if sealed or not note.get("ciastocny"):  # the rest of the key only makes a tie independent of the order
                known.append(((_date_key(note["udaje_platne_k"]), sealed, not note.get("ciastocny"),
                               json.dumps(note, sort_keys=True)), note))
    return max(known, key=lambda k: k[0])[1] if known else None


def _note_older(preview: dict, copies: list[dict], kept: list[dict]) -> None:
    note = older_extract(preview, copies, kept)
    preview.pop("starsi_vypis", None)
    if note:
        preview["starsi_vypis"] = note


# _note_older and _note_left_out write a part of the stored LV, so they belong to the cache key like the parsers, with
# all that they call
LV_FUNCS = (*lv_parser.PARSERS, *nahlad_parser.PARSERS, *lv_pdf.PARSERS, _note_older, older_extract, _extract_note,
            sealed_partials, left_out_seals, _note_left_out, _partial, part_c_state, _encumbrances, _norm, has_seal, _date_key, _rank)
LV_VER = parser_version(*LV_FUNCS)


def _owner_key(o: dict) -> tuple:
    unit = o.get("jednotka") or {}
    return (_norm(o.get("meno")), _norm(o.get("datum_narodenia")), _norm(o.get("ico")),
            tuple(_norm(str(unit.get(k) or "")) for k in ("druh", "vchod", "cislo")))


def _owner_out(o: dict, **extra) -> dict:
    out = {k: o[k] for k in ("meno", "datum_narodenia", "ico", "podiel", "jednotka") if o.get(k)}
    return {**out, **extra}


def _entry(o: dict) -> tuple:
    """(person, share): a person may be entered more than once, only the share tells such entries apart."""
    return _owner_key(o), (o.get("podiel") or "").replace(" ", "")


def _owner_entries(d: dict) -> dict:
    """Entries of part B by (person, share, how many times so far)."""
    out, seen = {}, Counter()
    for o in (d.get("cast_b") or {}).get("vlastnici") or []:
        key = _entry(o)
        seen[key] += 1
        out[(*key, seen[key])] = o
    return out


def _changed_shares(a: dict, b: dict) -> list[tuple[tuple, tuple]]:
    """Entries (by key, older and newer) with a changed share: one entry of the person is missing and one is new. With
    more of them it is not known which became which."""
    differs: dict[tuple, tuple[list, list]] = {}
    for side, keys in enumerate((a.keys() - b.keys(), b.keys() - a.keys())):
        for k in keys:
            differs.setdefault(k[0], ([], []))[side].append(k)
    return [(gone[0], added[0]) for gone, added in differs.values() if len(gone) == len(added) == 1]


def _owner_changes(old: dict, new: dict, partial: tuple[bool, bool]) -> tuple[dict, dict]:
    """(changes of owners, what could not be compared). Entries are compared, not persons, and their order means
    nothing. What _changed_shares cannot pair stays added and removed. `pocet_zapisov` is the number of entries of a
    person entered more than once, in the older and in the newer document: the person is gone only when the second is
    0."""
    a, b = _owner_entries(old), _owner_entries(new)
    count = [Counter(k[0] for k in d) for d in (a, b)]

    def show(key: tuple, o: dict, **extra) -> dict:
        n = [c[key[0]] for c in count]
        return _owner_out(o, **extra, **({"pocet_zapisov": n} if max(n) > 1 else {}))

    shares = []
    for gone, added in _changed_shares(a, b):
        was, now = a.pop(gone), b.pop(added)
        shares.append(show(added, now, podiel=[was.get("podiel"), now.get("podiel")]))
    out, aside = _added_removed({k: show(k, o) for k, o in a.items()}, {k: show(k, o) for k, o in b.items()},
                                lambda o: o, partial, listed=False)
    if shares:
        out["zmeneny_podiel"] = sorted(shares, key=str)
    return out, aside


def _parcels_partial(d: dict) -> bool:
    """A preview is partial only by its units, its part A is whole; an extract may be one of selected parcels."""
    return _partial(d) and d.get("zdroj_typ") != "nahlad_lv"


def _aside(older: list, newer: list, listed: bool = True) -> dict:
    """What is in one document only and proves no change, because the other document need not show it."""
    return {side: {"pocet": len(items), **({"zoznam": sorted(items, key=str)[:MAX_ASIDE]} if listed else {})}
            for side, items in (("len_v_starsom", older), ("len_v_novsom", newer)) if items}


def _added_removed(old: dict, new: dict, show, partial: tuple[bool, bool] = (False, False),
                   listed: bool = True) -> tuple[dict, dict]:
    """(what was added and removed, what could not be compared). partial: the older, the newer document need not show
    everything, so what is missing from it did not have to be added later or to disappear."""
    added = [show(new[k]) for k in new.keys() - old.keys()]
    gone = [show(old[k]) for k in old.keys() - new.keys()]
    aside = _aside(gone if partial[1] else [], added if partial[0] else [], listed)
    out = {"pribudli": [] if partial[0] else added, "ubudli": [] if partial[1] else gone}
    return {k: sorted(v, key=str) for k, v in out.items() if v}, aside


def _unit_names(d: dict, row: dict) -> tuple[str, str]:
    """(code, name) of the original k.ú. of a parcel, each empty when this LV does not tell it."""
    value = (row.get("povodne_ku") or "").strip()
    legend = (d.get("legenda") or {}).get("povodne_ku") or {}
    code, name = next((pair for pair in legend.items() if value in pair), (value, "") if value.isdigit() else ("", value))
    return _norm(code), _norm(name)


def _same_unit(a: tuple[str, str], b: tuple[str, str]) -> bool | None:
    """Do two parcels have the same original k.ú. (or both none)? None when the documents do not tell."""
    if not any(a) and not any(b):
        return True
    for x, y in ((a[1], b[1]), (a[0], b[0])):  # codes only when one of the names is missing
        if x and y:
            return x == y
    return None


def _pair_parcels(old: list[tuple], new: list[tuple], whole: bool) -> tuple[list[tuple], list, list, bool]:
    """Rows (unit, content, row) with one register and number -> (pairs, older only, newer only, are the rest unclear).
    A parcel number of the register E may repeat within a k.ú., the LV tells such parcels apart by the original k.ú.
    Paired by it where it is there once in both documents, then by the same content, then the last two left. The order
    of the rows means nothing. whole: neither document may leave a parcel out."""
    old, new, pairs = list(old), list(new), []
    single = len(old) <= 1 and len(new) <= 1

    def pair(a: tuple, b: tuple) -> None:
        old.remove(a)
        new.remove(b)
        pairs.append((a, b))

    def same(rows: list, row: tuple) -> list:
        return [r for r in rows if _same_unit(r[0], row[0])]

    for a in list(old):
        hits = same(new, a)
        if len(hits) == 1 and len(same(old, hits[0])) == 1:
            pair(a, hits[0])
    for sure in (True, False):  # the same original k.ú. first, then one that is not known to be another
        for a in list(old):
            b = next((b for b in new if b[1] == a[1] and (_same_unit(a[0], b[0]) if sure
                                                          else _same_unit(a[0], b[0]) is not False)), None)
            if b is not None:
                pair(a, b)
    rest = [[r for r in rows if any(_same_unit(r[0], o[0]) is not False for o in others)]
            for rows, others in ((old, new), (new, old))]
    if len(rest[0]) == len(rest[1]) == 1 and (whole or single):
        pair(rest[0][0], rest[1][0])
        rest = [[], []]
    return pairs, old, new, bool(rest[0])


def _parcel_changes(old: dict, new: dict, whole: bool) -> tuple[dict, dict, int, list[str]]:
    """(changes of parcels, what could not be compared, number of parcels compared, numbers that could not be paired)"""
    groups: dict[tuple, tuple[list, list]] = {}
    for side, d in enumerate((old, new)):
        for r in d.get("cast_a") or []:
            groups.setdefault((r.get("register"), r.get("cislo")), ([], []))[side].append(
                (_unit_names(d, r), (r.get("vymera_m2"), r.get("druh_pozemku")), r))
    lists: dict[str, list] = {"pribudli": [], "ubudli": []}
    edited, aside, compared, unclear = [], ([], []), 0, []
    for key in sorted(groups, key=str):
        rows = [sorted(side, key=lambda r: (r[0], str(r[1]))) for side in groups[key]]
        pairs, gone, added, unpaired = _pair_parcels(*rows, whole)
        compared += len(pairs)
        number = f"{key[0]} {key[1]}"
        # which of the rows with the same content was paired is a guess unless both name the original k.ú.
        guessed = {a[1] for a, b in pairs if a[1] == b[1] and _same_unit(a[0], b[0]) is None}
        several = max(map(len, rows)) > 1 or (gone and added)

        def label(row: tuple, area: bool = True) -> str:
            unit = (row[2].get("povodne_ku") or "").strip()
            if several and unit and row[1] not in guessed:
                return f"{number} (pôvodné k.ú. {unit})"
            return f"{number} ({row[1][0]} m²)" if several and area and row[1][0] is not None else number

        for a, b in pairs:
            diff = {f: [a[2].get(f), b[2].get(f)] for f in ("vymera_m2", "druh_pozemku") if a[2].get(f) != b[2].get(f)}
            if diff:
                edited.append({"parcela": label(b, "vymera_m2" not in diff), **diff})
        if unpaired:
            unclear.append(number)
        for side, name, only in ((0, "ubudli", gone), (1, "pribudli", added)):
            (aside[side] if unpaired or not whole else lists[name]).extend(map(label, only))
    out: dict = {k: sorted(v) for k, v in lists.items() if v}
    if edited:
        out["zmenene"] = edited
    return out, _aside(*aside), compared, unclear


def _partial_note(old: dict, new: dict, parcels: int, aside: bool) -> str | None:
    """Which of the documents is partial and what that means for the comparison."""
    who = [f"the {name} document " + ("does not show all units" if d.get("jednotky_poznamka") else
                                      "is a partial extract (čiastočný výpis)")
           for name, d in (("older", old), ("newer", new)) if _partial(d)]
    if not who:
        return None
    return (" and ".join(who) + ": "
            + (f"only the parcels in both documents ({parcels}) were compared; "
               if _parcels_partial(old) or _parcels_partial(new) else "")
            + ("what `mimo_porovnania` counts was not compared: these documents do not tell that it disappeared or was added"
               if aside else "whether anything else on the LV changed is not known from these documents"))


def seal_changes(old: dict, new: dict) -> tuple[dict, bool, str | None, dict]:
    """Seals of two imports of the same LV -> (what differs, whether anything of it is certainly a change, why they
    could not be fully compared or None, what a partial document leaves out of the comparison).
    Paired by the number of the proceeding and by what they concern. An owner is recognised by the person and, when
    entered more than once, by the share, because the order number may move between two extracts; by the order number
    only where the share does not tell the entries apart, and a difference that may be just a moved number gets a
    `poznamka`. Only the order number (of the document the seal is in) is returned."""
    blind = [name for name, d in (("older", old), ("newer", new)) if d.get("plomby") is None]
    if blind:
        return ({}, False,
                f"not compared: seals (plomba) are not read from the LV preview ({' and '.join(blind)} document)", {})

    def owners(d: dict) -> list[dict]:
        return (d.get("cast_b") or {}).get("vlastnici") or []

    def concerned(d: dict, about: dict) -> list[dict]:
        return [o for o in owners(d)
                if o.get("poradie") == about["poradie"] and o.get("jednotka") == about.get("jednotka")]

    # an entry with a changed share is the same entry
    renamed = {now[:2]: was[:2] for was, now in _changed_shares(_owner_entries(old), _owner_entries(new))}

    def entry(o: dict) -> tuple:
        return renamed.get(_entry(o), _entry(o))

    count = [Counter(entry(o) for o in owners(d)) for d in (old, new)]
    # persons with entries missing and new entries: not known which became which
    unclear = {k[0] for k in count[0] - count[1]} & {k[0] for k in count[1] - count[0]}

    def mark(o: dict) -> tuple:
        """(person, share, order number); the last two are None where they do not tell the entry"""
        person, share = entry(o)
        n = [c[person, share] for c in count]
        if person in unclear and n[0] != n[1]:
            return person, None, o.get("poradie")
        return person, share, o.get("poradie") if max(n) > 1 else None

    def subject(d: dict, about: dict) -> tuple:
        if about["druh"] != "vlastnik":
            return tuple(about.get(k) for k in ("druh", "register", "cislo", "cast"))
        return ("vlastnik", *(sorted(map(mark, concerned(d, about)), key=str) or [(None, about["poradie"], None)]))

    def read(d: dict) -> list[tuple]:
        return [(s["konanie"], subject(d, s["tyka_sa"]), _norm(s.get("druh_listiny")), s)
                for s in d["plomby"] if s["stav"] == "read"]

    def show(seal: dict, **extra) -> dict:
        return {**{k: seal.get(k) for k in ("konanie", "register", "druh_listiny", "tyka_sa")}, **extra}

    gone, added, edited = read(old), read(new), []
    for fields in (3, 2):  # first with the same kind of document, then without it
        for a in list(gone):
            b = next((b for b in added if b[:fields] == a[:fields]), None)
            if b is not None:
                gone.remove(a)
                added.remove(b)
                if fields == 2:
                    edited.append(show(b[3], druh_listiny=[a[3].get("druh_listiny"), b[3].get("druh_listiny")]))

    def but_number(seal: tuple) -> tuple | None:
        return (seal[0], *(m[:2] for m in seal[1][1:])) if seal[1][0] == "vlastnik" else None

    times = [Counter(map(but_number, seals)) for seals in (gone, added)]

    def moved(seal: tuple) -> bool:
        """The same proceeding and entries in both lists: only the order number differs, or they would be paired."""
        key = but_number(seal)
        return key is not None and all(t[key] for t in times)

    def certain(seal: tuple, side: int) -> bool:
        """Not maybe an unread row, nor maybe only a moved number, which does not explain more seals than there were."""
        key = but_number(seal)
        return not unread[1 - side] and not (moved(seal) and times[side][key] <= times[1 - side][key])

    def listed(seal: tuple, unread: int) -> dict:
        return show(seal[3], **({"neiste": True} if unread else {}), **({"poznamka": (
            "The person is entered more than once and the share does not tell the entries apart, so the seal was "
            "paired by the order number: the difference may be only a moved number.")} if moved(seal) else {}))

    def left_out(seal: tuple, side: int) -> bool:
        """The other document may miss the seal only because it does not show what the seal concerns."""
        kind, *about = seal[1]
        other = (new, old)[side]
        if kind == "parcela":
            return ((_parcels_partial(old) or _parcels_partial(new))
                    and tuple(about[:2]) not in {(r.get("register"), r.get("cislo")) for r in other.get("cast_a") or []})
        if kind == "vlastnik":
            return _partial(other) and all(count[1 - side][entry(o)] < count[side][entry(o)]
                                           for o in concerned((old, new)[side], seal[3]["tyka_sa"]))
        return _partial(other)

    aside = _aside([show(s[3]) for s in gone if left_out(s, 0)], [show(s[3]) for s in added if left_out(s, 1)])
    gone, added = [s for s in gone if not left_out(s, 0)], [s for s in added if not left_out(s, 1)]
    unread = [sum(s["stav"] != "read" for s in d["plomby"]) for d in (old, new)]
    lists = {"pribudli": [listed(s, unread[0]) for s in added],
             "ubudli": [listed(s, unread[1]) for s in gone],
             "zmenene": edited}
    out: dict = {k: v for k, v in lists.items() if v}
    if gone:
        out["poznamka"] = ("Seals in `ubudli` are "
                           + ("not among the rows read in" if unread[1] else "no longer in")
                           + " the newer extract; it does not say how the proceeding ended.")
    note = (f"compared only partly: {unread[0]} row(s) of the older and {unread[1]} of the newer document mention "
            "a seal (plomba) but were not read; a seal marked `neiste` may be one of them") if any(unread) else None
    changed = bool(edited) or any(certain(s, 0) for s in gone) or any(certain(s, 1) for s in added)
    return out, changed, note, aside


def changes(first: dict, second: dict) -> dict:
    """What changed between two imports of the same LV, older -> newer by 'Údaje platné k' (then extract over
    preview). Owners by name, birth date or IČO and unit, every entry of a person (_owner_changes); parcels by register
    and number, more parcels with the same ones by the original k.ú., then by area and land type (_pair_parcels);
    buildings by súpisné číslo and parcel; encumbrances by text, only when both documents are of the same kind (the
    preview and the extract word part C differently); seals by seal_changes. With a partial extract only parcels in both
    documents are compared. Whether it carries all owners, buildings and encumbrances is not verified, so what is missing
    from it is not a change, but what it shows and the other, not partial document does not, is one. Parcels with
    the same number that differ are a change also when it is not known which became which, unless one of the documents may
    leave parcels out. `bez_zmien` is None when no change was found but something could not be compared, or when the seals
    differ only by what may be a moved order number. Local data only, no portal request."""
    old, new = (first, second) if _rank(first) <= _rank(second) else (second, first)

    partial = (_partial(old), _partial(new))
    aside: dict[str, dict] = {}
    vl, aside["vlastnici"] = _owner_changes(old, new, partial)

    parcels_partial = (_parcels_partial(old), _parcels_partial(new))
    whole = not any(parcels_partial)
    pa, aside["parcely"], compared, unclear = _parcel_changes(old, new, whole)

    def buildings(d: dict) -> dict:
        return {(r.get("supisne_cislo"), r.get("parcela")): r for r in d.get("stavby") or []}

    st, aside["stavby"] = _added_removed(
        buildings(old), buildings(new), lambda r: f"súpisné číslo {r.get('supisne_cislo')} na parcele {r.get('parcela')}",
        parcels_partial)

    def origin(d: dict) -> dict:
        return {"udaje_platne_k": d["hlavicka"].get("Údaje platné k"), "zdroj_typ": d.get("zdroj_typ"),
                **({"ciastocny": True} if _partial(d) else {})}

    out: dict = {
        "od": origin(old), "do": origin(new),
        **({"vlastnici": vl} if vl else {}), **({"parcely": pa} if pa else {}), **({"stavby": st} if st else {}),
    }
    if old.get("zdroj_typ") != new.get("zdroj_typ"):
        out["tarchy_neporovnane"] = ("different document kinds (HTML extract, PDF extract and LV preview may word part C "
                                     "differently)")
    elif "unknown" in (old.get("tarchy"), new.get("tarchy")):
        out["tarchy_neporovnane"] = "part C missing or unreadable in one of the documents"
    else:
        ta, aside["tarchy"] = _added_removed(_encumbrances(old), _encumbrances(new), lambda t: t, partial, listed=False)
        if ta:
            out["tarchy"] = ta
        elif "unknown" in (part_c_state(old), part_c_state(new)):
            out["tarchy_neporovnane"] = ("part C of one of the documents has neither an encumbrance nor 'Bez tiarch.' "
                                         "(e.g. only a seal)")
    seals, seals_changed, not_compared, aside["plomby"] = seal_changes(old, new)
    if seals:
        out["plomby"] = seals
    if not_compared:
        out["plomby_neporovnane"] = not_compared
    aside = {k: v for k, v in aside.items() if v}
    note = "; ".join(filter(None, (_partial_note(old, new, compared, bool(aside)), unclear and (
        f"{', '.join(unclear)}: more parcels of the LV have this register and number; "
        + ("they changed, but it cannot be told which of those in `mimo_porovnania` the change concerns" if whole else
           "those in `mimo_porovnania` differ between the documents and it is not known which became which")))))
    if note:
        out["ciastocne_porovnanie"] = note
    if aside:
        out["mimo_porovnania"] = aside
    changed = seals_changed or (unclear and whole) or any(k in out for k in ("vlastnici", "parcely", "stavby", "tarchy"))
    unsure = seals or not_compared or note or "tarchy_neporovnane" in out
    out["bez_zmien"] = False if changed else None if unsure else True
    return out


def replace_decision(candidate: dict, previous: dict) -> tuple[bool, dict[str, int]]:
    """Does the candidate replace the stored copy of the same LV?
    A document that is not marked as partial always replaces a partial one, even with an older or unknown date, and a
    partial one never replaces it, whichever was imported first. Between two of the same sort:
    a newer 'Údaje platné k' always wins (an owner may really have left: the loss is reported, not blocking);
    an older or unknown date never replaces a dated copy; at the same date nothing may be lost (a truncated save) and
    the extract beats the preview."""
    if _partial(candidate) and not _partial(previous):
        return False, {}
    gone = lost(candidate, previous)
    if _partial(previous) and not _partial(candidate):
        return True, gone
    (new_date, new_kind), (old_date, old_kind) = _rank(candidate), _rank(previous)
    if new_date != old_date:
        return (bool(new_date) and new_date > old_date), gone
    return (not gone and new_kind >= old_kind), gone


def store_import(cache: Cache, data: dict, names: list[str],
                 others: list[dict]) -> tuple[float, bool, dict[str, int], dict | None]:
    """Decide and write under one SQLite write lock; a rejected candidate keeps the stored row and its time.
    The stored preview carries a note about an older extract (older_extract), the same whichever of them was imported
    first: from the copy stored before, the rejected candidate or one of others, the other copies of the same call.
    A stored document of the whole LV also carries the seals of the partial extracts it took the place of (left_out_seals).
    The notes are a part of the row, so they are deleted with it, and so is what sealed_partials keeps (`ciastocne` beside
    `lv`).
    Also returns the copy that was stored before (None if there was none), for the comparison."""
    key = f"{ku_code(data['hlavicka'].get('Katastrálne územie', ''))}|{data['lv']}"
    with cache.db:
        cache.db.execute("BEGIN IMMEDIATE")
        previous = cache.get(IMPORT, LV_VER, key, PERSONAL_TTL)
        gone: dict[str, int] = {}
        before = previous[0]["lv"] if previous else None
        kept = (previous[0].get("ciastocne") or []) if previous else []
        copies = [data, *others, *([before] if before else [])]
        if previous:
            ok, gone = replace_decision(data, before)
            if not ok:
                notes = sealed_partials(before, copies, kept)
                _note_left_out(before, notes)
                if before.get("plomby") is None:
                    _note_older(before, copies, notes)
                if before.get("plomby") is None or notes != kept:
                    row = {**previous[0], **({"ciastocne": notes} if notes else {})}  # its "lv" is before
                    cache.amend(IMPORT, LV_VER, key, row)
                return previous[1], False, gone, before
        notes = sealed_partials(data, copies, kept)
        _note_left_out(data, notes)
        if data.get("plomby") is None:
            _note_older(data, copies, notes)
        ts = cache.put(IMPORT, LV_VER, key, {"zdroj": names[0], "subory": names, "lv": data,
                                             **({"ciastocne": notes} if notes else {})})
    return ts, True, gone, before


def parcels_incomplete(data: dict) -> bool:
    """Part A has rows that were not read, or states another number of parcels than was read."""
    u = data.get("uplnost") or {}
    return bool(u.get("cast_a_neprecitane_riadky")) or any(
        n["stav"] == "mismatch" for n in (u.get("parcely_podla_hlavicky") or {}).values())


def buildings_unread(data: dict) -> bool:
    """The whole buildings table, or some of its rows, were not read."""
    return bool(data.get("stavby_neprecitane") or (data.get("uplnost") or {}).get("stavby_neprecitane_riadky"))


def buildings_differ(data: dict) -> bool:
    """The LV states another number of buildings than was read, and the unread rows reported already do not explain it."""
    u = data.get("uplnost") or {}
    n = u.get("stavby_podla_hlavicky") or {}
    return (n.get("stav") == "mismatch" and not data.get("stavby_neprecitane")
            and n["uvedene"] != n["precitane"] + (u.get("stavby_neprecitane_riadky") or 0))


def seal_label(seal: dict, source: str = "") -> str:
    """'V-1/2025 (parcel C 12/3)' for a warning; owners only by their order number (source: the document it is from)."""
    about = seal["tyka_sa"]
    where = {"lv": "the whole LV", "parcela": f"parcel {about.get('register')} {about.get('cislo')}",
             "vlastnik": f"owner no. {about.get('poradie')}{source}"}.get(about["druh"], f"place in part {about.get('cast')} not determined")
    unit = f", unit {about['jednotka'].get('cislo')}" if about.get("jednotka") else ""
    return f"{seal['konanie']} ({where}{unit})"


def _noted_from(preview: dict | None, extract: dict) -> bool:
    note = (preview or {}).get("starsi_vypis")
    return bool(note) and note["udaje_platne_k"] == extract["hlavicka"].get("Údaje platné k")


PART_C_SAID = {"none": "said 'Bez tiarch.' in part C", "see cast_c": "had encumbrances (ťarchy) in part C"}


def _older_label(older: dict) -> str:
    return (f"an older {'partial ' if older.get('ciastocny') else ''}extract (data as of "
            f"{older['udaje_platne_k'] or 'an unknown date'})")


def seal_notes(name: str, data: dict) -> list[str]:
    """Warnings about the seals of an imported LV: owners only by order number, unread rows only by their count.
    First the partial extracts that were not stored (left_out_seals), their data are the newest. A preview speaks only
    of an older extract (older_extract) that had a seal; for the others there is part_c_notes."""
    seals = data.get("plomby") or []
    read = [s for s in seals if s["stav"] == "read"]
    date = data["hlavicka"].get("Údaje platné k")
    notes = []
    for late in data.get("neulozene_ciastocne_vypisy") or []:
        newer = _date_key(late["udaje_platne_k"]) > _date_key(date)
        said = (["has a seal (plomba): " + "; ".join(seal_label(s, " in that extract") for s in late["plomby"])]
                if late["plomby"] else [])
        if late["neprecitane_riadky"]:
            said.append(f"mentions a seal (plomba) in {late['neprecitane_riadky']} row(s) that were not read")
        notes.append(f"{name}: a {'newer ' if newer else ''}partial extract (čiastočný výpis) as of "
                     f"{late['udaje_platne_k'] or 'an unknown date'}, which was not stored, " + " and ".join(said)
                     + f". The stored data of the whole LV are as of {date or 'an unknown date'}; check a new extract of the "
                     "whole LV (výpis z LV).")
    if data.get("plomby_stav") == "mentioned":
        notes.append(f"{name}: the page of the LV preview mentions a seal (plomba), which the server did not evaluate; check the "
                     "page itself or import the extract (výpis z LV).")
    if read:
        notes.append(f"{name}: seal (plomba) marked, a land registry proceeding was pending as of the date of data "
                     f"({data['hlavicka'].get('Údaje platné k') or 'unknown'}): "
                     + "; ".join(seal_label(s) for s in read) + ".")
    if len(seals) > len(read):
        notes.append(f"{name}: {len(seals) - len(read)} row(s) mention a seal (plomba) but were not read; "
                     "check them in the document.")
    older = data.get("starsi_vypis")
    if older and has_seal(older):
        said = []
        if older["plomby"]:
            said.append("had a seal (plomba): " + "; ".join(seal_label(s, " in that extract") for s in older["plomby"]))
        if older["neprecitane_riadky"]:
            said.append(f"mentioned a seal (plomba) in {older['neprecitane_riadky']} row(s) that were not read")
        if older["tarchy"] in PART_C_SAID:
            said.append(PART_C_SAID[older["tarchy"]])
        notes.append(f"{name}: {_older_label(older)} " + ", ".join(said[:-1]) + (" and " if said[1:] else "") + said[-1]
                     + ". Not the current state: the newer LV preview does not tell whether the proceeding is still "
                     "pending; check a new extract (výpis z LV).")
    return notes


def part_c_notes(named: list[tuple[str, dict]]) -> list[str]:
    """One warning for all the previews whose older extract had no seal: what its part C said, with its date."""
    said = [f"{name}: {_older_label(older)} {PART_C_SAID[older['tarchy']]}" for name, older in
            ((name, data.get("starsi_vypis")) for name, data in named)
            if older and not has_seal(older) and older["tarchy"] in PART_C_SAID]
    return ["; ".join(said) + ". Not the current state; for that check a new extract (výpis z LV)."] if said else []


def _coverage_warnings(env: Envelope, lv_no: str, data: dict) -> None:
    """Say what the document does not prove: unknown encumbrances, missing parts, a partial extract; and its seals."""
    for note in [*seal_notes(f"LV {lv_no}", data), *part_c_notes([(f"LV {lv_no}", data)])]:
        env.warn(note)
    if part_c_state(data) == "unknown":
        env.warn(f"LV {lv_no}: part C (encumbrances) "
                 + ("is missing or empty" if data.get("tarchy") == "unknown" else
                    "has neither an encumbrance nor 'Bez tiarch.' (e.g. only a seal)")
                 + "; absence of encumbrances is not confirmed.")
    u = data.get("uplnost") or {}
    missing = [p[-1].upper() for p in ("cast_a", "cast_b", "cast_c") if u.get(p) == "missing"]
    if missing:
        env.warn(f"LV {lv_no}: part(s) {', '.join(missing)} not in the document; it may be incomplete (truncated save).")
    if u.get("cast_a_neprecitane_riadky"):
        env.warn(f"LV {lv_no}: {u['cast_a_neprecitane_riadky']} row(s) of part A were not read (parcel number in an "
                 "unusual form); the list of parcels and their total area are not complete.")
    if data.get("stavby_neprecitane"):
        preview = data.get("zdroj_typ") == "nahlad_lv"
        env.warn(f"LV {lv_no}: the {'preview' if preview else 'extract'} lists buildings (stavby) that could not be read; "
                 + ("check them on the page itself." if preview else
                    "the LV preview (Náhľad LV) of the same LV is read reliably."))
    if u.get("stavby_neprecitane_riadky"):
        env.warn(f"LV {lv_no}: {u['stavby_neprecitane_riadky']} row(s) of the buildings table were not read (parcel "
                 "under the building in an unusual form); the list of buildings is not complete.")
    if data.get("ine_udaje_neprecitane"):
        env.warn(f"LV {lv_no}: the page of the LV preview has 'Iné údaje' (other data), which the server does not read from a "
                 "preview; check the page itself or import the extract (výpis z LV).")
    if u.get("nezaradene_riadky"):
        env.warn(f"LV {lv_no}: {u['nezaradene_riadky']} row(s) 'Iné údaje', 'Titul nadobudnutia' or 'Poznámky' could not be "
                 "assigned to a parcel, a building, a unit or an owner and are not in the result; see the document.")
    for reg, n in (u.get("parcely_podla_hlavicky") or {}).items():
        if n["stav"] == "mismatch":
            env.warn(f"LV {lv_no}: the document states {n['uvedene']} parcel(s) of register {reg}, {n['precitane']} "
                     "read; the list of parcels may not be complete.")
    if buildings_differ(data):
        n = u["stavby_podla_hlavicky"]
        env.warn(f"LV {lv_no}: the document states {n['uvedene']} building(s), {n['precitane']} read; compare the list "
                 "of buildings with the document (it may count a building on several parcels in another way).")
    if data.get("jednotky_poznamka"):
        env.warn(f"LV {lv_no}: {data['jednotky_poznamka']}")
    elif u.get("rozsah") == "partial":
        env.warn(f"LV {lv_no}: partial extract (čiastočný výpis): it lists only selected parcels.")


def left_out_note(lv_no: str, stored: dict, left_out: list[dict]) -> str | None:
    """A document newer than the stored copy was not stored. By replace_decision that can only be a partial one beside a
    copy that is not marked as partial. Says the dates, the kind of the document and that it shows a seal, never its content."""
    newer = [d for d in left_out if _rank(d)[0] > _rank(stored)[0]]
    if not newer:
        return None
    newest = max(newer, key=_rank)
    date = stored["hlavicka"].get("Údaje platné k")
    return (f"LV {lv_no}: the stored copy is the document " + (f"as of {date}" if date else "without a date of data")
            + ", which is not marked as partial; the newer "
            + ("document that does not show all units" if newest.get("jednotky_poznamka") else
               "partial extract (čiastočný výpis)")
            + f" as of {newest['hlavicka']['Údaje platné k']} was not stored"
            + ". Tools that read the stored import (kataster_osoba_prehlad, kataster_sprava, kataster_kontrola_prilohy) "
              "therefore work with the older data of the whole LV"
            + ("; of the newer one they only mention the seal (plomba)." if newest.get("plomby") else "."))


def _seals_out(data: dict) -> dict:
    """Seals for the summary: without the text of unread rows, which may name people."""
    seals = data.get("plomby")
    return {"plomby": None if seals is None else [{k: v for k, v in s.items() if k != "text"} for s in seals],
            **{k: data[k] for k in ("plomby_stav", "plomby_poznamka", "neulozene_ciastocne_vypisy", "starsi_vypis")
               if k in data}}


def _summary(ku: str, data: dict, files: list[str], ts: float) -> dict:
    b = data.get("cast_b") or {}
    return {
        "ku_kod": ku, "lv": data["lv"], "zdroj_typ": data.get("zdroj_typ"), "subory": files,
        "udaje_platne_k": data["hlavicka"].get("Údaje platné k"), "parcely": len(data.get("cast_a") or []),
        "stavby": len(data.get("stavby") or []),
        **({"jednotky": data["jednotky_pocet"]} if data.get("jednotky_pocet") else {}),
        "vlastnici": len(b.get("vlastnici") or []), "tarchy": part_c_state(data), **_seals_out(data),
        "uplnost": data.get("uplnost"),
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
        notes; administrators and tenants) and part C (encumbrances, ťarchy). `tarchy`: "see cast_c" (at least one
        entry), "none" ('Bez tiarch.' in the extract, an empty table in the preview) or "unknown"; a seal in part C is
        not an encumbrance, it is in `cast_c` and in `plomby`. A block of flats lists its units in
        `jednotky` (flat or non-residential premises, entrance, floor, share of the common parts) and each owner
        of a unit carries `jednotka`. `plomby` lists the seals (plomba: a pending land registry proceeding) of an
        extract: `konanie` (e.g. V-1/2025), `register` (V vklad, Z záznam, X correction of an error), `druh_listiny`
        and `tyka_sa` (parcela, vlastnik by order number, or the whole lv); a row that could not be read keeps its
        `text` with stav "unread". plomby_stav "not_found" means only that this document shows none as of its date,
        "unknown" (LV preview) that seals were not looked for, "mentioned" (LV preview) that the page has the word plomba
        somewhere and the user should check it: never report the LV as free of seals. `ine_udaje_neprecitane`: the preview
        has "Iné údaje", not read. A
        stored preview keeps in `starsi_vypis` what the newest older extract said, whichever was imported first: its date
        of data, the proceedings of its seals and what they concerned, and `tarchy` of its part C (no text of entries):
        say "the older extract as of <date> had a seal" or "said 'Bez tiarch.'", never that it is the current state.
        A partial extract (čiastočný výpis) never takes the place of a document of the whole LV; the seals of one that is not
        older than the stored document are listed in `neulozene_ciastocne_vypisy`: say them first, with their date, and do not
        report "not_found" of the stored document alone.
        zdroj_typ tells the input:
        vypis_lv_html, vypis_lv_pdf or nahlad_lv (the preview has no administrators/tenants section).
        A folder or several paths: a summary per LV (the same LV twice is merged: newer data, extract before
        preview), unreadable files are listed in varovania.
        When an earlier copy of the same LV exists (stored by a previous import, or another file of this call),
        `zmeny` lists what changed from the older to the newer data: owners added/removed and changed shares (a person
        entered more than once has a row per entry and `pocet_zapisov`, their entries in the older and in the newer
        document: say that they are no longer an owner only when the second number is 0),
        parcels added/removed and changed area or land type (a number that is on the LV more than once carries the
        original k.ú. or the area in brackets), buildings, encumbrances (only between documents of the same kind) and
        seals (`plomby`; an owner by the order number in the document the seal is in; repeat the `poznamka` of a seal, it may be the same one under another number). A seal in
        `ubudli` is only no longer in the newer extract: never say that the proceeding ended with an entry. `bez_zmien`
        is true when nothing changed, false when something did, and null when no change was found but something could
        not be compared, or the only difference is a seal with such a `poznamka`: do not report null as "no changes".
        `plomby_neporovnane` and `tarchy_neporovnane` say why
        (e.g. an LV preview, or an HTML and a PDF extract). `ciastocne_porovnanie` says which document is partial
        (`ciastocny` in `od`/`do`): of a partial extract only the parcels in both documents are compared, and what
        `mimo_porovnania` counts is only in the older or only in the newer document; never report it as gone or added.
        It also names the parcels with the same number that differ but could not be paired: say that they changed but
        not which of them (`bez_zmien` is false), or, with a partial extract, that it is not known (null).
        Makes no network request. Results are kept in the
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
                ts, saved, gone, before = store_import(app.osoby, data, names, others.get((ku, lv_no), []))
                data["ulozenie"] = {"stav": "stored" if saved else "preserved_existing"}
                bases = [*others.get((ku, lv_no), []), *([before] if before else [])]
                if bases:  # compare with the newest other copy: the stored one or another file of this call
                    data["zmeny"] = changes(max(bases, key=_rank), data)
                    data["sledovanie_zmien"] = navod.watch()
                what = ", ".join(f"{n} {k}" for k, n in gone.items())
                entries = ("number of entries, an owner entered more than once may still be listed; "
                           if "vlastnici" in gone else "")
                if saved:
                    env.source(IMPORT, names[0], oficialny=False, z_cache=False, cas=ts_iso(ts))
                    if gone and _partial(before) and not _partial(data):
                        env.warn(f"LV {lv_no}: a document that is not marked as partial replaced the stored partial one; "
                                 f"only the partial one listed: {what} ({entries}a change between their dates, or check the "
                                 "document is complete).")
                    elif gone:
                        env.warn(f"LV {lv_no}: newer data replaced the stored copy; no longer listed: {what} "
                                 f"({entries}a change of ownership, or check the document is complete).")
                else:
                    env.source(IMPORT, names[0], oficialny=False, z_cache=False)
                    env.warn(f"LV {lv_no}: not stored; the stored copy is kept (older or unknown date, partial "
                             "extract over a full one, or same date with less content"
                             + (f": {what}" if what else "") + "). The result describes the input; "
                             "kataster_osoba_prehlad keeps using the stored copy."
                             + (" The stored newer LV preview now carries a note from this extract (starsi_vypis)."
                                if data.get("plomby") is not None and _noted_from(before, data) else ""))
                note = (left_out_note(lv_no, data, bases) if saved else
                        left_out_note(lv_no, before, [data, *others.get((ku, lv_no), [])]))
                if note:
                    env.warn(note)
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
                return env.ok(with_state(next(iter(best.values()))[0]))
            if not out:
                raise KatasterError("invalid_input", "None of the files is a readable LV page or PDF.",
                                    details=env.varovania)
            return env.ok({"lv": sorted(out, key=lambda x: (x["ku_kod"], int(x["lv"]) if x["lv"].isdigit() else 0)),
                           "pocet_lv": len(out), "pocet_suborov": len(items)})
        except KatasterError as e:
            raise env.fail(e) from e
