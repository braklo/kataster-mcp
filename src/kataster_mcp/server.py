"""MCP server entry point.

`create_server(policy, extra_tools)` is the extension point for extra tools.
The public entry point `main()` always uses PUBLIC_POLICY.
"""

import json
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import Field
from shapely.geometry import Point

from . import __version__, geo, ku as ku_mod
from .cache import DAY, PERSONAL_TTL, Cache, Quota, configured_data_dir, default_data_dir, default_limits_dir, parser_version, protection, purge_files, today, ts_iso
from .envelope import Envelope, KatasterError
from .http import BLOCK_PAUSE_S, BLOCK_SOURCE, Http
from .pacing import Pacer
from .normalize import parcel_number
from .policy import ESKN_HOST, PUBLIC_POLICY, Policy
from .sources import wfs
from . import adresa, lv, mapa, oblast, osoba, owners, priloha, profil, prompty, skupina, sprava, suradnice, vrstvy

INSTRUCTIONS = """\
Slovak land registry (kataster nehnuteľností SR). Look up a cadastral unit (k.ú., katastrálne územie)
with kataster_ku, then a parcel (parcela, register C or E) with kataster_parcela.
Every answer carries its sources (zdroje) with time and whether it came from the local cache.
Data are informative, not an official extract (výpis z LV).
Where the server cannot go itself (CAPTCHA, official search by person, eID) an answer or error carries
'navod': steps for the user; walk the user through them one at a time."""

GEOMETRY_TTL = 30 * DAY
NEGATIVE_TTL = 1 * DAY

# Rough bounding box of Slovakia, to catch swapped lat/lon.
SK_LAT = (47.6, 49.7)
SK_LON = (16.8, 22.6)


@dataclass
class App:
    policy: Policy
    http: Http
    cache: Cache
    osoby: Cache
    quota: Quota
    data_dir: Path
    limits_dir: Path


ExtraTool = Callable[[MCPServer, App], None]


def create_server(policy: Policy = PUBLIC_POLICY, extra_tools: Iterable[ExtraTool] = (),
                  *, data_dir: Path | None = None, limits_dir: Path | None = None,
                  http: Http | None = None) -> MCPServer:
    """data_dir: cache, imports, snapshots (movable). limits_dir: quota, pause and block state, by default the fixed
    per-user directory that no environment variable changes; only code (tests) passes another one."""
    data_dir = data_dir or default_data_dir()
    limits_dir = limits_dir or default_limits_dir()
    osoby = Cache(data_dir / "osoby.sqlite", private=True, max_age_s=PERSONAL_TTL)
    purge_files(data_dir / "snapshots", PERSONAL_TTL)
    state = Cache(limits_dir / "stav.sqlite", private=True)
    quota = Quota(state.db)
    quota.merge_today(data_dir / "osoby.sqlite")  # the quota used to live there: today's count carries over
    app = App(
        policy=policy,
        http=http or Http(policy),
        cache=Cache(data_dir / "cache.sqlite", private=False),
        osoby=osoby,
        quota=quota,
        data_dir=data_dir,
        limits_dir=limits_dir,
    )
    _carry_block(app.cache, state)
    app.http.blocks = state
    app.http.pacer = Pacer(limits_dir / "tempo")  # always, also behind an extension's own Http
    mcp = MCPServer("kataster", instructions=INSTRUCTIONS, version=__version__)
    _register_core(mcp, app)
    for register in extra_tools:
        register(mcp, app)
    mcp.app_state = app  # for tests and extensions
    return mcp


WFS_VER = parser_version(*wfs.PARSERS)


def _strip(parcel: dict, with_geometry: bool) -> dict:
    out = dict(parcel)
    out.pop("kluc", None)
    if not with_geometry:
        out.pop("geometria", None)
    return out


async def _wfs_cached(app: App, env: Envelope, key: str, register: str, fetch) -> list[dict]:
    hit = app.cache.get(wfs.SOURCE_ID, WFS_VER, key, None)
    if hit is not None:
        data, ts = hit
        ttl = GEOMETRY_TTL if data else NEGATIVE_TTL
        if ts + ttl > time.time():
            env.source(wfs.SOURCE_ID, wfs.url_for(register), oficialny=True, z_cache=True, cas=ts_iso(ts))
            return data
    data = await fetch()
    ts = app.cache.put(wfs.SOURCE_ID, WFS_VER, key, data)
    env.source(wfs.SOURCE_ID, wfs.url_for(register), oficialny=True, z_cache=False, cas=ts_iso(ts))
    return data


def check_point(lat: float | None, lon: float | None) -> bool:
    """True for a point, False when none is given; half a point and one outside Slovakia are refused."""
    if lat is None and lon is None:
        return False
    if lat is None or lon is None:
        raise KatasterError("invalid_input", "A point needs both lat and lon.")
    if not (SK_LAT[0] <= lat <= SK_LAT[1] and SK_LON[0] <= lon <= SK_LON[1]):
        raise KatasterError("invalid_input", f"Point {lat}, {lon} is outside Slovakia (lat/lon swapped?).")
    return True


def _not_one(unit: dict, number: str, found: list[dict], inside: list[dict] | None) -> KatasterError:
    """Why the number (and the point, then `inside` are the parcels it lies in) does not say one parcel; lists them all."""
    def counts(rows: list[dict]) -> dict[str, int]:
        return {r: n for r in ("C", "E") if (n := sum(p["register"] == r for p in rows))}

    where = f"in k.ú. {unit['nazov']} ({unit['kod']})"
    per_register = counts(found)
    listed = "The list with the area and a point inside each (referencny_bod) is in detail."
    if inside == []:
        what = f"parcel {found[0]['register']} {number}" if len(found) == 1 else f"any of the {len(found)} parcels with the number {number}"
        return KatasterError("not_found", f"The point does not lie in {what} {where}; nothing was chosen instead. {listed}",
                             coverage="INSPIRE WFS geometry", details=[_with_ku(_strip(p, False)) for p in found])
    here = counts(inside or [])
    if any(n > 1 for n in here.values()):
        text = f"The point lies on the common boundary of parcels with the number {number} {where}; give a point further inside the one meant."
    elif here or max(per_register.values()) == 1:
        text = f"Parcel {number} exists in both registers C and E{' at this point' if here else ''}; say which one (register)."
    else:
        many = " and ".join(f"{n} parcel{'s' if n > 1 else ''} of register {r}" for r, n in per_register.items())
        text = (f"The number {number} belongs to {many} {where}; "
                + ("say the register, and where it has more of them " if len(per_register) > 1 else "")
                + "give also lat and lon of a point inside the one meant.")
    return KatasterError("ambiguous", f"{text} {listed}", details=[_with_ku(_strip(p, False)) for p in inside or found])


async def find_parcel(app: App, env: Envelope, ku: str, cislo: str, register: str,
                      lat: float | None = None, lon: float | None = None) -> dict:
    """Resolve ku + parcel number to exactly one WFS parcel (with geometry), or raise.

    A number can belong to more parcels of one register; lat + lon then say which: the one the point lies in, never the
    nearest one. Such a parcel carries `kluc` (see parcel_key) and `pocet_s_rovnakym_cislom`."""
    point = Point(lon, lat) if check_point(lat, lon) else None
    unit = ku_mod.resolve(ku)
    reg, number = parcel_number(cislo, register)
    regs = ["C", "E"] if reg == "auto" else [reg]
    found = []
    for r in regs:
        key = f"no|{unit['kod']}|{r}|{number}"
        found += await _wfs_cached(app, env, key, r, lambda r=r: wfs.by_number(app.http, unit["kod"], number, r))
    if not found:
        raise KatasterError(
            "not_found", f"Parcel {number} not found in k.ú. {unit['nazov']} ({unit['kod']}).",
            coverage=f"INSPIRE WFS, registers {', '.join(regs)}",
        )
    inside = [p for p in found if geo.parcel_shape(p["geometria"]).intersects(point)] if point else None
    chosen = found if inside is None else inside
    if len(chosen) != 1:
        raise _not_one(unit, number, found, inside)
    parcel = chosen[0]
    same = sum(p["register"] == parcel["register"] for p in found)
    if same > 1:
        rp = parcel["referencny_bod"]
        ref, reg = parcel["oznacenie"].rsplit(".", 1)
        parcel = {**parcel, "kluc": f"{ref}@{rp['lat']:.7f},{rp['lon']:.7f}.{reg}", "pocet_s_rovnakym_cislom": same}
        env.warn(f"The number {reg} {number} belongs to {same} parcels in k.ú. {unit['nazov']} ({unit['kod']}); the answer is about "
                 f"the one with {parcel['vymera_m2']} m² at {rp['lat']:.7f}, {rp['lon']:.7f}.")
    return parcel


def _register_core(mcp: MCPServer, app: App) -> None:
    owners.register(mcp, app)
    vrstvy.register(mcp, app)
    skupina.register(mcp, app)
    mapa.register(mcp, app)
    lv.register(mcp, app)
    osoba.register(mcp, app)
    priloha.register(mcp, app)
    suradnice.register(mcp, app)
    adresa.register(mcp, app)
    oblast.register(mcp, app)
    sprava.register(mcp, app)
    profil.register(mcp, app)
    prompty.register(mcp, app)

    @mcp.tool()
    async def kataster_ku(
        query: Annotated[str, Field(description="Name of the cadastral unit (k.ú.), diacritics optional, or its 6-digit code.")],
    ) -> dict:
        """Find a cadastral unit (katastrálne územie, k.ú.) by name or code.

        Returns [{kod, nazov, obec, obec_kod, okres, lat, lon}]; lat/lon is a point inside the unit.
        Municipality (obec) and district (okres) tell apart units with the same name (128 names repeat).
        Works offline from a bundled list.
        """
        env = Envelope()
        try:
            hits = ku_mod.search(query)
            t = ku_mod.table()
            env.source("ugkk_inspire_wfs_ku", t["zdroj"], oficialny=True, z_cache=True, cas=t["stiahnute"])
            if not hits:
                raise KatasterError("not_found", f"No cadastral unit matches '{query}'.",
                                    coverage=f"bundled list of {t['pocet']} k.ú.")
            if len(hits) > ku_mod.MAX_RESULTS:
                env.warn(f"{len(hits)} matches, showing first {ku_mod.MAX_RESULTS}; refine the query.")
            return env.ok(hits[: ku_mod.MAX_RESULTS])
        except KatasterError as e:
            raise env.fail(e) from e

    @mcp.tool()
    async def kataster_parcela(
        ku: Annotated[str | None, Field(description="Cadastral unit (k.ú.): name or 6-digit code.")] = None,
        cislo: Annotated[str | None, Field(description="Parcel number, e.g. '503', '660/66', 'E 503'.")] = None,
        register: Annotated[Literal["auto", "C", "E"], Field(description="Register: C (parcely registra C, current plots) or E (registra E, original ownership plots). 'auto' tries both.")] = "auto",
        lat: Annotated[float | None, Field(description="Latitude WGS84. Without ku+cislo: every parcel at the point. With them: a point inside the parcel meant, when more parcels have the number.")] = None,
        lon: Annotated[float | None, Field(description="Longitude WGS84, together with lat.")] = None,
        geometria: Annotated[bool, Field(description="Include the GeoJSON polygon.")] = False,
    ) -> dict:
        """Parcel (parcela) geometry from the official INSPIRE WFS of ÚGKK SR.

        Give either ku + cislo, or lat + lon (returns every C and E parcel at that point). A number can belong to more
        parcels of one register: then the error lists them, show the user the areas and points, let them choose, and
        repeat the call with ku + cislo + lat + lon of a point inside the chosen one (never choose for them). The same
        lat + lon then go with ku + cislo to the other tools. pocet_s_rovnakym_cislom is there only for such a number.
        Returns register, number, area in m² (výmera), reference point (referencny_bod, a point
        guaranteed inside the parcel), bbox and optionally the polygon. No owners here.
        """
        env = Envelope()
        try:
            if check_point(lat, lon) and not ku and not cislo:
                regs = ["C", "E"] if register == "auto" else [register]
                found = []
                for reg in regs:
                    key = f"pt|{reg}|{lat:.7f}|{lon:.7f}"
                    found += await _wfs_cached(app, env, key, reg, lambda reg=reg: wfs.at_point(app.http, lat, lon, reg))
                if not found:
                    raise KatasterError("not_found", "No parcel at this point.",
                                        coverage=f"INSPIRE WFS, registers {', '.join(regs)}")
                return env.ok([_with_ku(_strip(p, geometria)) for p in found])

            if not ku or not cislo:
                raise KatasterError("invalid_input", "Give ku + cislo, or lat + lon, or all four.")
            parcel = await find_parcel(app, env, ku, cislo, register, lat, lon)
            return env.ok(_with_ku(_strip(parcel, geometria)))
        except KatasterError as e:
            raise env.fail(e) from e

    @mcp.tool()
    async def kataster_status() -> dict:
        """Server status: access policy, today's owners quota, cache contents and parser versions."""
        env = Envelope()
        t = ku_mod.table()
        used = app.quota.used()
        return env.ok({
            "verzia": __version__,
            "politika": asdict(app.policy),
            "kvota_vlastnici": {"den": today(), "pouzite": used, "limit": app.policy.owners_daily_hard,
                                "zostava": max(0, app.policy.owners_daily_hard - used)},
            "cache": app.cache.stats(),
            "ciselnik_ku": {"pocet": t["pocet"], "stiahnute": t["stiahnute"]},
            "verzie_parserov": {wfs.SOURCE_ID: WFS_VER, **owners.parser_versions(), **vrstvy.VERSIONS},
            "data_dir": str(app.data_dir.resolve()),
            "limity_dir": str(app.limits_dir.resolve()),
            "platforma": sys.platform,
            "ochrana_suborov": protection(),
        })


def _carry_block(old: Cache, state: Cache) -> None:
    """A portal block remembered in the data directory (before the fixed limits directory) still holds."""
    hit = old.get(BLOCK_SOURCE, "1", ESKN_HOST, BLOCK_PAUSE_S)
    now = state.get(BLOCK_SOURCE, "1", ESKN_HOST, BLOCK_PAUSE_S)
    if hit is not None and (now is None or now[1] < hit[1]):  # the later block lasts longer
        data, ts = hit
        state.db.execute("INSERT OR REPLACE INTO cache VALUES (?, ?, ?, ?, ?)",
                         (BLOCK_SOURCE, "1", ESKN_HOST, ts, json.dumps(data, ensure_ascii=False)))
        state.db.commit()


def _with_ku(p: dict) -> dict:
    unit = ku_mod.table()["_by_code"].get(p["ku_kod"])
    return {**p, "ku_nazov": unit["nazov"] if unit else None}


def main(argv: list[str] | None = None) -> None:
    """stdio by default; --http serves Streamable HTTP with a Bearer token (file or environment, never argv)."""
    import argparse

    from . import transport

    ap = argparse.ArgumentParser(prog="kataster-mcp", description="MCP server for the Slovak land registry.")
    ap.add_argument("--http", action="store_true", help="Serve Streamable HTTP instead of stdio (needs a token).")
    ap.add_argument("--host", default=transport.DEFAULT_HOST, help="Address to listen on (default 127.0.0.1).")
    ap.add_argument("--port", type=int, default=transport.DEFAULT_PORT, help="Port (default 8765).")
    ap.add_argument("--token-file", type=Path, default=None,
                    help=f"File with the token, mode 600; otherwise the {transport.TOKEN_ENV} variable.")
    ap.add_argument("--version", action="version", version=__version__)
    args = ap.parse_args(argv)
    if not args.http:
        if args.token_file or args.host != transport.DEFAULT_HOST or args.port != transport.DEFAULT_PORT:
            ap.error("--host, --port and --token-file need --http")
        create_server(PUBLIC_POLICY, data_dir=configured_data_dir()).run()
        return
    try:
        token = transport.load_token(args.token_file)  # before anything starts: no token, no server
    except transport.TokenError as e:
        ap.exit(2, f"kataster-mcp: {e}\n")
    transport.serve(create_server(PUBLIC_POLICY, data_dir=configured_data_dir()), token, args.host, args.port)


if __name__ == "__main__":
    main()
