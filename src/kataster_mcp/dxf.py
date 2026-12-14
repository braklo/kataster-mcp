"""DXF R12 (ASCII) export of parcel outlines in S-JTSK (EPSG:5514), for CAD. No new dependency.

Coordinates come from the local S-JTSK transformation (sjtsk.py, about 1 m worst case; on test parcels
within 0.1 m of the WFS served in EPSG:5514). Geometry and parcel numbers only, never owners.
"""

from . import sjtsk


def _pairs(*items) -> list[str]:
    return [str(x) for kv in items for x in kv]


def _ring(coords, layer: str) -> list[str]:
    pts = [sjtsk.from_wgs84(lat, lon) for lon, lat in coords]
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    out = _pairs((0, "POLYLINE"), (8, layer), (66, 1), (10, "0.0"), (20, "0.0"), (30, "0.0"), (70, 1))
    for x, y in pts:
        out += _pairs((0, "VERTEX"), (8, layer), (10, f"{x:.3f}"), (20, f"{y:.3f}"), (30, "0.0"))
    return out + _pairs((0, "SEQEND"), (8, layer))


def _text(point, label: str, layer: str, height: float) -> list[str]:
    x, y = sjtsk.from_wgs84(point.y, point.x)
    return _pairs((0, "TEXT"), (8, layer), (10, f"{x:.3f}"), (20, f"{y:.3f}"), (30, "0.0"), (40, f"{height:.1f}"),
                  (1, label), (72, 1), (11, f"{x:.3f}"), (21, f"{y:.3f}"), (31, "0.0"))


def dxf(groups: list[tuple[str, list[tuple[str, object]]]], text_height: float = 1.5) -> str:
    """groups: [(layer, [(label, shapely polygon in lon/lat), ...]), ...] -> DXF text."""
    layers = [name for name, _ in groups] + [f"{name}_CISLA" for name, _ in groups]
    body = _pairs((0, "SECTION"), (2, "HEADER"), (9, "$ACADVER"), (1, "AC1009"), (0, "ENDSEC"),
                  (0, "SECTION"), (2, "TABLES"), (0, "TABLE"), (2, "LAYER"), (70, len(layers)))
    for i, name in enumerate(layers):
        body += _pairs((0, "LAYER"), (2, name), (70, 0), (62, 1 + i % 7), (6, "CONTINUOUS"))
    body += _pairs((0, "ENDTAB"), (0, "ENDSEC"), (0, "SECTION"), (2, "ENTITIES"))
    for layer, items in groups:
        for label, shape in items:
            for poly in getattr(shape, "geoms", [shape]):
                for ring in (poly.exterior, *poly.interiors):
                    body += _ring(ring.coords, layer)
            body += _text(shape.representative_point(), label, f"{layer}_CISLA", text_height)
    body += _pairs((0, "ENDSEC"), (0, "EOF"))
    return "\n".join(body) + "\n"
