"""kataster_vrstvy: soil, land value, LPIS, land user, floods, nature protection, elevation."""

from typing import Annotated, Literal

from pydantic import Field

from . import geo
from .cache import DAY, parser_version, ts_iso
from .envelope import Envelope, KatasterError
from .normalize import parcel_key
from .sources import layers as L

LayerName = Literal["bpej", "hodnota", "lpis", "uzivatel", "zaplavy", "ochrana", "vyska", "zastavane_uzemie", "tarchy",
                    "pozemkove_upravy", "sklon", "les", "siete", "upn", "voda", "geologia", "pamiatky",
                    "obvykle_najomne"]
ALL = list(L.LAYERS)
VERSIONS = {name: parser_version(*spec.parsers) for name, spec in L.LAYERS.items()}


def register(mcp, app) -> None:
    from .server import _with_ku, check_point, find_parcel

    @mcp.tool()
    async def kataster_vrstvy(
        ku: Annotated[str | None, Field(description="Cadastral unit (k.ú.): name or 6-digit code.")] = None,
        cislo: Annotated[str | None, Field(description="Parcel number, e.g. '503', 'E 503'.")] = None,
        register: Annotated[Literal["auto", "C", "E"], Field(description="Register C or E; 'auto' fails if the number exists in both.")] = "auto",
        lat: Annotated[float | None, Field(description="Latitude WGS84. Without ku+cislo: layers at the point. With them: a point inside the parcel meant, when more parcels have the number.")] = None,
        lon: Annotated[float | None, Field(description="Longitude WGS84, together with lat.")] = None,
        vrstvy: Annotated[list[LayerName] | None, Field(description="Layers to return; default all.")] = None,
    ) -> dict:
        """Thematic layers for a parcel (whole polygon, with area shares) or a point.

        - bpej: soil-ecological units (BPEJ) with quality group (skupina kvality), points, protected soil,
          levies for taking farmland (odvod za záber) — VÚPOP
        - hodnota: official land value €/m² for land consolidation (vyhl. 38/2005), not a market price, and for a parcel
          the lowest yearly rent by law (3 % of the value; only farmland leased for farming by a business) — VÚPOP
        - lpis: farm blocks (diel pôdneho bloku, LPIS) and land use — VÚPOP
        - uzivatel: who farms the land per subsidy applications (name, IČO, year) — NLC
        - zaplavy: flood hazard extent Q10/Q100/Q1000 and depth class — SVP
        - ochrana: Natura 2000 (CHVÚ, ÚEV), protected areas and degree of protection — ŠOP SR
        - vyska: elevation at the reference point (DMR 5.0) — ÚGKK
        - zastavane_uzemie: parcel inside or outside the built-up area of the municipality — cadastral map
          WMS of ÚGKK (register C, official) or ESKN identify (register E, unofficial)
        - tarchy: whether a drawn encumbrance (ťarcha) line crosses the parcel, with internal ids; an unofficial
          estimate from the rendered cadastral map, parcels only (not points); content only in the LV (kataster_lv)
        - pozemkove_upravy: land consolidation projects (in progress / finished, complex / simple) in the parcel's
          cadastral unit, with years and project area — MPRV SR open data; parcels only; says nothing about
          whether the parcel lies inside the project boundary
        - obvykle_najomne: usual rent of farmland in the parcel's cadastral unit, €/ha a year (last published year, for
          leases to farming businesses), and the same for the area of the parcel — MPRV SR open data; parcels only;
          one average for the whole unit, not for the parcel or its kind of land. `vypocitane` true: no reported rent
          but a calculation by the decree, say so to the user
        - les: forest management units (JPRL: compartment, stand group, forest category hospodársky / ochranný /
          osobitného určenia, forest unit, management plan validity) and forest types, with area shares — NLC;
          no forest owner or manager
        - siete: access and line objects — nearest ZBGIS road (type, surface, distance; adjacent if <= 3 m) and
          roads, railways and power lines (voltage) crossing the parcel or within 50 m (motorways and expressways
          within 100 m), with distance and length
          on the parcel — ZBGIS of GKÚ; parcels only. Approximate protection zones (ochranné pásma) with the
          law, width and area on the parcel: power lines by voltage, state roads and motorways by class (they hold
          only outside the built-up area); railways not computed. `susedia`: neighbouring parcels C used as a road
          (land-use code 22) with the common boundary in m, from one unofficial ESKN identify over the parcel's
          envelope (it also gives the built-up area) and INSPIRE WFS geometry; register E neighbours have no code
        - sklon: terrain slope of the parcel (mean, max, 95th percentile in % and degrees), prevailing exposure
          (S, SV, V, JV, J, JZ, Z, SZ = N, NE, E, SE, S, SW, W, NW, or rovina = flat), min/max height and
          difference — DMR 5.0 1 m grid of ÚGKK (INSPIRE WCS); parcels only
        - upn: land-use plan (územný plán): municipality, number of planning documents (ÚPD) with links to their
          registration sheets (ÚÚPV, all of Slovakia), and functional areas with regulations and area shares where a
          source with a stated licence has them: ÚÚPV digital municipal plans (CC BY-NC 4.0), Bratislava region
          (BSK) and Banská Bystrica region (BBSK) regional plans (CC BY 4.0); approximate, binding is the approved plan
        - voda: protected water management areas (CHVO, NV 527/2023; VÚVH WFS, CC BY 4.0) with area shares;
          protection zones of drinking water sources are not public: always 'nezistene' with a guide (district
          office, water company); EGMS ground motion only as a guide with a link (no download)
        - geologia: ŠGÚDŠ registers: slope deformations (landslides; type, activity, share of the parcel), radon
          risk class, mineral deposits with mining areas (DP) and protected deposit areas (CHLÚ), old mine works;
          copyright ŠGÚDŠ; a register, not a geological survey of the plot
        - pamiatky: monument reserves (pamiatková rezervácia) and zones (pamiatková zóna), UNESCO world heritage sites
          and their protection zones, with area shares: data of the Monuments Board (PÚ SR) in the state copy on
          Geocloud, date of the data not stated. An empty `uzemia` only means no overlap with these four layers at
          the time of the query: never report the parcel as not protected or not a monument. Protection zones of
          monuments, reserves and zones, single monuments and archaeological sites are always 'nezistene' with a guide
        A failing layer does not fail the others; it carries its own `chyba`.
        """
        env = Envelope()
        try:
            names = list(dict.fromkeys(vrstvy or ALL))
            if check_point(lat, lon) and not ku and not cislo:
                if not vrstvy:
                    names = [n for n in names if not L.LAYERS[n].parcel_only]
                target = L.Target(lat=lat, lon=lon)
                key_base = f"pt|{lat:.7f}|{lon:.7f}"
                ciel = {"bod": {"lat": lat, "lon": lon}}
            elif ku and cislo:
                parcel = await find_parcel(app, env, ku, cislo, register, lat, lon)
                rp = parcel["referencny_bod"]
                target = L.Target(lat=rp["lat"], lon=rp["lon"], geom=geo.parcel_shape(parcel["geometria"]),
                                  vymera_m2=parcel["vymera_m2"], register=parcel["register"], cislo=parcel["cislo"],
                                  ku_kod=parcel["ku_kod"], kluc=parcel.get("kluc"))
                key_base = parcel_key(parcel)
                p = _with_ku(parcel)
                ciel = {"parcela": {k: p[k] for k in ("register", "cislo", "ku_kod", "ku_nazov", "vymera_m2")},
                        "referencny_bod": rp}
            else:
                raise KatasterError("invalid_input", "Give ku + cislo, or lat + lon, or all four.")

            out = {}
            for name in names:
                spec = L.LAYERS[name]
                source_id, url, oficialny = spec.source(target)
                store = app.osoby if spec.personal else app.cache
                key = f"{name}|{key_base}"
                hit = store.get(source_id, VERSIONS[name], key, spec.ttl_days * DAY)
                if hit is not None:
                    out[name], ts = hit
                    env.source(source_id, url, oficialny=oficialny, z_cache=True, cas=ts_iso(ts), autor=spec.autor)
                else:
                    try:
                        if spec.needs_store:
                            data = await spec.fetch(app.http, target, store=app.cache)
                        else:
                            data = await spec.fetch(app.http, target)
                    except KatasterError as e:
                        out[name] = {"chyba": {"typ": e.kind, "sprava": e.message}}
                        env.warn(f"Layer {name} failed: {e.message}")
                        continue
                    ts = store.put(source_id, VERSIONS[name], key, data)
                    env.source(source_id, url, oficialny=oficialny, z_cache=False, cas=ts_iso(ts), autor=spec.autor)
                    out[name] = data
                text = spec.warn(out[name]) if spec.warn else None
                if text:
                    env.warn(text)
            if target.geom is None:
                env.warn("Point query: shares (podiel) are not computed; give a parcel for whole-area results.")
            return env.ok({**ciel, "vrstvy": out})
        except KatasterError as e:
            raise env.fail(e) from e
