# kataster-mcp

[![braklo/kataster-mcp MCP server](https://glama.ai/mcp/servers/braklo/kataster-mcp/badges/score.svg)](https://glama.ai/mcp/servers/braklo/kataster-mcp)

MCP server pre kataster nehnuteľností Slovenskej republiky. Umožňuje AI asistentovi alebo jazykovému modelu
v ľubovoľnom klientovi s podporou [Model Context Protocol](https://modelcontextprotocol.io) zistiť o konkrétnom pozemku
čo najviac z verejných zdrojov: hranice a výmeru parcely, list vlastníctva a vlastníkov,
bonitu pôdy, úradnú hodnotu, LPIS, záplavové územia, ochranu prírody, les, sklon terénu, siete a ochranné pásma,
územný plán, vodu a geológiu a mapu. Pozemok nájde aj podľa adresy.

*English: [README.en.md](README.en.md)*

Údaje majú informatívny charakter. Nie sú výpisom z listu vlastníctva a nedajú sa použiť na právne úkony.

## Čo vie

| Nástroj | Čo vráti |
|---|---|
| `kataster_ku` | katastrálne územie podľa názvu alebo kódu (obec, okres) |
| `kataster_parcela` | parcelu registra C alebo E podľa čísla alebo súradníc: výmera, hranica, referenčný bod; keď má číslo viac parciel, vymenuje ich a vybrať sa dá bodom |
| `kataster_adresa` | parcelu podľa adresy: Register adries MV SR dá bod vchodu do budovy a z neho server určí parcelu C, prípadne aj E; keď adrese zodpovedá viac miest, ponúkne výber |
| `kataster_vlastnici` | vlastníkov a podiely jednej zadanej parcely a číslo listu vlastníctva; na požiadanie (`detail_stavieb`) aj detail stavby na nej: LV stavby, druh a vlastníkov (každá stavba je ďalší dotaz do denného limitu; pri bytovom dome vlastníkov bytov nevracia, namiesto toho navedie, ako si uložiť a naimportovať list vlastníctva domu) |
| `kataster_vrstvy` | tematické údaje o parcele (zoznam nižšie), pri plošných vrstvách aj podiel na výmere |
| `kataster_skupina` | rozbor viacerých parciel: celková výmera, spoločné hranice, súvislé celky, susedia; ku každej parcele vlastný štítok a poznámka so súčtami podľa štítkov; upozorní, keď sa zadané parcely prekrývajú (napríklad C a E na tom istom mieste) |
| `kataster_oblast` | parcely C a E v obdĺžniku, polygóne alebo zo zoznamu v CSV, ako GeoJSON a CSV, bez vlastníkov; najviac 4 km² obálky a 5 000 parciel na jedno volanie, CSV najviac 100 parciel |
| `kataster_sprava` | súhrn o parcele, spravidla na jednu stranu A4 (HTML na tlač alebo Markdown): údaje, mapa a zoznam zistených obmedzení, pri každom zdroj; čo sa zistiť nedalo, je výslovne označené ako nezistené; neposudzuje, či sa dá stavať |
| `kataster_mapa` | mapu parcely ako PNG, HTML (Leaflet), GeoJSON, KML, DXF v S-JTSK pre CAD (voliteľne so susednými parcelami) alebo projekt QGIS, bez osobných údajov; PNG nesie v metadátach zdroje a čas |
| `kataster_lv` | odkaz na výpis z listu vlastníctva na portáli ESKN (výpis si otvoríte sami) |
| `kataster_osoba_navod` | postup krok za krokom, ako si v oficiálnom vyhľadávaní portálu ESKN nájsť listy vlastníctva osoby a uložiť ich náhľady (server pri tom na portál nevolá) |
| `kataster_lv_import` | načítanie výpisu LV alebo náhľadu LV, ktorý ste si uložili (HTML alebo PDF); aj celý priečinok naraz; pri bytovom dome načíta aj byty a nebytové priestory s vchodom, poschodím, podielom a vlastníkmi; zo stiahnutého výpisu prečíta aj plomby (z náhľadu nie); pri opakovanom importe toho istého LV ukáže, čo sa zmenilo (vlastníci, podiely, parcely, ťarchy, plomby), a keď sa niečo porovnať nedalo, netvrdí, že je bez zmien, a navedie na oficiálnu službu ÚGKK Sledovanie zmien |
| `kataster_osoba_prehlad` | prehľad parciel a podielov jednej osoby zložený z náhľadov LV, ktoré ste si uložili; bez dotazu na portál |
| `kataster_kontrola_prilohy` | porovnanie parciel a výmer z prílohy zmluvy s listom vlastníctva, ktorý ste si uložili a načítali; ukáže rozdiely a údaje, ktoré sa nedali overiť; bez dotazu na portál a bez mien vlastníkov, informatívne, nie ako overenie zmluvy |
| `kataster_suradnice` | prevod bodu medzi S-JTSK (EPSG:5514) a WGS84, sústavu rozpozná sám; počíta lokálne s presnosťou asi 1 m, nie na vytyčovanie |
| `kataster_profil` | výškový profil terénu po zadanej línii z výškového modelu DMR 5.0 (línia najviac 3 km) |
| `kataster_status` | verziu, limity a dnešné využitie kvóty |

Vrstvy v `kataster_vrstvy`: bonitovaná pôdnoekologická jednotka (BPEJ), úradná hodnota pôdy a najnižšie nájomné zo
zákona, LPIS, užívateľ pôdy, záplavy, chránené územia, nadmorská výška, sklon terénu, zastavané územie obce,
zakreslené ťarchy, pozemkové úpravy v katastrálnom území, les, siete (cesty, železnice, elektrické vedenia, ich
orientačné ochranné pásma s ustanovením zákona a susedné parcely evidované ako cesta), územný plán (`upn`:
územnoplánovacia dokumentácia obce s odkazmi a funkčné plochy tam, kde ich zdroj zverejňuje), chránené vodohospodárske
oblasti (`voda`; ochranné pásma vodárenských zdrojov nie sú verejné a odpoveď to povie), geologické registre ŠGÚDŠ
(`geologia`: svahové deformácie, radónové riziko, ložiská a dobývacie priestory, staré banské diela), pamiatkové
územia (`pamiatky`: rezervácie, zóny, lokality UNESCO a ich ochranné pásma; ochranné pásma pamiatok a jednotlivé
pamiatky sa nezisťujú) a obvyklé nájomné poľnohospodárskej pôdy v katastrálnom území (`obvykle_najomne`).

Každá odpoveď uvádza zdroj, čas a to, či údaj prišiel z lokálnej cache. Neoficiálne rozhrania sú označené.

Server ponúka aj hotové postupy ako MCP prompty: preverenie pozemku, vlastníci parcely, nehnuteľnosti osoby a zmeny
na liste vlastníctva.

### Historické ortofoto a projekt QGIS

V nástroji `kataster_mapa` zvoľte pre PNG alebo HTML podklad `orto` alebo `orto+kn` a pridajte
`"cyklus": "2017-2019"` alebo `"cyklus": "2020-2022"`. Bez výberu cyklu sa použije aktuálny podklad.
Hranice parciel a prípadná vrstva katastrálnej mapy sú vždy súčasné. Pri každom výreze mapa uvedie dátum
snímkovania alebo rozsah dátumov. Pri neúplných údajoch označí dátum ako nezistený.

Zdrojom ortofota je GKÚ Bratislava, NLC. [Podmienky použitia ortofotomozaiky](https://www.skgeodesy.sk/files/geoportal/licencne-podmienky/podmienky_poskytovania_a_pouzivania_udajov_ortofotomozaiky.pdf)
umožňujú jej použitie ako podkladovej mapy s uvedením autorov. Prehľad dátumov snímkovania zverejňuje GKÚ
Bratislava pod licenciou [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
[Ortofotomozaika a prehľad dátumov na Geoportáli](https://www.skgeodesy.sk/geoportal/zbgis/ortofotomozaika/)

Pre projekt QGIS zadajte `"format": ["qgis"]`. Príklad mapových volieb:

```json
{"format": ["qgis"], "podklad": "orto+kn", "qgis_vrstvy": ["dmr", "ochrana"]}
```

Rozbaľte celý ZIP z `data.subory.qgis` a otvorte `kataster.qgs` v QGIS. Geometria parciel je
v priloženom `parcely.geojson` a funguje offline. Aktuálne mapové podklady a voliteľné tematické vrstvy
(tieňovaný reliéf a chránené územia) vyžadujú internet. Tematické vrstvy zapnete v paneli Vrstvy.
`ZDROJE.txt` obsahuje zoznam poskytovateľov a adries služieb.

## Čo zámerne nerobí

- **Sám nehľadá podľa osoby.** Vlastníkov zistí len pre parcelu, ktorú zadáte. Ak chcete parcely konkrétnej osoby, vyhľadáte
  ju sami v oficiálnom vyhľadávaní portálu ESKN („Fyzické osoby“), server vás tým prevedie a uložené náhľady listov
  vlastníctva potom načíta a zloží do prehľadu.
- **Nenahrádza súpis nehnuteľností podľa § 69 ods. 9 zákona č. 162/1995 Z. z.**, ktorý vydáva úrad len samotnej osobe.
  Prehľad zložený z náhľadov je informatívny.
- **Neprechádza celé katastrálne územia** kvôli vlastníkom.
- **Neobchádza CAPTCHA.** Keď portál CAPTCHA vyžiada, alebo keď je denná kvóta vyčerpaná, server vám poradí presný ručný
  postup v prehliadači a uložený výpis či náhľad potom načíta.
- **Nezaťažuje portál.** Medzi dotazmi na kataster.skgeodesy.sk čaká aspoň 3 sekundy a nikdy sa nepýta paralelne.
  Vlastníkov zistí najviac pre 50 parciel denne. Limity platia spoločne pre všetky spustené procesy (viac MCP klientov
  aj príkazový riadok) a nedajú sa vypnúť nastavením ani zmenou dátového adresára.

## Inštalácia

Potrebujete [uv](https://docs.astral.sh/uv/getting-started/installation/) (Linux, macOS aj Windows). Server sa spúšťa
ako lokálny proces cez stdio, takže ho pridáte do každého MCP klienta rovnako: príkaz `uvx` s argumentom
`kataster-mcp`. Väčšina klientov to zapisuje do JSON konfigurácie
v tomto tvare (presné miesto a názov kľúča nájdete v dokumentácii svojho klienta):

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

Napríklad v Claude Code jedným príkazom:

```bash
claude mcp add kataster -- uvx kataster-mcp
```

Vývojovú verziu priamo z GitHubu spustíte cez `uvx --from git+https://github.com/braklo/kataster-mcp kataster-mcp`.

Potom sa stačí opýtať, napríklad: *„Čo je za pozemok E 503 v katastrálnom území Vyšný Kubín a kto ho vlastní?“*

### Server cez HTTP

Okrem stdio vie server bežať cez Streamable HTTP, napríklad na vlastnom počítači alebo domácom serveri pre vlastných
klientov. Vyžaduje token aspoň s 24 znakmi, ktorý si vygenerujete sami a uložíte do súboru čitateľného len pre vás
(`--token-file`) alebo do premennej `KATASTER_MCP_TOKEN`. Bez tokenu sa server nespustí.

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > ~/.kataster-mcp-token
chmod 600 ~/.kataster-mcp-token
uvx kataster-mcp --http --token-file ~/.kataster-mcp-token
```

Klient sa pripája na `http://127.0.0.1:8765/mcp` a posiela hlavičku `Authorization: Bearer <token>`. Server počúva len
na 127.0.0.1; inú adresu treba zadať výslovne (`--host`, port `--port`) a vtedy ho dajte za HTTPS. Limity platia na
inštaláciu: všetci klienti jedného servera zdieľajú pauzu aj denný limit dotazov na vlastníkov. Verejne hostovaný server
pre cudzích ľudí neodporúčame. Dotazy na vlastníkov by sa rátali do jedného limitu a podmienky portálu ESKN pripúšťajú
len bežné prehliadanie, nie hromadný prístup.

## Príkazový riadok

Balík obsahuje aj príkaz `sk-kataster`. Bez inštalácie ho spustíte cez `uvx --from kataster-mcp sk-kataster`,
natrvalo ho nainštaluje `uv tool install kataster-mcp`. Výstup je JSON.

```bash
sk-kataster doctor
sk-kataster ku resolve 'Vyšný Kubín'
sk-kataster lv inspect ~/Stiahnuté/vypis.html
sk-kataster lv import ~/Stiahnuté/vypis.html
sk-kataster person overview --surname Novák --first-name Ján
sk-kataster tools
sk-kataster call kataster_parcela '{"ku": "Vyšný Kubín", "cislo": "E 503"}'
```

`doctor` ukáže verziu, adresáre a dnešné využitie kvóty. `ku`, `lv url`, `lv inspect`, `lv import` a
`person overview` na portál nevolajú, `lv inspect` ani `lv import --dry-run` nič neukladajú. Výpis LV vracajú
predvolene v súhrne; parcely a vlastníkov pridá `--full`. `tools` vypíše nástroje servera a `call` jeden z nich
spustí. Ak nástroj ide na portál, platí rovnaká pauza a denný limit ako pre MCP server.

Dátový adresár (cache a uložené LV) presuniete premennou `KATASTER_DATA_DIR`, v príkazovom riadku aj voľbou
`--data-dir`. Stav limitov zostáva na pevnom mieste.

Pre AI klientov, ktorí pracujú cez príkazový riadok, je v repozitári voliteľný návod
[`skills/kataster/SKILL.md`](skills/kataster/SKILL.md).

## Osobné údaje

Mená, dátumy narodenia a adresy vlastníkov sa ukladajú len lokálne, do súboru `osoby.sqlite` v dátovom adresári
servera, a po 7 dňoch sa pri ďalšom dotaze načítajú znova. Dátový adresár (presnú cestu vypíše `kataster_status`):

| Systém | Adresár | Ochrana |
|---|---|---|
| Linux | `~/.local/share/kataster-mcp` (alebo `$XDG_DATA_HOME/kataster-mcp`) | práva 0700 / 0600 |
| macOS | `~/Library/Application Support/kataster-mcp` | práva 0700 / 0600 |
| Windows | `%LOCALAPPDATA%\kataster-mcp` | prístup len pre používateľa (predvolené nastavenie Windows) |

Premenná `KATASTER_DATA_DIR` má prednosť pred týmito umiestneniami na všetkých troch systémoch a platí pre MCP server aj
príkazový riadok.

Denný limit dotazov na vlastníkov, pauza medzi dotazmi a blokácia po CAPTCHA sa evidujú zvlášť, v pevnom adresári, ktorý
nemení žiadna premenná prostredia ani presun dátového adresára (presnú cestu vypíše `kataster_status` ako `limity_dir`):

| Systém | Adresár limitov | Ochrana |
|---|---|---|
| Linux | `~/.local/state/kataster-mcp` | práva 0700 / 0600 |
| macOS | `~/Library/Application Support/kataster-mcp-limits` | práva 0700 / 0600 |
| Windows | `%USERPROFILE%\AppData\Local\kataster-mcp-limits` | prístup len pre používateľa (predvolené nastavenie Windows) |

Server ich neposiela nikam inam než do odpovede vášmu AI asistentovi; ak model beží v cloude, dostane ich aj jeho
poskytovateľ. Za to, ako ich použijete, zodpovedáte vy (GDPR, katastrálny zákon).

## Zdroje dát

Úrad geodézie, kartografie a katastra SR (INSPIRE, ESKN, ZBGIS, výškový model), Výskumný ústav pôdoznalectva a ochrany
pôdy, Národné lesnícke centrum, Ministerstvo pôdohospodárstva a rozvoja vidieka SR (obvyklé nájomné, CC BY 4.0),
Slovenský vodohospodársky podnik, Štátna ochrana prírody SR, Ministerstvo vnútra SR (Register adries, CC BY 4.0),
Výskumný ústav vodného hospodárstva (CC BY 4.0), Štátny geologický ústav Dionýza Štúra (© ŠGÚDŠ), Úrad pre územné
plánovanie a výstavbu SR (digitálne územné plány obcí pod CC BY-NC 4.0, teda nie na komerčné použitie), Bratislavský a
Banskobystrický samosprávny kraj (územné plány regiónov, CC BY 4.0), Pamiatkový úrad SR (pamiatkové územia z kópie na
Geocloude MŽP SR; CC BY 4.0 podľa záznamu úradu na geoportáli). Podmienky ich použitia platia aj pri použití cez tento
server; zdroj uvádzajte.
Údaje vrstvy `upn` z digitálnych územných plánov obcí (ÚÚPV) sú pod licenciou CC BY-NC 4.0 a táto licencia platí pre ne aj vo výstupe servera a v exporte; licencia MIT sa vzťahuje len na kód.

## Stav

Otestované s Claude Code na Linuxe. Na Windows a macOS prechádzajú automatické testy, v bežnom používaní
to zatiaľ overené nie je; skúsenosti uvítame v issues.

## Chyby a návrhy

[Issues](https://github.com/braklo/kataster-mcp/issues), po slovensky aj po anglicky. Do issue nedávajte mená
vlastníkov ani výpisy z listu vlastníctva.

## Licencia

Kód: [MIT](LICENSE). Licencia kódu sa nevzťahuje na údaje, ktoré server sprostredkúva.

<!-- mcp-name: io.github.braklo/kataster-mcp -->
