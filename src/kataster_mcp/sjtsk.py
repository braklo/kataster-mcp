"""S-JTSK (EPSG:5514, Krovak East North) <-> WGS84 / ETRS89, computed locally.

Krovak projection on the Bessel 1841 ellipsoid (EPSG Guidance Note 7-2, method 9819), then a 7-parameter
Helmert transformation to WGS84 (position vector, the Slovak parameter set of EPSG:5239). Accuracy is about
1 m: good for finding a parcel, not for surveying (that needs the JTSK03 correction grid).
"""

import math

# Bessel 1841
A_BES = 6377397.155
F_BES = 1 / 299.1528128
# WGS84 (ETRS89 differs by centimetres here)
A_WGS = 6378137.0
F_WGS = 1 / 298.257223563
# Krovak parameters of EPSG:5514
LAT_C = math.radians(49.5)
LON_0 = math.radians(24 + 50 / 60)
ALPHA_C = math.radians(30 + 17 / 60 + 17.30311 / 3600)
LAT_P = math.radians(78.5)
K_P = 0.9999
# S-JTSK -> WGS84, position vector (m, arc seconds, ppm)
HELMERT = (485.021, 169.465, 483.839, 7.786342, 4.397554, 4.102655, 0.0)
ACCURACY_M = 1.0

_E2 = F_BES * (2 - F_BES)
_E = math.sqrt(_E2)
_A = A_BES * math.sqrt(1 - _E2) / (1 - _E2 * math.sin(LAT_C) ** 2)
_B = math.sqrt(1 + _E2 * math.cos(LAT_C) ** 4 / (1 - _E2))
_G0 = math.asin(math.sin(LAT_C) / _B)
_T0 = (math.tan(math.pi / 4 + _G0 / 2)
       * ((1 + _E * math.sin(LAT_C)) / (1 - _E * math.sin(LAT_C))) ** (_E * _B / 2)
       / math.tan(math.pi / 4 + LAT_C / 2) ** _B)
_N = math.sin(LAT_P)
_R0 = K_P * _A / math.tan(LAT_P)


def _krovak_forward(lat: float, lon: float) -> tuple[float, float]:
    """Bessel lat/lon (radians) -> EPSG:5514 easting, northing (both negative in Slovakia)."""
    es = _E * math.sin(lat)
    u = 2 * (math.atan(_T0 * math.tan(lat / 2 + math.pi / 4) ** _B / ((1 + es) / (1 - es)) ** (_E * _B / 2))
             - math.pi / 4)
    v = _B * (LON_0 - lon)
    t = math.asin(math.cos(ALPHA_C) * math.sin(u) + math.sin(ALPHA_C) * math.cos(u) * math.cos(v))
    d = math.asin(math.cos(u) * math.sin(v) / math.cos(t))
    theta = _N * d
    r = _R0 * math.tan(math.pi / 4 + LAT_P / 2) ** _N / math.tan(t / 2 + math.pi / 4) ** _N
    southing, westing = r * math.cos(theta), r * math.sin(theta)
    return -westing, -southing


def _krovak_inverse(east: float, north: float) -> tuple[float, float]:
    southing, westing = -north, -east
    r = math.hypot(southing, westing)
    theta = math.atan2(westing, southing)
    d = theta / _N
    t = 2 * (math.atan((_R0 / r) ** (1 / _N) * math.tan(math.pi / 4 + LAT_P / 2)) - math.pi / 4)
    u = math.asin(math.cos(ALPHA_C) * math.sin(t) - math.sin(ALPHA_C) * math.cos(t) * math.cos(d))
    v = math.asin(math.cos(t) * math.sin(d) / math.cos(u))
    lon = LON_0 - v / _B
    lat = u
    for _ in range(20):
        es = _E * math.sin(lat)
        nxt = 2 * (math.atan(_T0 ** (-1 / _B) * math.tan(u / 2 + math.pi / 4) ** (1 / _B)
                             * ((1 + es) / (1 - es)) ** (_E / 2)) - math.pi / 4)
        if abs(nxt - lat) < 1e-12:
            lat = nxt
            break
        lat = nxt
    return lat, lon


def _to_xyz(lat: float, lon: float, a: float, f: float) -> tuple[float, float, float]:
    e2 = f * (2 - f)
    n = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
    return (n * math.cos(lat) * math.cos(lon), n * math.cos(lat) * math.sin(lon), n * (1 - e2) * math.sin(lat))


def _from_xyz(x: float, y: float, z: float, a: float, f: float) -> tuple[float, float]:
    e2 = f * (2 - f)
    lon = math.atan2(y, x)
    p = math.hypot(x, y)
    lat = math.atan2(z, p * (1 - e2))
    for _ in range(10):
        n = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
        lat = math.atan2(z + e2 * n * math.sin(lat), p)
    return lat, lon


def _helmert(x: float, y: float, z: float, inverse: bool = False) -> tuple[float, float, float]:
    tx, ty, tz, rx, ry, rz, ds = HELMERT
    sign = -1 if inverse else 1
    rx, ry, rz = (math.radians(sign * r / 3600) for r in (rx, ry, rz))
    m = 1 + sign * ds * 1e-6
    if inverse:
        x, y, z = x - tx, y - ty, z - tz
        return (m * (x - rz * y + ry * z), m * (rz * x + y - rx * z), m * (-ry * x + rx * y + z))
    return (tx + m * (x - rz * y + ry * z), ty + m * (rz * x + y - rx * z), tz + m * (-ry * x + rx * y + z))


def to_wgs84(east: float, north: float) -> tuple[float, float]:
    """EPSG:5514 (negative easting, northing) -> WGS84 (lat, lon) in degrees."""
    lat, lon = _krovak_inverse(east, north)
    x, y, z = _helmert(*_to_xyz(lat, lon, A_BES, F_BES))
    lat, lon = _from_xyz(x, y, z, A_WGS, F_WGS)
    return math.degrees(lat), math.degrees(lon)


def from_wgs84(lat: float, lon: float) -> tuple[float, float]:
    """WGS84 (lat, lon) in degrees -> EPSG:5514 (easting, northing)."""
    x, y, z = _helmert(*_to_xyz(math.radians(lat), math.radians(lon), A_WGS, F_WGS), inverse=True)
    return _krovak_forward(*_from_xyz(x, y, z, A_BES, F_BES))


def in_slovakia_wgs(lat: float, lon: float) -> bool:
    return 47.6 <= lat <= 49.7 and 16.7 <= lon <= 22.7


def detect(a: float, b: float) -> dict:
    """Which system a pair of numbers is in. Returns {'system', 'east', 'north'} or {'system', 'lat', 'lon'};
    raises ValueError when it is neither. S-JTSK may come as EPSG:5514 (negative) or as the classic positive
    Y (westing), X (southing) pair, in either order."""
    if in_slovakia_wgs(a, b):
        return {"system": "wgs84", "lat": a, "lon": b}
    if in_slovakia_wgs(b, a):
        return {"system": "wgs84", "lat": b, "lon": a, "poznamka": "read as lon, lat"}
    small, big = sorted((abs(a), abs(b)))
    if 150_000 <= small <= 600_000 and 1_100_000 <= big <= 1_400_000:
        if (a < 0) != (b < 0):
            raise ValueError("S-JTSK coordinates must have the same sign (both negative EPSG:5514, or both positive Y, X).")
        return {"system": "sjtsk", "east": -small, "north": -big}
    raise ValueError("Not a point in Slovakia: give WGS84 lat, lon (e.g. 49.18, 19.31) or S-JTSK "
                     "(EPSG:5514 e.g. -401701, -1180154, or positive Y, X).")
