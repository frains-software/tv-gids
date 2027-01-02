# Mijn tv-gids

Persoonlijke tv-gids als statische pagina. Een dagelijkse taak haalt het schema
van vandaag en morgen op, verrijkt het en publiceert de pagina via GitHub Pages.

## Aanpassen

Alles wat persoonlijk is staat in `profiel.json`:

- `zenders`: namen zoals Ziggo ze noemt, in de volgorde waarin ze op de pagina komen.
- `favorieten`: (delen van) programmatitels die je wilt volgen.
- `clubs`: clubnamen; alleen wedstrijden en samenvattingen (titel of afleveringsnaam), geen praatprogramma's.
- `trefwoorden`: woorden die in titel, omschrijving, genre of cast mogen voorkomen.
- `niet_tonen`: (delen van) titels die je nooit wilt zien.
- Naast favorieten en clubs telt alleen "lijkt op" mee: een programma buiten de sport met minstens dezelfde genrecombinatie als een favoriet van die week.
- `competities`: competities van je clubs; alleen live wedstrijden tellen als "voor jou".
- `genres`: genres die op je favorieten lijken en als "voor jou" gemarkeerd worden. Houd dit smal.
- `genres_niet_tonen`: genres die helemaal verborgen worden.
- `streamingdiensten`: diensten waarvoor "ook te streamen" wordt getoond.
- `ai_tips`: `true` om de dagelijkse AI-tips aan te zetten (kost API-tegoed), `false` om ze over te slaan.
- `smaak`: vrije tekst waarop de AI-selectie zich baseert.

Na een wijziging op `main` wordt de pagina vanzelf opnieuw gebouwd.

## Instellen (eenmalig)

1. Settings → Pages → Source: **GitHub Actions**.
2. Settings → Secrets and variables → Actions → nieuwe secrets:
   - `TMDB_API_KEY` (gratis via themoviedb.org) voor posters, cijfers en streaming.
   - `ANTHROPIC_API_KEY` voor de dagelijkse AI-selectie.

Zonder secrets werkt de gids ook; die onderdelen blijven dan weg.

## Lokaal draaien

    pip install -r requirements.txt
    python scripts/build.py
    python -m http.server -d site

## Bronnen

Schema: Ziggo GO (onofficieel, alleen voor eigen gebruik). Film- en
seriegegevens: TMDB. Streamingaanbod: JustWatch via TMDB.
