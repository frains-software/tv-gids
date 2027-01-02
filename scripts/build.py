#!/usr/bin/env python3
"""Bouwt site/data.json: schema (Ziggo GO) + TMDB-verrijking + AI-selectie."""
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Europe/Amsterdam")
DAGEN = 7
AI_DAGEN = 2  # de AI-selectie alleen voor vandaag en morgen, dat houdt de aanvraag klein
DAGSTART_UUR = 6  # een tv-dag loopt van 06:00 tot 06:00
ZIGGO = "https://spark-prod-nl.gnp.cloud.ziggogo.tv/eng/web"
SEGMENT = "https://static.spark.ziggogo.tv/eng/web/epg-service-lite/nl/nl/events/segments/{}"
TMDB = "https://api.themoviedb.org/3"
TMDB_MAX = 250
SERIE_GENRES = ("serie", "soap", "sitcom", "drama", "misdaad", "komedie", "thriller", "science", "fantasy", "actie", "avontuur")


def get_json(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "tv-gids/1.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception as e:  # netwerk- of JSON-fout: opnieuw proberen
            if i == tries - 1:
                print(f"  mislukt: {url[:90]} ({e})", file=sys.stderr)
    return None


def haal_schema(profiel, start, eind):
    kanalen = get_json(f"{ZIGGO}/linear-service/v2/channels?cityId=65535&language=nl&productClass=Orion-DASH")
    if not kanalen:
        sys.exit("Ziggo-zenderlijst niet bereikbaar")
    ids_per_naam = {}
    for k in kanalen:
        ids_per_naam.setdefault(k["name"], []).append(k["id"])

    # segmenten van 6 uur (UTC) die het venster overlappen
    t = start.astimezone(timezone.utc)
    t = t.replace(hour=t.hour - t.hour % 6, minute=0, second=0, microsecond=0)
    urls = []
    while t < eind:
        urls.append(SEGMENT.format(t.strftime("%Y%m%d%H%M%S")))
        t += timedelta(hours=6)
    per_kanaal = {}
    with ThreadPoolExecutor(4) as ex:
        for seg in ex.map(get_json, urls):
            for entry in (seg or {}).get("entries", []):
                d = per_kanaal.setdefault(entry["channelId"], {})
                for ev in entry.get("events", []):
                    d[ev["id"]] = ev
    if not per_kanaal:
        sys.exit("Geen schema ontvangen van Ziggo")

    zenders, events = [], []
    for naam in profiel["zenders"]:
        ids = ids_per_naam.get(naam, [])
        if not ids:
            print(f"  zender onbekend bij Ziggo: {naam}", file=sys.stderr)
            continue
        cid = max(ids, key=lambda i: len(per_kanaal.get(i, {})))
        if not per_kanaal.get(cid):
            # sommige zenders (ESPN 2-4) hebben alleen gegevens onder hun UHD-variant
            uhd = ids_per_naam.get(f"{naam} UHD", [])
            if uhd and per_kanaal.get(uhd[0]):
                cid = uhd[0]
        zenders.append({"id": cid, "naam": naam.split(" / ")[0]})
        for ev in per_kanaal.get(cid, {}).values():
            if ev["endTime"] > start.timestamp() and ev["startTime"] < eind.timestamp():
                events.append({"id": ev["id"], "z": cid, "s": ev["startTime"], "e": ev["endTime"], "t": ev.get("title", "")})
    return zenders, events


def verrijk_details(events):
    def een(ev):
        d = get_json(f"{ZIGGO}/linear-service/v2/replayEvent/{ev['id']}?returnLinearContent=true&forceLinearResponse=true&language=nl", tries=2) or {}
        g = d.get("genres") or []
        ev.update({
            "sub": d.get("episodeName") or "",
            "d": d.get("longDescription") or d.get("shortDescription") or "",
            "g": g,
            "cast": (d.get("actors") or [])[:6],
            "jaar": d.get("productionDate") or "",
            "live": bool(d.get("isLive")),
            "prem": bool(d.get("premiere")),
            "film": "Film" in g,
            "serie": "Film" not in g and bool(d.get("seriesId")) and any(s in x.lower() for x in g for s in SERIE_GENRES),
        })
        sn, en = d.get("seasonNumber"), d.get("episodeNumber")
        if isinstance(sn, int) and isinstance(en, int) and sn < 100 and en < 1000:
            ev["afl"] = f"S{sn} A{en}"
    with ThreadPoolExecutor(12) as ex:
        list(ex.map(een, events))


def markeer_lijkt_op(events):
    """Markeer programma's die heel dicht bij een favoriet zitten.

    Dicht bij = buiten de sport, en minstens dezelfde combinatie van twee of meer genres
    als een favoriet uit deze week (Heel Holland Bakt = culinair + spelshow).
    """
    sigs = {}
    for ev in events:
        if any(m.startswith("favoriet") for m in ev.get("match", [])):
            g = frozenset(x.lower() for x in ev.get("g", []))
            if len(g) >= 2 and "sport" not in g:
                sigs.setdefault(g, ev["t"])
    for ev in events:
        if ev.get("match") or ev.get("live"):
            continue
        g = {x.lower() for x in ev.get("g", [])}
        for sig, naam in sigs.items():
            if sig <= g:
                ev["match"] = [f"lijkt op: {naam}"]
                break


def markeer_herhalingen(events, jaar_nu):
    """Ziggo zegt niet wat een herhaling is; dit leidt het af.

    Herhaling =
    - dezelfde aflevering of film kwam eerder in het venster al voorbij (ook als die eerste keer live was);
    - een aflevering uit een productiejaar van minstens drie jaar terug;
    - hoogtepunten van een wedstrijd die eerder in het venster al volledig werd uitgezonden.
    Een live-uitzending zelf en programma's zonder afleveringscode (nieuws, weer) nooit.
    """
    gezien, wedstrijden = set(), set()
    for ev in sorted(events, key=lambda e: e["s"]):
        crid = ev["id"].split(",imi:")[0]
        m = re.search(r"2F(EP|MV)\d", crid)
        sub = ev.get("sub", "").strip().lower()
        hoogtepunten = "hoogtepunten" in ev["t"].lower() or "highlights" in ev["t"].lower()
        is_wedstrijd = " - " in sub and "sport" in (g.lower() for g in ev.get("g", []))
        if not ev.get("live") and m:
            oud = m.group(1) == "EP" and not ev.get("prem") and ev.get("jaar", "").isdigit() and int(ev["jaar"]) <= jaar_nu - 3
            if crid in gezien or oud or (hoogtepunten and sub in wedstrijden):
                ev["herh"] = True
        if m:
            gezien.add(crid)
        if is_wedstrijd and not hoogtepunten:
            wedstrijden.add(sub)

    # afleveringen van vóór deze week: als Ziggo bij een serie de nieuwe afleveringen als
    # première markeert, is elke andere (niet-live) uitzending van die serie een herhaling
    met_premiere = {e["t"].lower() for e in events if e.get("prem") and not e.get("live") and "2FEP" in e["id"]}
    for ev in events:
        if (not ev.get("live") and not ev.get("prem") and "2FEP" in ev["id"]
                and ev["t"].lower() in met_premiere):
            ev["herh"] = True


def markeer_favoriete_herhalingen(events):
    """Bij favorieten tellen alleen nieuwe afleveringen en live-uitzendingen.

    Geldt op zenders die premières markeren; op andere zenders is er geen signaal.
    """
    zenders_met_premiere = {e["z"] for e in events if e.get("prem")}
    for ev in events:
        if (any(m.startswith("favoriet") for m in ev.get("match", []))
                and not ev.get("live") and not ev.get("prem") and ev["z"] in zenders_met_premiere):
            ev["herh"] = True


def markeer_profiel(events, profiel):
    fav = [f.lower() for f in profiel.get("favorieten", []) if f.strip()]
    tref = [t.lower() for t in profiel.get("trefwoorden", []) if t.strip()]
    weg = [n.lower() for n in profiel.get("niet_tonen", []) if n.strip()]
    clubs = [c.lower() for c in profiel.get("clubs", []) if c.strip()]
    comps = [c.lower() for c in profiel.get("competities", []) if c.strip()]
    gen = [g.lower() for g in profiel.get("genres", []) if g.strip()]
    gen_weg = [g.lower() for g in profiel.get("genres_niet_tonen", []) if g.strip()]
    for ev in events:
        titel = ev["t"].lower()
        tekst = " ".join([titel, ev.get("sub", ""), ev.get("d", ""), " ".join(ev.get("g", [])), " ".join(ev.get("cast", []))]).lower()
        genres = [g.lower() for g in ev.get("g", [])]
        m = [f"favoriet: {f}" for f in fav if f in titel] + [f"trefwoord: {t}" for t in tref if t in tekst]
        kop = f"{titel} {ev.get('sub', '').lower()}"
        if (not any("talkshow" in x for x in genres) and " - " in ev.get("sub", "")  # alleen wedstrijden (Team - Team)
                and not any(w in kop for w in ("vrouwen", "women", "beschouwing"))):
            m += [f"club: {c}" for c in clubs if c in kop]
            if ev.get("live"):  # competities van je clubs: alleen live wedstrijden
                m += [f"genre: {c}" for c in comps if c in titel]
        m += [f"genre: {g}" for g in gen if any(g in x for x in genres)]
        if m:
            ev["match"] = m
        if any(n in titel for n in weg) or any(g in x for g in gen_weg for x in genres):
            ev["verborgen"] = True


def verrijk_tmdb(events, profiel, key):
    diensten = {d.lower() for d in profiel.get("streamingdiensten", [])}
    auth = {"Authorization": f"Bearer {key}"} if len(key) > 40 else None

    def tmdb(pad, **q):
        if not auth:
            q["api_key"] = key
        req = urllib.request.Request(f"{TMDB}{pad}?{urllib.parse.urlencode(q)}", headers=auth or {})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except Exception as e:
            print(f"  TMDB mislukt {pad}: {e}", file=sys.stderr)
            return None

    werk = {}
    for ev in sorted(events, key=lambda e: (not e.get("match"), not e.get("film"))):
        if ev.get("film") or ev.get("serie"):
            werk.setdefault(("movie" if ev.get("film") else "tv", ev["t"], ev.get("jaar", "") if ev.get("film") else ""), []).append(ev)
    taken = list(werk.items())[:TMDB_MAX]

    def een(item):
        (soort, titel, jaar), evs = item
        q = {"query": titel, "language": "nl-NL"}
        if jaar:
            q["year"] = jaar
        res = (tmdb(f"/search/{soort}", **q) or {}).get("results") or []
        if not res:
            return
        hit = res[0]
        info = {"soort": soort, "id": hit["id"], "cijfer": round(hit.get("vote_average") or 0, 1), "stemmen": hit.get("vote_count") or 0}
        if hit.get("poster_path"):
            info["poster"] = "https://image.tmdb.org/t/p/w185" + hit["poster_path"]
        nl = ((tmdb(f"/{soort}/{hit['id']}/watch/providers") or {}).get("results") or {}).get("NL") or {}
        alle = [p["provider_name"] for p in nl.get("flatrate", [])]
        info["stream"] = [p for p in alle if any(d in p.lower() or p.lower() in d for d in diensten)]
        if nl.get("link"):
            info["link"] = nl["link"]
        for ev in evs:
            ev["tmdb"] = info
    with ThreadPoolExecutor(6) as ex:
        list(ex.map(een, taken))
    print(f"TMDB: {sum(1 for e in events if e.get('tmdb'))} uitzendingen verrijkt")


def ai_selectie(events, zenders, profiel, dagen):
    """Vraagt Claude per dag om hooguit drie tips die heel dicht bij de favorieten liggen.

    Favorieten en clubwedstrijden staan al op de pagina; de tips vullen alleen aan.
    Geeft {dag: [..]} terug.
    """
    import anthropic

    naam = {z["id"]: z["naam"] for z in zenders}
    kandidaten, index = [], {}
    for dag in dagen:
        avond = [e for e in events if e["dag"] == dag and not e.get("verborgen") and not e.get("herh")
                 and not any(m.startswith(("favoriet", "club")) for m in e.get("match", []))
                 and e["e"] - e["s"] >= 20 * 60
                 and 17 <= datetime.fromtimestamp(e["s"], TZ).hour <= 23]
        for e in avond:
            n = len(index)
            index[n] = e
            kandidaten.append({
                "nr": n, "dag": dag, "tijd": datetime.fromtimestamp(e["s"], TZ).strftime("%H:%M"),
                "zender": naam[e["z"]], "titel": e["t"], "aflevering": e.get("sub", ""),
                "genres": e.get("g", []), "omschrijving": e.get("d", "")[:220],
                "jaar": e.get("jaar", ""), "cijfer": (e.get("tmdb") or {}).get("cijfer"),
                "profielmatch": e.get("match", []),
            })
    if not kandidaten:
        return {}
    opdracht = (
        "Je geeft tv-tips aan één kijker in Nederland. De kijker heeft een korte lijst favoriete "
        "programma's en clubs; die staan al apart in de gids en zitten daarom niet in de lijst hieronder. "
        "Zoek per dag hooguit drie uitzendingen die heel dicht bij een van die favorieten liggen: "
        "hetzelfde soort programma, dezelfde opzet of dezelfde makers of presentatoren. Een programma "
        "dat alleen in een algemeen genre overeenkomt (zomaar een quiz, zomaar een documentaire, "
        "zomaar een sportwedstrijd) is niet goed genoeg. Liever nul tips dan een tip die er net naast "
        "zit. Kies geen journaal, weer of praatprogramma's. Geef bij elke keuze één korte Nederlandse "
        "zin die de favoriet noemt waar het op lijkt; die zin komt letterlijk op de pagina te staan.\n\n"
        f"Profiel:\n{json.dumps({k: profiel.get(k) for k in ('favorieten', 'clubs', 'smaak', 'niet_tonen')}, ensure_ascii=False)}\n\n"
        f"Uitzendingen:\n{json.dumps(kandidaten, ensure_ascii=False)}"
    )
    schema = {
        "type": "object",
        "properties": {"keuzes": {"type": "array", "items": {
            "type": "object",
            "properties": {"nr": {"type": "integer"}, "waarom": {"type": "string"}},
            "required": ["nr", "waarom"], "additionalProperties": False}}},
        "required": ["keuzes"], "additionalProperties": False,
    }
    client = anthropic.Anthropic()
    with client.messages.stream(
        model="claude-haiku-5-5",
        max_tokens=16000,
        thinking={"type": "adaptive"},
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content": opdracht}],
    ) as stream:
        antwoord = stream.get_final_message()
    if antwoord.stop_reason != "end_turn":
        print(f"  AI-selectie gestopt met {antwoord.stop_reason}", file=sys.stderr)
        return {}
    tekst = next(b.text for b in antwoord.content if b.type == "text")
    top = {}
    for k in json.loads(tekst)["keuzes"]:
        ev = index.get(k["nr"])
        if ev and len(top.setdefault(ev["dag"], [])) < 3:
            top[ev["dag"]].append({"id": ev["id"], "waarom": k["waarom"]})
    return top


def pagina_versie():
    """Versie van de pagina zelf; open pagina's herladen als die verandert."""
    m = re.search(r'const VERSIE="([^"]+)"', (ROOT / "site" / "index.html").read_text(encoding="utf-8"))
    return m.group(1) if m else ""


def main():
    profiel = json.loads((ROOT / "profiel.json").read_text(encoding="utf-8"))
    nu = datetime.now(TZ)
    start = nu.replace(hour=DAGSTART_UUR, minute=0, second=0, microsecond=0)
    if nu.hour < DAGSTART_UUR:
        start -= timedelta(days=1)
    eind = start + timedelta(days=DAGEN)

    zenders, events = haal_schema(profiel, start, eind)
    print(f"Schema: {len(events)} uitzendingen op {len(zenders)} zenders")
    verrijk_details(events)
    for ev in events:
        ev["dag"] = (datetime.fromtimestamp(ev["s"], TZ) - timedelta(hours=DAGSTART_UUR)).strftime("%Y-%m-%d")
    dagen = [(start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(DAGEN)]
    events = [e for e in events if e["dag"] in dagen]
    markeer_herhalingen(events, nu.year)
    markeer_profiel(events, profiel)
    markeer_favoriete_herhalingen(events)
    markeer_lijkt_op(events)

    if os.environ.get("TMDB_API_KEY"):
        verrijk_tmdb(events, profiel, os.environ["TMDB_API_KEY"])
    else:
        print("TMDB_API_KEY ontbreekt: geen posters, cijfers en streaming-koppeling")

    top = {}
    if not profiel.get("ai_tips", True):
        print("AI-tips staan uit in het profiel")
    elif os.environ.get("ANTHROPIC_API_KEY"):
        try:
            top = ai_selectie(events, zenders, profiel, dagen[:AI_DAGEN])
            print(f"AI-selectie: {sum(len(v) for v in top.values())} keuzes")
        except Exception as e:  # de gids moet ook zonder AI verschijnen
            print(f"AI-selectie mislukt: {e}", file=sys.stderr)
    else:
        print("ANTHROPIC_API_KEY ontbreekt: geen AI-selectie")

    events.sort(key=lambda e: (e["s"], e["z"]))
    data = {"gemaakt": int(nu.timestamp()), "dagen": dagen, "zenders": zenders, "events": events, "top": top,
            "tmdb": bool(os.environ.get("TMDB_API_KEY")), "pagina": pagina_versie(),
            "favorieten": [f.lower() for f in profiel.get("favorieten", []) if f.strip()]}
    (ROOT / "site" / "data.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Klaar: {len(events)} uitzendingen geschreven")


if __name__ == "__main__":
    main()
