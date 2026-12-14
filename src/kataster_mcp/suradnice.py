"""kataster_suradnice: convert a point between S-JTSK (EPSG:5514) and WGS84. Local computation, no network."""

from typing import Annotated

from pydantic import Field

from . import sjtsk
from .envelope import Envelope, KatasterError


def convert(a: float, b: float) -> dict:
    try:
        found = sjtsk.detect(a, b)
    except ValueError as e:
        raise KatasterError("invalid_input", str(e)) from e
    if found["system"] == "wgs84":
        lat, lon = found["lat"], found["lon"]
        east, north = sjtsk.from_wgs84(lat, lon)
    else:
        east, north = found["east"], found["north"]
        lat, lon = sjtsk.to_wgs84(east, north)
    out = {
        "vstup": found["system"],
        "wgs84": {"lat": round(lat, 7), "lon": round(lon, 7)},
        "sjtsk_epsg5514": {"x": round(east, 2), "y": round(north, 2)},
        "sjtsk_yx": {"y": round(-east, 2), "x": round(-north, 2)},
        "presnost_m": sjtsk.ACCURACY_M,
    }
    if found.get("poznamka"):
        out["poznamka"] = found["poznamka"]
    return out


def register(mcp, app) -> None:

    @mcp.tool()
    async def kataster_suradnice(
        a: Annotated[float, Field(description="First coordinate: WGS84 latitude, or S-JTSK (EPSG:5514 or Y).")],
        b: Annotated[float, Field(description="Second coordinate: WGS84 longitude, or S-JTSK (EPSG:5514 or X).")],
    ) -> dict:
        """Convert a point in Slovakia between WGS84 (lat, lon) and S-JTSK, detecting the input system.

        S-JTSK is accepted as EPSG:5514 (Krovak East North, both numbers negative, e.g. -401701, -1180154) or as
        the classic positive Y, X pair (e.g. 401701, 1180154), in either order; WGS84 as lat, lon (lon, lat is
        recognised too). Returns all three forms. Computed locally (Krovak + 7-parameter Helmert), accuracy about
        1 m: enough to find a parcel, not for surveying. Makes no network request.
        """
        env = Envelope()
        try:
            out = convert(a, b)
            env.warn("Local transformation without the JTSK03 grid: accuracy about 1 m, not for surveying.")
            return env.ok(out)
        except KatasterError as e:
            raise env.fail(e) from e
