"""kataster_oblast: parcels in an area (rectangle, polygon) or from a CSV list, without owners.

Caps are fixed in code (no switch): the envelope of the area at most MAX_AREA_KM2, at most MAX_PARCELS parcels
(C + E) per call, a CSV list at most MAX_CSV rows. The count is asked first (resultType=hits, one request per
register); over the cap nothing is downloaded. Pages of PAGE parcels in a stable order. Every request goes
through the shared pace; no parallel requests. Output: GeoJSON (for maps and QGIS) and CSV.
"""

import csv
import io
import math
import re
import time
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field
from shapely.geometry import box, shape

from . import render
from .cache import restrict, ts_iso
from .envelope import Envelope, KatasterError
from .licencie import licence
from .sources import wfs

MAX_AREA_KM2 = 4.0
MAX_PARCELS = 5000
MAX_CSV = 100
PAGE = 1000
CSV_FIELDS = ("register", "cislo", "ku_kod", "ku_nazov", "vymera_m2", "lat", "lon", "oznacenie", "platne_od",
              "zdroj", "licencia")
SOURCE_NAME = "ÚGKK INSPIRE WFS"


def area_km2(bounds: tuple[float, float, float, float]) -> float:
    minx, miny, maxx, maxy = bounds
    lat0 = (miny + maxy) / 2
    return (maxx - minx) * 111.32 * math.cos(math.radians(lat0)) * (maxy - miny) * 110.54


def read_csv_list(path: Path) -> list[tuple[str, str, str]]:
    """Rows 'ku;cislo[;register]' or with commas, an optional header. Returns (ku, cislo, register)."""
    text = path.read_text(encoding="utf-8-sig")
    first = next((ln for ln in text.splitlines() if ln.strip()), "")
    delimiter = max(";,\t", key=first.count)  # a parcel number never contains these
    rows = []
    for raw in csv.reader(io.StringIO(text), delimiter=delimiter):
        cells = [c.strip() for c in raw if c.strip()]
        if not cells:
            continue
        if len(cells) < 2 or (not rows and not re.search(r"\d", cells[1])):
            if rows or len(cells) >= 2:
                continue  # header
            raise KatasterError("invalid_input", f"CSV row needs k.ú. and parcel number: {raw}")
        reg = cells[2].upper() if len(cells) > 2 and cells[2].upper() in ("C", "E") else "auto"
        rows.append((cells[0], cells[1], reg))
    return rows


def _csv_text(parcels: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_FIELDS, extrasaction="ignore", delimiter=";")
    w.writeheader()
    for p in parcels:
        rp = p.get("referencny_bod") or {}
        w.writerow({**p, "lat": rp.get("lat"), "lon": rp.get("lon"), "zdroj": SOURCE_NAME,
                    "licencia": licence(wfs.SOURCE_ID)})
    return buf.getvalue()


def register(mcp, app) -> None:

    @mcp.tool()
    async def kataster_oblast(
        obdlznik: Annotated[list[float] | None, Field(description="Rectangle [min_lon, min_lat, max_lon, max_lat] (WGS84).")] = None,
        polygon: Annotated[dict | None, Field(description="GeoJSON Polygon or MultiPolygon (WGS84, lon/lat).")] = None,
        csv_subor: Annotated[str | None, Field(description=f"CSV file with rows 'k.ú.;parcel number[;C|E]' (max {MAX_CSV}).")] = None,
        registre: Annotated[list[Literal["C", "E"]] | None, Field(description="Registers to include; default both.")] = None,
        out_dir: Annotated[str | None, Field(description="Directory for the files; default <data dir>/oblasti.")] = None,
    ) -> dict:
        """Parcels (C and E) in an area or from a CSV list, with area, reference point and outline. No owners.

        Give one of: obdlznik, polygon (parcels intersecting it), csv_subor. Fixed caps: the envelope of the area at
        most 4 km² and at most 5 000 parcels per call; first the parcels are only counted, and over the cap nothing
        is downloaded (make the area smaller). A CSV list has at most 100 parcels, looked up one by one. Writes a
        GeoJSON (for kataster_mapa-like use and QGIS) and a CSV (semicolon); returns counts, total area and paths.
        """
        from .server import _with_ku, find_parcel  # late: server imports this module

        env = Envelope()
        try:
            if sum(x is not None for x in (obdlznik, polygon, csv_subor)) != 1:
                raise KatasterError("invalid_input", "Give exactly one of obdlznik, polygon or csv_subor.")
            regs = list(dict.fromkeys(registre or ["C", "E"]))
            if csv_subor is not None:
                rows = read_csv_list(Path(csv_subor).expanduser())
                if not rows:
                    raise KatasterError("invalid_input", "The CSV has no parcel rows.")
                if len(rows) > MAX_CSV:
                    raise KatasterError("invalid_input", f"{len(rows)} parcels in the CSV; at most {MAX_CSV} per call.")
                found = []
                for ku, cislo, reg in rows:
                    try:
                        found.append(_with_ku(await find_parcel(app, env, ku, cislo, reg)))
                    except KatasterError as e:
                        env.warn(f"{ku} {cislo}: {e.message}" + (
                            " A row of the CSV can say the register, not a point: ask for such a parcel with kataster_parcela."
                            if e.kind == "ambiguous" else ""))
                area_shape = None
                counts = {r: sum(p["register"] == r for p in found) for r in ("C", "E")}
            else:
                if obdlznik is not None:
                    if len(obdlznik) != 4 or not (obdlznik[0] < obdlznik[2] and obdlznik[1] < obdlznik[3]):
                        raise KatasterError("invalid_input", "obdlznik is [min_lon, min_lat, max_lon, max_lat].")
                    area_shape = box(*obdlznik)
                else:
                    try:
                        area_shape = shape(polygon)
                    except (KeyError, TypeError, ValueError, AttributeError) as e:
                        raise KatasterError("invalid_input", f"polygon is not a GeoJSON polygon: {e}") from e
                    if area_shape.geom_type not in ("Polygon", "MultiPolygon") or area_shape.is_empty:
                        raise KatasterError("invalid_input", "polygon must be a Polygon or MultiPolygon.")
                bounds = area_shape.bounds
                if not (47.6 <= bounds[1] and bounds[3] <= 49.7 and 16.7 <= bounds[0] and bounds[2] <= 22.7):
                    raise KatasterError("invalid_input", "The area must lie in Slovakia (lon, lat order).")
                km2 = area_km2(bounds)
                if km2 > MAX_AREA_KM2:
                    raise KatasterError("invalid_input", f"The envelope of the area is {km2:.2f} km²; at most "
                                                         f"{MAX_AREA_KM2:g} km² per call. Split it into smaller areas.")
                counts = {}
                for reg in regs:
                    counts[reg] = await wfs.count_bbox(app.http, bounds, reg)
                    env.source(wfs.SOURCE_ID, wfs.url_for(reg), oficialny=True, z_cache=False, cas=ts_iso(time.time()))
                total = sum(counts.values())
                if total > MAX_PARCELS:
                    return env.ok({"stiahnute": False, "pocet_v_obalke": counts, "obalka_km2": round(km2, 3),
                                   "rada": f"{total} parcels in the envelope, at most {MAX_PARCELS} per call: "
                                           "make the area smaller or split it."})
                found = []
                for reg in regs:
                    for start in range(0, counts[reg], PAGE):
                        found += await wfs.page_bbox(app.http, bounds, reg, start, PAGE)
                if obdlznik is None:
                    found = [p for p in found if shape(p["geometria"]).intersects(area_shape)]
                found = [_with_ku(p) for p in found]
                counts = {r: sum(p["register"] == r for p in found) for r in regs}
            directory = Path(out_dir).expanduser() if out_dir else app.data_dir / "oblasti"
            directory.mkdir(parents=True, exist_ok=True)
            base = f"oblast_{time.strftime('%Y%m%d-%H%M%S')}"
            files = {"geojson": directory / f"{base}.geojson", "csv": directory / f"{base}.csv"}
            meta = {"zdroje": env.zdroje, "poznamka": "Licencia MIT platí len pre kód servera, nie pre údaje."}
            files["geojson"].write_text(render.geojson(found, meta), encoding="utf-8")
            files["csv"].write_text(_csv_text(found), encoding="utf-8")
            for f in files.values():
                restrict(f, 0o644)
            out = {
                "stiahnute": True, "pocet": counts, "spolu": len(found),
                "vymera_spolu_m2": round(sum(p.get("vymera_m2") or 0 for p in found)),
                "subory": {k: str(v) for k, v in files.items()},
                "ku": sorted({f"{p['ku_kod']} {p.get('ku_nazov') or ''}".strip() for p in found}),
            }
            if area_shape is not None:
                out["obalka_km2"] = round(area_km2(area_shape.bounds), 3)
                if obdlznik is not None:
                    env.warn("Parcels touching the rectangle are included whole (also the part outside it).")
            return env.ok(out)
        except KatasterError as e:
            raise env.fail(e) from e
