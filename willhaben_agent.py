#!/usr/bin/env python3
"""
Willhaben-Suchagent: prüft neue Anzeigen und schickt dir eine SMS.

Benötigt: pip install requests
Start:    python3 willhaben_agent.py
Dauerbetrieb: per Cron alle 10-15 Minuten (siehe unten).

Benachrichtigung: per ntfy (Push-App, kein Konto nötig).
  1. App "ntfy" installieren (iOS/Android)
  2. Ein Thema abonnieren, z. B. willhaben-DEINGEHEIMERNAME-4821
  3. Dasselbe Thema unten bei NTFY_TOPIC eintragen

Optional als Umgebungsvariable: ANTHROPIC_API_KEY (KI-Bewertung)
"""

import json
import os
import re
import sys
from pathlib import Path

import requests

# ---------------------------------------------------------------
# EINSTELLUNGEN
# ---------------------------------------------------------------

# 1. Suche auf willhaben.at machen, Filter setzen, nach "Neueste zuerst"
#    sortieren und die URL aus der Adresszeile hier einfügen.
SEARCH_URLS = [
    "https://www.willhaben.at/iad/kaufen-und-verkaufen/marktplatz/musikinstrumente-noten/blasinstrumente-6541?sfId=d5469cfb-cf05-4124-a86f-269180669ff4&rows=30&isNavigation=true&PRICE_TO=20",
]

# 2. Optional: Nur Anzeigen, die eines dieser Wörter enthalten (leer = alle)
MUST_CONTAIN = []          # z. B. ["gravel", "rennrad"]
MUST_NOT_CONTAIN = ["defekt", "bastler", "suche "]

# 3. Optional: KI bewertet jede neue Anzeige nach deinem Kriterium
USE_AI = True
AI_CRITERIA = "nicht melden bei: noten, notenständer, Mundstücken (außer es ist zu einem sehr guten preis und es ist ein professionelles mundstück für trompete oder posaune) oder Spielzeuginstrumenten"
AI_MODEL = "claude-haiku-5-5"

# 4. Dein ntfy-Thema. Wähle einen langen, nicht erratbaren Namen,
#    denn jeder, der ihn kennt, kann mitlesen.
#    Auf GitHub wird er stattdessen als Secret NTFY_TOPIC hinterlegt.
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "willhaben-AENDERN-MICH-4821")

SEEN_FILE = Path(__file__).with_name("seen.json")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "de-AT,de;q=0.9",
}

# ---------------------------------------------------------------
# ANZEIGEN ABRUFEN
# ---------------------------------------------------------------

def fetch_ads(url):
    """Liest die Anzeigen aus dem JSON, das willhaben in die Seite einbettet."""
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    m = re.search(
        r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S
    )
    if not m:
        raise RuntimeError("Seitenstruktur hat sich geändert (kein __NEXT_DATA__).")
    data = json.loads(m.group(1))
    try:
        items = data["props"]["pageProps"]["searchResult"][
            "advertSummaryList"]["advertSummary"]
    except KeyError:
        raise RuntimeError("Seitenstruktur hat sich geändert (kein advertSummary).")

    ads = []
    for it in items:
        attrs = {a["name"]: a["values"][0] for a in it["attributes"]["attribute"] if a.get("values")}
        path = attrs.get("SEO_URL", "")
        ads.append({
            "id": str(it["id"]),
            "title": attrs.get("HEADING", it.get("description", "")),
            "price": attrs.get("PRICE_FOR_DISPLAY", attrs.get("PRICE", "?")),
            "location": attrs.get("LOCATION", ""),
            "url": "https://www.willhaben.at/iad/" + path.lstrip("/") if path
                   else f"https://www.willhaben.at/iad/object?adId={it['id']}",
        })
    return ads

# ---------------------------------------------------------------
# FILTER UND KI
# ---------------------------------------------------------------

def passes_keywords(ad):
    text = ad["title"].lower()
    if MUST_CONTAIN and not any(w.lower() in text for w in MUST_CONTAIN):
        return False
    if any(w.lower() in text for w in MUST_NOT_CONTAIN):
        return False
    return True


def ai_check(ad):
    """Gibt (passt, kurzbegründung) zurück. Bei Fehlern: im Zweifel melden."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return True, ""
    prompt = (
        f"Kriterium: {AI_CRITERIA}\n\n"
        f"Anzeige: {ad['title']} | Preis: {ad['price']} | Ort: {ad['location']}\n\n"
        "Passt die Anzeige zum Kriterium? Antworte exakt im Format:\n"
        "JA oder NEIN - dann in max. 15 Wörtern: was es ist und warum es passt oder nicht"
    )
    try:
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"},
            json={"model": AI_MODEL, "max_tokens": 60,
                  "messages": [{"role": "user", "content": prompt}]},
            timeout=30,
        )
        r.raise_for_status()
        answer = r.json()["content"][0]["text"].strip()
        return answer.upper().startswith("JA"), answer
    except Exception as e:
        print("KI-Fehler:", e, file=sys.stderr)
        return True, ""

# ---------------------------------------------------------------
# BENACHRICHTIGUNG (ntfy)
# ---------------------------------------------------------------

def notify(ad, note=""):
    body = f"{ad['price']} ({ad['location']})"
    if note:
        body += f"\nKI: {note}"
    r = requests.post(
        f"https://ntfy.sh/{NTFY_TOPIC}",
        data=body.encode("utf-8"),
        headers={
            "Title": ad["title"].encode("utf-8").decode("latin-1", "ignore"),
            "Click": ad["url"],      # Tippen öffnet die Anzeige
            "Priority": "high",
        },
        timeout=30,
    )
    r.raise_for_status()

# ---------------------------------------------------------------
# HAUPTPROGRAMM
# ---------------------------------------------------------------

def main():
    seen = set(json.loads(SEEN_FILE.read_text())) if SEEN_FILE.exists() else set()
    first_run = not SEEN_FILE.exists()
    new_seen = set(seen)

    for url in SEARCH_URLS:
        try:
            ads = fetch_ads(url)
        except Exception as e:
            print("Abruf fehlgeschlagen:", e, file=sys.stderr)
            continue

        for ad in ads:
            if ad["id"] in seen:
                continue
            new_seen.add(ad["id"])
            if first_run:          # beim ersten Lauf nur merken, nicht melden
                continue
            if not passes_keywords(ad):
                continue
            note = ""
            if USE_AI:
                ok, note = ai_check(ad)
                if not ok:
                    continue
            print(f"Neu: {ad['title']} - {ad['price']} - {ad['url']}")
            try:
                notify(ad, note)
            except Exception as e:
                print("Benachrichtigung fehlgeschlagen:", e, file=sys.stderr)

    # nur die letzten 5000 IDs behalten
    SEEN_FILE.write_text(json.dumps(list(new_seen)[-5000:]))


if __name__ == "__main__":
    main()

# ---------------------------------------------------------------
# CRON-BEISPIEL (alle 10 Minuten), mit "crontab -e" eintragen:
#
# */10 * * * * /usr/bin/python3 /pfad/willhaben_agent.py
# (mit KI: ANTHROPIC_API_KEY=... davorsetzen)
# ---------------------------------------------------------------
