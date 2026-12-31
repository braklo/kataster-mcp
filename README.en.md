# kataster-mcp

[![braklo/kataster-mcp MCP server](https://glama.ai/mcp/servers/braklo/kataster-mcp/badges/score.svg)](https://glama.ai/mcp/servers/braklo/kataster-mcp)

MCP server for the land register (cadastre) of the Slovak Republic. It enables an AI assistant or language model in any client supporting the [Model Context Protocol](https://modelcontextprotocol.io) to find out as much as possible about a specific parcel of land from public sources: boundaries and area, title deed (LV, *list vlastníctva*) and owners, soil quality, official value, LPIS, flood zones, nature conservation areas, woodland, terrain slope, utilities and protection zones, land-use plan, water and geology, and a map. It can also find a parcel by address.

*Slovenčina: [README.md](README.md)*

The data is for information purposes only. It is not an official title deed extract and cannot be used for legal purposes.

## What it can do

| Tool | What it returns |
|----|----|
| `kataster_ku` | cadastral area by name or code (municipality, district) |
| `kataster_parcela` | a parcel in register C or E by number or coordinates: area, boundary, reference point; when a number belongs to several parcels, it lists them and you can pick one by a point |
| `kataster_adresa` | a parcel by address: the Register of Addresses of the Ministry of Interior gives the point of the building entrance, from which the server determines the C parcel and, where present, the E parcel; when several places match the address, it offers a choice |
| `kataster_vlastnici` | owners and shares of a single specified parcel and the title deed number; on request (`detail_stavieb`) also details of the buildings on it: building title deed, type and owners (each building constitutes a separate query up to the daily limit; for a block of flats, it does not return the flat owners, but instead provides instructions on how to save and import the building’s title deed) |
| `kataster_vrstvy` | thematic data on the parcel (list below); for area-based layers, also the share of the total area |
| `kataster_skupina` | analysis of multiple parcels: total area, shared boundaries, contiguous units, neighbours; your own label and note for each parcel, with totals by label; it warns when the given parcels overlap (for example C and E in the same place) |
| `kataster_oblast` | parcels in registers C and E within a rectangle, a polygon or from a CSV list, as GeoJSON and CSV, without owners; at most 4 km² of envelope and 5,000 parcels per call, a CSV of at most 100 parcels |
| `kataster_sprava` | a summary of the parcel, usually on one A4 page (printable HTML or Markdown): data, map and a list of the restrictions found, each with its source; whatever could not be determined is explicitly marked as not determined; it does not judge whether one can build |
| `kataster_mapa` | a map of the parcel as PNG, HTML (Leaflet), GeoJSON, KML, DXF in S-JTSK for CAD (optionally with neighbouring parcels) or a QGIS project, without personal data; the PNG carries its sources and time as metadata |
| `kataster_lv` | a link to the extract from the title deed on the ESKN portal (you can open the extract yourself) |
| `kataster_osoba_navod` | step-by-step guide on how to use the official search function on the ESKN portal to find a person’s title deeds and save previews of them (the server does not make any requests to the portal during this process) |
| `kataster_lv_import` | import of a title deed extract or preview that you have saved (HTML or PDF); also an entire folder at once; for a block of flats, it also loads flats and non-residential premises with entrance, floor, share and owners; from a downloaded extract it also reads seals (plomba), not from a preview; when the same title deed is imported again, it shows what has changed (owners, shares, parcels, encumbrances, seals), and when something could not be compared it does not claim there was no change, and points to the official ÚGKK change tracking service (*Sledovanie zmien*) |
| `kataster_osoba_prehlad` | an overview of a single person’s parcels and shares, compiled from the title deed previews that you have saved; without querying the portal |
| `kataster_kontrola_prilohy` | comparison of the parcels and areas listed in a contract annex with a title deed that you have saved and imported; it shows the differences and the items that could not be verified; without querying the portal and without owners’ names, for information only, not a verification of the contract |
| `kataster_suradnice` | conversion of a point between S-JTSK (EPSG:5514) and WGS84, detecting the system itself; computed locally with an accuracy of about 1 m, not for surveying |
| `kataster_profil` | terrain height profile along a given line from the DMR 5.0 elevation model (line of at most 3 km) |
| `kataster_status` | version, limits and today’s quota usage |

Layers in `kataster_vrstvy`: soil-ecological unit (BPEJ), official land value and the lowest rent set by law, LPIS, land user, flood zones, protected areas, elevation, terrain slope, built-up areas of the municipality, registered encumbrances, land consolidation within the cadastral area, forest, networks (roads, railways, power lines, their approximate protection zones with the provision of law, and neighbouring parcels registered as a road), land-use plan (`upn`: the municipality's planning documents with links, and functional areas where a source publishes them), protected water management areas (`voda`; protection zones of drinking water sources are not public and the response says so), the geological registers of ŠGÚDŠ (`geologia`: slope deformations, radon risk, mineral deposits and mining areas, old mine works), monument areas (`pamiatky`: reserves, zones, UNESCO sites and their protection zones; protection zones of monuments and single monuments are not checked) and the usual rent of farmland in the cadastral area (`obvykle_najomne`).

Each response specifies the source, the time and whether the data came from the local cache. Unofficial interfaces are marked as such.

The server also offers ready-made workflows as MCP prompts: checking a parcel, the owners of a parcel, a person's real estate and changes to a title deed.

### Historical orthophotos and the QGIS project

In the `kataster_mapa` tool, select the `orto` or `orto+kn` background for PNG or HTML and add `"cyklus": "2017-2019"` or `"cyklus": "2020-2022"`. If no cycle is selected, the current background will be used. Parcel boundaries and the cadastral map layer, if used, are always current. For each map extent, the map will show the date the image was taken or a range of dates. If the data is incomplete, the date will be marked as unknown.

The source of the orthophoto is GKÚ Bratislava, NLC. [The terms of use for the orthophoto mosaic](https://www.skgeodesy.sk/files/geoportal/licencne-podmienky/podmienky_poskytovania_a_pouzivania_udajov_ortofotomozaiky.pdf) permit its use as a base map provided the authors are credited. An overview of image dates is published by GKÚ Bratislava under a [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) licence. [The orthophoto mosaic and the overview of dates on the Geoportal](https://www.skgeodesy.sk/geoportal/zbgis/ortofotomozaika/)

For the QGIS project, enter `"format": ["qgis"]`. Example of map settings:

```json
{"format": ["qgis"], "podklad": "orto+kn", "qgis_vrstvy": ["dmr", "ochrana"]}
```

Unzip the entire ZIP file from `data.subory.qgis` and open `kataster.qgs` in QGIS. The parcel geometry is in the attached `parcely.geojson` and works offline. Current map data and optional thematic layers (shaded relief and protected areas) require an internet connection. You can enable thematic layers in the Layers panel. The `ZDROJE.txt` file contains a list of providers and addresses for the services.

## What it deliberately does not do

- **It does not search by person on its own.** It only looks up owners for the parcel you enter. If you want the parcels belonging to a specific person, you must search for them yourself using the official ESKN portal search (‘Fyzické osoby’, natural persons); the server will guide you through this process and then retrieve the saved previews of the title deeds and compile them into an overview.
- **It does not replace the list of real estate (*súpis nehnuteľností*) under Section 69(9) of Act No. 162/1995 Coll.,** which the authority issues only to the person concerned. The overview compiled from these previews is for information purposes only.
- **It does not scan the entire cadastral area** for owners.
- **It does not bypass CAPTCHA.** When the portal requests a CAPTCHA, or when the daily quota has been exhausted, the server will guide you through the exact manual procedure in your browser and will then load the saved extract or preview.
- **It does not overload the portal.** It waits at least 3 seconds between queries to kataster.skgeodesy.sk and never makes parallel requests. It identifies owners for a maximum of 50 parcels per day. The limits apply collectively to all running processes (multiple MCP clients and the command line) and cannot be disabled via settings or by changing the data directory.

## Installation

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) (Linux, macOS and Windows). The server runs as a local process via stdio, so you add it to every MCP client in the same way: the `uvx` command with the `kataster-mcp` argument. Most clients write this to the JSON configuration in this format (you can find the exact location and key name in your client’s documentation):

```json
{
  "mcpServers": {
    "kataster": {
      "command": "uvx",
      "args": ["kataster-mcp"]
    }
  }
}
```

For example, in Claude Code, with a single command:

```bash
claude mcp add kataster -- uvx kataster-mcp
```

You can run the development version directly from GitHub using `uvx --from git+https://github.com/braklo/kataster-mcp kataster-mcp`.

Then simply ask, for example: *“What is parcel E 503 in the cadastral area of Vyšný Kubín and who owns it?”*

### Server over HTTP

Besides stdio, the server can run over Streamable HTTP, for example on your own computer or home server for your own clients. It requires a token of at least 24 characters that you generate yourself and store in a file readable only by you (`--token-file`) or in the `KATASTER_MCP_TOKEN` variable. Without a token, the server does not start.

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > ~/.kataster-mcp-token
chmod 600 ~/.kataster-mcp-token
uvx kataster-mcp --http --token-file ~/.kataster-mcp-token
```

The client connects to `http://127.0.0.1:8765/mcp` and sends the header `Authorization: Bearer <token>`. The server listens only on 127.0.0.1; any other address must be set explicitly (`--host`, port `--port`); in that case, put it behind HTTPS. The limits apply per installation: all clients of one server share the pause and the daily limit on owner queries. We do not recommend a publicly hosted server for strangers. Owner queries would count towards a single limit, and the terms of the ESKN portal allow only ordinary browsing, not bulk access.

## Command line

The package also includes the `sk-kataster` command. You can run it without installation using `uvx --from kataster-mcp sk-kataster`; to install it permanently, use `uv tool install kataster-mcp`. The output is JSON.

```bash
sk-kataster doctor
sk-kataster ku resolve 'Vyšný Kubín'
sk-kataster lv inspect ~/Downloads/vypis.html
sk-kataster lv import ~/Downloads/vypis.html
sk-kataster person overview --surname Novák --first-name Ján
sk-kataster tools
sk-kataster call kataster_parcela '{"ku": "Vyšný Kubín", "cislo": "E 503"}'
```

`doctor` displays the version, directories and today’s quota usage. `ku`, `lv url`, `lv inspect`, `lv import` and `person overview` do not make calls to the portal; neither `lv inspect` nor `lv import --dry-run` save anything. By default, they return a title deed (LV) summary; parcels and owners are added with `--full`. `tools` lists the server’s tools and `call` runs one of them. If a tool accesses the portal, the same pause and daily limit apply as for the MCP server.

You can change the data directory (cache and saved title deeds) using the `KATASTER_DATA_DIR` variable, or via the `--data-dir` option on the command line. The limit status remains in a fixed location.

For AI clients working via the command line, there is an optional guide in the repository: [`skills/kataster/SKILL.md`](skills/kataster/SKILL.md).

## Personal data

Owners’ names, dates of birth and addresses are stored only locally, in the `osoby.sqlite` file within the server’s data directory, and after 7 days they are re-loaded upon the next query. The data directory (the exact path is displayed by `kataster_status`):

| System | Directory | Protection |
|----|----|----|
| Linux | `~/.local/share/kataster-mcp` (or `$XDG_DATA_HOME/kataster-mcp`) | permissions 0700 / 0600 |
| macOS | `~/Library/Application Support/kataster-mcp` | permissions 0700 / 0600 |
| Windows | `%LOCALAPPDATA%\kataster-mcp` | user-only access (default Windows setting) |

The `KATASTER_DATA_DIR` variable takes precedence over these locations on all three systems and applies to both the MCP server and the command line.

The daily limit on owner queries, the pause between queries and the block following a CAPTCHA are recorded separately in a fixed directory, which is not altered by any environment variable or by moving the data directory (the exact path is displayed by `kataster_status` as `limity_dir`):

| System | Limits directory | Protection |
|----|----|----|
| Linux | `~/.local/state/kataster-mcp` | permissions 0700 / 0600 |
| macOS | `~/Library/Application Support/kataster-mcp-limits` | permissions 0700 / 0600 |
| Windows | `%USERPROFILE%\AppData\Local\kataster-mcp-limits` | user-only access (default Windows setting) |

The server does not send personal data anywhere other than in a response to your AI assistant; if the model is running in the cloud, its provider will also receive them. You are responsible for how you use them (GDPR, Cadastre Act).

## Data sources

Slovak Office of Geodesy, Cartography and Cadastre (INSPIRE, ESKN, ZBGIS, elevation model), Research Institute of Soil Science and Soil Protection, National Forestry Centre, Ministry of Agriculture and Rural Development of the Slovak Republic (usual rent, CC BY 4.0), Slovak Water Management Company, State Nature Conservation Authority of the Slovak Republic, Ministry of Interior of the Slovak Republic (Register of Addresses, CC BY 4.0), Water Research Institute (CC BY 4.0), State Geological Institute of Dionýz Štúr (© ŠGÚDŠ), Office for Spatial Planning and Construction of the Slovak Republic (digital municipal land-use plans under CC BY-NC 4.0, i.e. not for commercial use), Bratislava and Banská Bystrica self-governing regions (regional land-use plans, CC BY 4.0), Monuments Board of the Slovak Republic (monument areas from the copy on the Geocloud of the Ministry of Environment; CC BY 4.0 according to the Board's record on the geoportal). The terms and conditions of use also apply when using the data via this server; please cite the source. Data of the `upn` layer from digital municipal land-use plans (ÚÚPV) are licensed under CC BY-NC 4.0, and this licence still applies to them in the server's output and in exports; the MIT licence covers only the code.

## Status

Tested with Claude Code on Linux. On Windows and macOS, it passes automated tests, but this has not yet been verified in normal use; we welcome feedback in the issues.

## Bugs and suggestions

[Issues](https://github.com/braklo/kataster-mcp/issues), in both Slovak and English. Please do not include owners’ names or extracts from the title deed in the issue.

## Licence

Code: [MIT](LICENSE). The code licence does not apply to data mediated by the server.
