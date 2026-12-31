"""kataster_skupina: a group of parcels — areas, mutual adjacency, nearest reference, neighbours."""

import unicodedata
import warnings
from itertools import combinations
from typing import Annotated, Literal

from pydantic import BaseModel, Field
from shapely.geometry import MultiLineString, Point
from shapely.ops import linemerge, unary_union

from . import geo
from .cache import DAY, ts_iso
from .envelope import Envelope, KatasterError
from .normalize import parcel_key
from .sources import wfs

MAX_PARCELS = 50
TOUCH_M = 0.3      # boundary tolerance for "shares a boundary"
# Below this it is only a corner touch. Two parcels that meet in one point still run within the tolerance of each other
# for TOUCH_M / sin(gap) on either side of the corner, so at least 2 * TOUCH_M; from a gap of 37 degrees on both sides it
# is more than this limit and the touch is listed.
MIN_SHARED_M = 1.0
MIN_ALONG_M = 3.0   # outlines that cross run side by side only from this length (an angle under about 12 degrees)
# The maps of registers C and E do not fit exactly: a common strip narrower than this (the widest circle inside it) is
# no overlap, unless it takes at least this share of the smaller parcel (a narrow parcel inside another one).
OVERLAP_WIDTH_M = 2.0
OVERLAP_SHARE = 0.5
MAX_PAIRS = 5  # overlapping pairs named in the warning; the rows of the parcels have all of them
MAX_LABEL = 40
MAX_NOTE = 500


with warnings.catch_warnings():
    # "register" shadows BaseModel.register (ABC helper); the field name is part of the public API.
    warnings.filterwarnings("ignore", message='Field name "register"')

    class ParcelRef(BaseModel):
        ku: Annotated[str, Field(description="Cadastral unit (k.ú.): name or 6-digit code.")]
        cislo: Annotated[str, Field(description="Parcel number, e.g. '503', 'E 503'.")]
        register: Literal["auto", "C", "E"] = "auto"
        lat: Annotated[float | None, Field(description="Only when more parcels have the number: latitude WGS84 of a point inside the one meant.")] = None
        lon: Annotated[float | None, Field(description="Longitude WGS84, together with lat.")] = None

    # Its own class: the map and other tools that take a ParcelRef must not get the label or the note.
    class GroupParcel(ParcelRef):
        register: Literal["auto", "C", "E"] = "auto"  # again: a subclass would inherit BaseModel.register as the default
        stitok: Annotated[str | None, Field(description=f"Optional short label to sum areas by, e.g. 'v jednaní' (max {MAX_LABEL} characters).")] = None
        poznamka: Annotated[str | None, Field(description=f"Optional free note, returned as given (max {MAX_NOTE} characters). No personal data of third parties.")] = None


def check_words(parcels: list[GroupParcel]) -> None:
    """Refuse a long label or note; the message must not repeat it, the MCP library logs error messages."""
    for i, r in enumerate(parcels, 1):
        for name, text, most in (("stitok", r.stitok, MAX_LABEL), ("poznamka", r.poznamka, MAX_NOTE)):
            if text is not None and len(text) > most:
                raise KatasterError("invalid_input", f"parcely, item {i}: {name} has {len(text)} characters, at most {most}.")


def words(r: GroupParcel) -> dict:
    return {k: v for k, v in (("stitok", r.stitok), ("poznamka", r.poznamka)) if v is not None}


def label_sums(parcels: list[GroupParcel], refs: list[str], area: dict[str, int]) -> list[dict]:
    """Count and area per label in the order of first use, parcels without any label last. refs says which parcel each
    entry is: a parcel entered again counts once under each of its labels. Spelling differences in letter case and
    spaces are one label (named as first written); diacritics make a different one."""
    names: dict[str, str] = {}
    members: dict[str, set[str]] = {}
    for r, ref in zip(parcels, refs, strict=True):
        name = " ".join((r.stitok or "").split())
        key = unicodedata.normalize("NFC", name).casefold()
        names.setdefault(key, name)
        members.setdefault(key, set()).add(ref)
    bare = members.pop("", set()).difference(*members.values())
    rows = [(names[key], found) for key, found in members.items()] + ([(None, bare)] if bare else [])
    return [{"stitok": name, "pocet_parciel": len(found), "vymera_m2": sum(area[ref] for ref in found)} for name, found in rows]


def _label(p: dict, point: bool = False) -> str:
    """Name of the parcel in the answer, one for each: with the reference point when others have the number too."""
    rp = p["referencny_bod"]
    return f"{p['ku_kod']} {p['register']} {p['cislo']}" + (f" ({rp['lat']:.7f}, {rp['lon']:.7f})" if point or p.get("kluc") else "")


def is_parcel(q: dict, p: dict, shape) -> bool:
    """q from a WFS box is the parcel p (its shape given): by the number, and by the point when others have the number too."""
    rp = q.get("referencny_bod")
    return q["oznacenie"] == p["oznacenie"] and (not p.get("kluc") or shape.intersects(Point(rp["lon"], rp["lat"])))


def _crosses(line, m) -> bool:
    """The line goes from the inside of the parcel to the outside, not only along its outline."""
    return line.intersects(m.buffer(-TOUCH_M / 2)) and not line.within(m.buffer(TOUCH_M / 2))


def _along_m(am, bm) -> float:
    """Length of the outline of a that runs next to the outline of b (metric shapes); a mere crossing does not count."""
    near = am.boundary.intersection(bm.boundary.buffer(TOUCH_M))
    lines = [g for g in getattr(near, "geoms", [near]) if g.length]
    joined = linemerge(lines) if len(lines) > 1 else MultiLineString(lines)  # one piece over the start of the ring
    return round(sum(g.length for g in getattr(joined, "geoms", [joined])
                     if g.length >= MIN_ALONG_M or not _crosses(g, bm)), 1)


def shared_boundary_m(a, b, lat0: float) -> float:
    """Metres of the outline of a that run along the outline of b; 0 when it is too short seen from either side.

    A parcel inside another one shares only the part where the outlines meet, none if they do not."""
    am, bm = geo.to_metric(a, lat0), geo.to_metric(b, lat0)
    return _along_m(am, bm) if _along_m(bm, am) >= MIN_SHARED_M else 0.0


def overlap_m2(a, b) -> float:
    """Common area of two parcels in S-JTSK; 0 for a touch or a mismatch of the maps."""
    common = a.intersection(b)
    if common.area >= OVERLAP_SHARE * min(a.area, b.area) or not common.buffer(-OVERLAP_WIDTH_M / 2).is_empty:
        return common.area
    return 0.0


def overlaps(shapes: dict) -> dict[tuple[str, str], int]:
    """(label, label) -> common area in whole m2 of the parcels that lie over each other."""
    found = {(a, b): overlap_m2(shapes[a], shapes[b]) for a, b in combinations(shapes, 2)}
    return {pair: max(1, round(m2)) for pair, m2 in found.items() if m2}


def register(mcp, app) -> None:
    from .server import _wfs_cached, find_parcel

    @mcp.tool()
    async def kataster_skupina(
        parcely: Annotated[list[GroupParcel], Field(description=f"Parcels of the group (max {MAX_PARCELS}).")],
        referencne: Annotated[list[ParcelRef] | None, Field(description="Reference parcels (e.g. own land); for each group parcel the nearest one and the distance.")] = None,
        susedia: Annotated[bool, Field(description="Also list neighbouring parcels from the WFS (same register) with shared boundary length.")] = False,
    ) -> dict:
        """Analyse a group of parcels from official geometry (no owners).

        Returns each parcel's area, the total, which group parcels share a boundary with each
        other (length in m), whether the group is one contiguous block, the nearest reference
        parcel with distance in m, and optionally all neighbouring parcels. A parcel given more than once is one
        parcel in the list and in every sum; its further entries are in opakovania and a warning names them.
        Parcels of registers C and E may lie over each other: then prekryva_sa_s names the other parcel and the common
        area, and plocha_zjednotenia_m2_odhad estimates the land really covered (from the geometry, not an official
        area), while spolu_vymera_m2 stays the sum of the official areas. With a less precise map a mismatch of the C
        and E maps can show up as an overlap too. hranici_s counts only the length where the two boundaries run next to
        each other: parcels that only lie over each other, or one inside another, are in prekryva_sa_s alone.

        A parcel may carry a label (stitok) and a note (poznamka). They come back unchanged with the parcel, and
        podla_stitkov sums the count and area per label (stitok null = parcels without one). The server stores
        neither: the list with labels is kept by the user or by you, so send it again with each call. Do not put
        personal data of third parties (names, contacts) into a label or a note.
        """
        env = Envelope()
        try:
            refs_in = referencne or []
            if not parcely:
                raise KatasterError("invalid_input", "Give at least one parcel.")
            if len(parcely) + len(refs_in) > MAX_PARCELS:
                raise KatasterError("invalid_input", f"At most {MAX_PARCELS} parcels (group + references) per call.")
            check_words(parcely)
            given = [await find_parcel(app, env, r.ku, r.cislo, r.register, r.lat, r.lon) for r in parcely]
            refs_given = [_label(p) for p in given]
            entries: dict[str, list[int]] = {}
            for i, lab in enumerate(refs_given):
                entries.setdefault(lab, []).append(i)
            group = [given[at[0]] for at in entries.values()]
            refs = [await find_parcel(app, env, r.ku, r.cislo, r.register, r.lat, r.lon) for r in refs_in]
            shapes = {_label(p): geo.parcel_shape(p["geometria"]) for p in group + refs}
            lat0 = group[0]["referencny_bod"]["lat"]
            in_m2 = {_label(p): geo.to_sjtsk(shapes[_label(p)]) for p in group}
            common = overlaps(in_m2)

            rows = []
            for p in group:
                lab = _label(p)
                s = shapes[lab]
                first, *again = entries[lab]
                row = {"parcela": lab, "vymera_m2": p["vymera_m2"], "hranici_s": []}
                row |= words(parcely[first])
                if again:
                    row["opakovania"] = [{"poradie": i + 1, **words(parcely[i])} for i in again]
                    env.warn(f"Parcel {lab} was given {len(again) + 1} times (items {', '.join(str(i + 1) for i in entries[lab])} "
                             "of parcely); it counts once.")
                for q in group:
                    ql = _label(q)
                    if ql != lab:
                        m = shared_boundary_m(s, shapes[ql], lat0)
                        if m >= MIN_SHARED_M:
                            row["hranici_s"].append({"parcela": ql, "spolocna_hranica_m": m})
                over = [{"parcela": b if a == lab else a, "plocha_m2_odhad": m2} for (a, b), m2 in common.items() if lab in (a, b)]
                if over:
                    row["prekryva_sa_s"] = over
                if refs:
                    sm = geo.to_metric(s, lat0)
                    best = min(refs, key=lambda r: sm.distance(geo.to_metric(shapes[_label(r)], lat0)))
                    row["najblizsia_referencna"] = {
                        "parcela": _label(best),
                        "vzdialenost_m": round(sm.distance(geo.to_metric(shapes[_label(best)], lat0)), 1),
                    }
                if susedia:
                    bounds = s.buffer(0.00002).bounds
                    key = f"nb|{parcel_key(p)}"
                    found = await _wfs_cached(app, env, key, p["register"],
                                              lambda b=bounds, reg=p["register"]: wfs.in_bbox(app.http, b, reg))
                    nb = []
                    names = [q["oznacenie"] for q in found]
                    for q in found:
                        if is_parcel(q, p, s):
                            continue
                        m = shared_boundary_m(s, geo.parcel_shape(q["geometria"]), lat0)
                        if m >= MIN_SHARED_M:
                            nb.append({"parcela": _label(q, names.count(q["oznacenie"]) > 1), "vymera_m2": q["vymera_m2"], "spolocna_hranica_m": m})
                    row["susedia"] = sorted(nb, key=lambda x: -x["spolocna_hranica_m"])
                rows.append(row)

            merged = unary_union([geo.to_metric(shapes[_label(p)], lat0).buffer(TOUCH_M) for p in group])
            blocks = len(merged.geoms) if hasattr(merged, "geoms") else 1
            area = {_label(p): p["vymera_m2"] for p in group}
            out = {"parcely": rows, "spolu_vymera_m2": sum(area.values()), "pocet_suvislych_celkov": blocks}
            if common:
                out["plocha_zjednotenia_m2_odhad"] = round(unary_union(list(in_m2.values())).area)
                pairs = [f"{a} and {b} (about {m2} m2)" for (a, b), m2 in common.items()]
                more = f" and {len(pairs) - MAX_PAIRS} more pair(s)" if len(pairs) > MAX_PAIRS else ""
                env.warn(f"Parcels of the group lie over each other: {'; '.join(pairs[:MAX_PAIRS])}{more}. The sums of official "
                         "areas count that land more than once; plocha_zjednotenia_m2_odhad is the land covered, an estimate "
                         "from the geometry, not an official area. Where the cadastral map is less precise, a mismatch "
                         "of the C and E maps can be reported as an overlap too.")
            if any((r.stitok or "").strip() for r in parcely):
                out["podla_stitkov"] = label_sums(parcely, refs_given, area)
                if sum(row["pocet_parciel"] for row in out["podla_stitkov"]) > len(group):
                    env.warn("A parcel with more than one label counts under each of them, so podla_stitkov adds up to more "
                             "than spolu_vymera_m2.")
            return env.ok(out)
        except KatasterError as e:
            raise env.fail(e) from e
