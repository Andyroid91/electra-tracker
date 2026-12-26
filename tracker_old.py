import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from playwright.sync_api import sync_playwright

# Remplacez par l'URL exacte de votre station si vous en ciblez une précise
#URL = "https://stations.go-electra.com/fr/"
URL = "https://stations.go-electra.com/fr/evry-courcouronnes-cc-le-spot-evry"
OUT = Path("039.json")

data = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {"slots": []}

if not OUT.exists():
    OUT.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

# Heure française (Europe/Paris) pour ne pas avoir de décalage UTC
now = datetime.now(ZoneInfo("Europe/Paris"))
jours = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]
jour = jours[now.weekday()]
heure = now.strftime("%H:00")

with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page()
    page.goto(URL, wait_until="networkidle", timeout=30000)
    texte = page.inner_text("body")
    browser.close()

if "0,39" in texte or "0.39" in texte:
    slot = {"jour": jour, "heure": heure}
    if slot not in data["slots"]:
        data["slots"].append(slot)
        OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
