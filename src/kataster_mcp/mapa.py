"""kataster_mapa: PNG / HTML / GeoJSON / KML / QGIS of parcels. Geometry only, never owners."""

import re
import time
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field
from shapely.ops import unary_union

from . import geo, ortofoto, qgis, render
from .cache import restrict
from .envelope import Envelope, KatasterError
from .skupina import MAX_PARCELS, ParcelRef

Format = Literal["png", "html", "geojson", "kml", "qgis"]


def _slug(text: str) -> str:
    s = re.sub(r"[^0-9A-Za-z]+", "-", text).strip("-")
    return s[:60] or "mapa"


def register(mcp, app) -> None:
    from .server import _with_ku, find_parcel

    @mcp.tool()
    async def kataster_mapa(
        parcely: Annotated[list[ParcelRef], Field(description=f"Parcels to draw (max {MAX_PARCELS}).")],
        format: Annotated[list[Format], Field(description="Output files: png (rendered map), html (interactive Leaflet map), geojson, kml, qgis (portable QGIS project ZIP).")] = ["png"],
        podklad: Annotated[Literal["orto", "kn", "orto+kn", "osm"], Field(description="Background: orto (ZBGIS orthophoto), kn (cadastral map), orto+kn, osm (OpenStreetMap).")] = "orto",
        popisky: Annotated[bool, Field(description="Label parcels with register and number.")] = True,
        out_dir: Annotated[str | None, Field(description="Directory for the files; default <data dir>/mapy.")] = None,
        nazov: Annotated[str | None, Field(description="Base file name; default derived from the parcels.")] = None,
        cyklus: Annotated[ortofoto.Cycle | None, Field(description=(
            "Historical orthophoto cycle for PNG/HTML with orto or orto+kn. Omit for current imagery. "
            "Boundaries are current."))] = None,
        qgis_vrstvy: Annotated[list[qgis.Theme] | None, Field(description=(
            "Optional QGIS layers: dmr (shaded relief), ochrana (protected areas)."))] = None,
    ) -> dict:
        """Draw parcels on a map and save files. Returns the file paths.

        PNG is rendered on the server (background from official WMS, outlines, labels, scale bar,
        attribution). HTML is an interactive Leaflet map with the same background embedded and, when the
        parcels lie apart, a sharp crop (vyrezy) per cluster of near parcels above it, so zooming in stays
        readable; each crop costs one request per background source (podklad_dotazy). With cyklus the background
        is the archived orthophoto of that cycle with its acquisition date per crop (one more request each).
        A QGIS ZIP contains the project, parcel GeoJSON and layer sources (map services load when opened).
        GeoJSON/KML contain only geometry and public attributes (no owners).
        """
        env = Envelope()
        try:
            if not parcely or len(parcely) > MAX_PARCELS:
                raise KatasterError("invalid_input", f"Give 1 to {MAX_PARCELS} parcels.")
            if cyklus and (podklad not in ("orto", "orto+kn") or not {"png", "html"}.intersection(format)):
                raise KatasterError("invalid_input", "A historical cycle needs background orto or orto+kn and format png or html.")
            if qgis_vrstvy and "qgis" not in format:
                raise KatasterError("invalid_input", "qgis_vrstvy needs format qgis.")
            if cyklus and "qgis" in format:
                raise KatasterError("invalid_input", "QGIS uses the current map services; export a historical cycle to PNG or HTML separately.")
            found = [_with_ku(await find_parcel(app, env, r.ku, r.cislo, r.register)) for r in parcely]
            shapes = [geo.parcel_shape(p["geometria"]) for p in found]
            frame = render.Frame(unary_union(shapes).bounds)
            directory = Path(out_dir).expanduser() if out_dir else app.data_dir / "mapy"
            directory.mkdir(parents=True, exist_ok=True)
            base = nazov or (found[0]["ku_kod"] + "_" + "_".join(f"{p['register']}{p['cislo']}" for p in found[:5]))
            base = f"{_slug(base)}_{time.strftime('%Y%m%d-%H%M%S')}"
            fmts = list(dict.fromkeys(format))
            files = {}
            bg = overview = None
            captions = []
            stats: dict = {}
            details: list = []
            crop_info: list = []

            async def background(area: render.Frame):
                if cyklus is None:
                    return await render.background(app.http, area, podklad, env, stats), None
                image, info = await ortofoto.background(app.http, area, cyklus, env, stats)
                if podklad == "orto+kn":
                    image = await render.add_kn(app.http, area, image, env, stats)
                return image, info

            if "png" in fmts or "html" in fmts:
                bg, overview = await background(frame)
            if "html" in fmts:
                crops = render.detail_frames(shapes, frame)
                if len(crops) > render.MAX_DETAILS:
                    env.warn(f"{len(crops)} clusters of parcels; sharp crops made only for the first "
                             f"{render.MAX_DETAILS}, the rest of the HTML map has the overview resolution.")
                for group, f in crops[:render.MAX_DETAILS]:
                    image, info = await background(f)
                    details.append((f, render.jpeg(image)))
                    names = [f"{found[i]['register']} {found[i]['cislo']}" for i in group]
                    crop = {"parcely": names, "mierka_m_na_px": round(f.metres_per_px, 3),
                            "rozmer_px": [f.width, f.height]}
                    if info:
                        crop["ortofoto"] = info.metadata()
                        captions.append((", ".join(names), info.dates))
                    crop_info.append(crop)
            title = ", ".join(f"{p['register']} {p['cislo']}" for p in found[:5]) + f" · {found[0].get('ku_nazov') or found[0]['ku_kod']}"
            for fmt in fmts:
                path = directory / f"{base}.{'zip' if fmt == 'qgis' else fmt}"
                if fmt == "png":
                    path.write_bytes(render.render_png(bg, frame, found, shapes, podklad, popisky, overview))
                elif fmt == "html":
                    path.write_text(render.html(found, frame, render.jpeg(bg), title, podklad, details, overview, captions),
                                    encoding="utf-8")
                elif fmt == "qgis":
                    path.write_bytes(qgis.bundle(found, frame, title, podklad, popisky, qgis_vrstvy or []))
                elif fmt == "geojson":
                    path.write_text(render.geojson(found), encoding="utf-8")
                elif fmt == "kml":
                    path.write_text(render.kml(found, shapes), encoding="utf-8")
                restrict(path, 0o644)
                files[fmt] = str(path)
            data = {
                "subory": files,
                "parcely": [f"{p['register']} {p['cislo']}" for p in found],
                "rozmer_px": [frame.width, frame.height],
                "mierka_m_na_px": round(frame.metres_per_px, 3),
                "vyrezy": crop_info,
                "podklad_dotazy": {"wms": stats.get("wms_dotazy", 0), "osm_dlazdice": stats.get("osm_dlazdice", 0)},
            }
            if overview:
                data["ortofoto"] = overview.metadata()
                data["podklad_dotazy"].update({k: stats[k] for k in ("archivne_vyrezy", "datum_dotazy")})
            return env.ok(data)
        except KatasterError as e:
            raise env.fail(e) from e
