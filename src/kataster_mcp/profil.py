"""kataster_profil: terrain profile along a line from DMR 5.0 (ÚGKK INSPIRE WCS, 1 m grid).

One WCS request for the box of the line (shrunk with SCALEFACTOR when large) and one DMR WMS GetFeatureInfo at
the start point to align the WCS heights with the ZBGIS heights (the WCS is ~42.6 m higher, its vertical datum
is not stated). Both go through the shared pace like every other request.
"""

import math
from itertools import pairwise
import time
from typing import Annotated

import numpy as np
from pydantic import BaseModel, Field

from .cache import ts_iso
from .envelope import Envelope, KatasterError
from .sources import dmr, layers

MAX_LENGTH_M = 3000
MAX_VERTICES = 50
MAX_SAMPLES = 500


class Point(BaseModel):
    lat: float
    lon: float


def _metric(points: list[tuple[float, float]]) -> tuple[list[tuple[float, float]], float]:
    lat0 = sum(p[0] for p in points) / len(points)
    kx, ky = 111_320 * math.cos(math.radians(lat0)), 110_540
    return [(lon * kx, lat * ky) for lat, lon in points], lat0


def samples_along(points: list[tuple[float, float]], n: int) -> tuple[list[tuple[float, float, float]], float]:
    """n points evenly spaced along the polyline: (distance m, lat, lon), and the total length."""
    xy, _ = _metric(points)
    seg = [math.dist(a, b) for a, b in pairwise(xy)]
    total = sum(seg)
    out = []
    for i in range(n):
        d = total * i / (n - 1)
        acc = 0.0
        for k, s in enumerate(seg):
            if d <= acc + s or k == len(seg) - 1:
                t = 0.0 if s == 0 else min(1.0, (d - acc) / s)
                (la1, lo1), (la2, lo2) = points[k], points[k + 1]
                out.append((d, la1 + t * (la2 - la1), lo1 + t * (lo2 - lo1)))
                break
            acc += s
    return out, total


def summary(heights: list[float | None], dists: list[float]) -> dict:
    pairs = [(d, h) for d, h in zip(dists, heights) if h is not None]
    up = down = 0.0
    steepest = 0.0
    for (d1, h1), (d2, h2) in pairwise(pairs):
        dh = h2 - h1
        up, down = up + max(dh, 0), down + max(-dh, 0)
        if d2 - d1 >= 1:
            steepest = max(steepest, abs(dh) / (d2 - d1) * 100)
    hs = [h for _, h in pairs]
    return {"min_m": round(min(hs), 2), "max_m": round(max(hs), 2), "stupanie_m": round(up, 1),
            "klesanie_m": round(down, 1), "max_sklon_medzi_vzorkami_pct": round(steepest, 1)} if hs else {}


def register(mcp, app) -> None:

    @mcp.tool()
    async def kataster_profil(
        body: Annotated[list[Point], Field(description=f"The line: 2 to {MAX_VERTICES} points (lat, lon, WGS84), "
                                                       f"at most {MAX_LENGTH_M} m long in total.")],
        vzorky: Annotated[int, Field(description=f"Number of samples along the line (2 to {MAX_SAMPLES}).")] = 100,
    ) -> dict:
        """Terrain height profile along a line from DMR 5.0 (ÚGKK, 1 m grid, ground without vegetation and buildings).

        Returns samples (distance from the start, lat, lon, height above sea level), min/max, total ascent and
        descent and the steepest slope between neighbouring samples. Two requests (WCS grid of the line's box,
        one DMR point query to align heights). A long diagonal line has a large box: the grid is then shrunk
        and the result is coarser (zmensene). Not for engineering design.
        """
        env = Envelope()
        try:
            if not 2 <= len(body) <= MAX_VERTICES:
                raise KatasterError("invalid_input", f"Give 2 to {MAX_VERTICES} points.")
            if not 2 <= vzorky <= MAX_SAMPLES:
                raise KatasterError("invalid_input", f"vzorky must be 2 to {MAX_SAMPLES}.")
            pts = [(p.lat, p.lon) for p in body]
            if not all(47.6 <= la <= 49.7 and 16.7 <= lo <= 22.7 for la, lo in pts):
                raise KatasterError("invalid_input", "All points must lie in Slovakia (lat, lon in WGS84).")
            line, total = samples_along(pts, vzorky)
            if total > MAX_LENGTH_M:
                raise KatasterError("invalid_input", f"The line is {total:.0f} m long; at most {MAX_LENGTH_M} m.")
            if total < 1:
                raise KatasterError("invalid_input", "The points are (almost) the same; give a line.")
            lats, lons = [p[0] for p in pts], [p[1] for p in pts]
            bounds = (min(lons), min(lats), max(lons), max(lats))
            scale = dmr.scale_for(bounds)
            resp = await app.http.get(dmr.URL, dmr.coverage_params(bounds, scale))
            env.source(dmr.SOURCE, dmr.URL, oficialny=True, z_cache=False, cas=ts_iso(time.time()))
            try:
                a, grid = dmr.read_geotiff(resp.content)
            except ValueError as e:
                raise KatasterError("parser_drift", f"DMR WCS answer changed: {e}") from e
            raw = [dmr.value_at(a, grid, la, lo) for _, la, lo in line]
            offset = None
            start = next((h for h in raw if h is not None), None)
            if raw[0] is not None:
                try:
                    ref = (await layers.elevation(app.http, layers.Target(lat=pts[0][0], lon=pts[0][1])))
                    env.source("zbgis_dmr", layers.DMR_URL, oficialny=True, z_cache=False, cas=ts_iso(time.time()))
                    if ref["nadmorska_vyska_m"] is not None:
                        offset = raw[0] - ref["nadmorska_vyska_m"]
                except KatasterError as e:
                    env.warn(f"Height alignment point query failed ({e.kind}); heights are given relative to the start.")
            dists = [d for d, _, _ in line]
            if offset is not None:
                heights = [None if h is None else round(h - offset, 2) for h in raw]
                key = "vyska_m"
            else:
                heights = [None if h is None or start is None else round(h - start, 2) for h in raw]
                key = "prevysenie_od_zaciatku_m"
            out = {
                "dlzka_m": round(total, 1),
                "vzorky": [{"d_m": round(d, 1), "lat": round(la, 7), "lon": round(lo, 7), key: h}
                           for (d, la, lo), h in zip(line, heights)],
                **summary(heights, dists),
                "krok_m": round(total / (vzorky - 1), 2),
                "model": "DMR 5.0 (ÚGKK), 1 m, terén bez vegetácie a budov",
            }
            if scale is not None:
                out["zmensene"] = f"large box: grid shrunk by SCALEFACTOR {scale}"
            missing = sum(h is None for h in heights)
            if missing:
                env.warn(f"{missing} samples have no height (outside the grid or no data).")
            if not np.isfinite(a).any():
                raise KatasterError("unavailable", "The DMR grid for the line has no data.")
            return env.ok(out)
        except KatasterError as e:
            raise env.fail(e) from e
