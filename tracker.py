
import json
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

URL = (
    "https://stations.go-electra.com/fr/"
    "evry-courcouronnes-cc-le-spot-evry"
)

OUT = Path("039.json")
TZ = ZoneInfo("Europe/Paris")

POWERS = ["300 kW", "22 kW"]
TARGET_PRICE = 0.39

DAYS = {
    "Lun": 0,
    "Mar": 1,
    "Mer": 2,
    "Jeu": 3,
    "Ven": 4,
    "Sam": 5,
    "Dim": 6,
}

# --------------------------------------------------
# CHARGEMENT DE L'HISTORIQUE
# --------------------------------------------------

if OUT.exists():
    data = json.loads(OUT.read_text(encoding="utf-8"))
else:
    data = {"slots": []}

if "slots" not in data:
    data["slots"] = []

# --------------------------------------------------
# OUTILS
# --------------------------------------------------

def normalize(text):
    return re.sub(r"\s+", " ", text).strip()


def get_date(day_name, day_number, today):
    """Retrouve la date correspondant au jour affiché."""

    weekday = DAYS[day_name]

    for offset in range(7):
        candidate = today + timedelta(days=offset)

        if (
            candidate.weekday() == weekday
            and candidate.day == day_number
        ):
            return candidate.strftime("%Y-%m-%d")

    raise ValueError(
        f"Date introuvable : {day_name} {day_number}"
    )


def find_control(page, expected):
    """Recherche un bouton par son texte."""

    controls = page.locator(
        'button, [role="button"], [role="tab"]'
    )

    for i in range(controls.count()):
        control = controls.nth(i)

        if not control.is_visible():
            continue

        label = normalize(control.inner_text())

        if label == expected:
            return control

    return None


def extract_slots(page):
    """Extrait les plages horaires et leurs tarifs."""

    text = normalize(page.locator("body").inner_text())

    pattern = re.compile(
        r"(\d{2}:\d{2})\s*-\s*"
        r"(\d{2}:\d{2})\s+"
        r"(\d+[,.]\d{2})\s*€\s*/\s*kWh"
    )

    results = []

    for match in pattern.finditer(text):
        start, end, price = match.groups()

        price = float(price.replace(",", "."))

        if abs(price - TARGET_PRICE) < 0.001:
            results.append({
                "debut": start,
                "fin": end,
                "prix": price
            })

    return results


# --------------------------------------------------
# SCRAPING ELECTRA
# --------------------------------------------------

today = datetime.now(TZ).date()
observed_at = datetime.now(TZ).isoformat()

new_slots = []

with sync_playwright() as p:

    browser = p.chromium.launch(headless=True)

    page = browser.new_page(
        locale="fr-FR",
        timezone_id="Europe/Paris"
    )

    print("Ouverture de la station Electra...")

    page.goto(
        URL,
        wait_until="networkidle",
        timeout=60000
    )

    page.wait_for_timeout(5000)

    # Vérification du chargement des tarifs
    if "Chargement des tarifs" in page.locator("body").inner_text():
        page.wait_for_timeout(5000)

    # Récupération des boutons correspondant aux jours
    
    # ----------------------------------------------
    # GESTION DU CONSENTEMENT AUX COOKIES
    # ----------------------------------------------

    try:
        page.get_by_role(
            "button",
            name=re.compile(r"^OK!$", re.I)
        ).click(timeout=3000)

        print("Consentement cookies accepté.")
        page.wait_for_timeout(2000)

    except Exception:
        print("Pas de fenêtre de consentement à accepter.")

    # ----------------------------------------------
    # DETECTION DES 7 JOURS
    # ----------------------------------------------

    body_text = page.locator("body").inner_text()

    pattern = re.compile(
        r"\b(Sam|Dim|Lun|Mar|Mer|Jeu|Ven)"
        r"\s+(\d{1,2})\b"
    )

    days_to_visit = []
    detected = set()

    for match in pattern.finditer(body_text):

        day_name = match.group(1)
        day_number = int(match.group(2))

        label = f"{day_name} {day_number}"

        if label in detected:
            continue

        detected.add(label)

        days_to_visit.append({
            "label": label,
            "jour": day_name,
            "date": get_date(
                day_name,
                day_number,
                today
            )
        })

    print("Jours détectés :")

    for day in days_to_visit:
        print(f"  {day['label']} -> {day['date']}")

    if len(days_to_visit) != 7:

        page.screenshot(
            path="electra_debug.png",
            full_page=True
        )

        raise RuntimeError(
            f"7 jours attendus, "
            f"{len(days_to_visit)} détectés."
        )

    print("7 jours identifiés.")


    # Parcours des jours
    for day in days_to_visit:

        print(f"\nJour : {day['label']}")

        day_button = find_control(
            page,
            day["label"]
        )

        if day_button is None:
            raise RuntimeError(
                f"Bouton introuvable : {day['label']}"
            )

        day_button.click()
        page.wait_for_timeout(1500)

        # Parcours des puissances
        for power in POWERS:

            print(f"  Puissance : {power}")

            power_button = find_control(
                page,
                power
            )

            if power_button is None:
                print(
                    f"  ATTENTION : bouton {power} introuvable."
                )
                continue

            power_button.click()
            page.wait_for_timeout(1500)

            slots = extract_slots(page)

            for slot in slots:

                record = {
                    "jour": day["label"],
                    "date": day["date"],
                    "puissance": power,
                    "debut": slot["debut"],
                    "fin": slot["fin"],
                    "prix": slot["prix"],
                    "observe_le": observed_at
                }

                new_slots.append(record)

                print(
                    f"  TROUVÉ : {slot['debut']} - "
                    f"{slot['fin']} : 0,39 €/kWh"
                )

    browser.close()

# --------------------------------------------------
# ENREGISTREMENT SANS DOUBLONS
# --------------------------------------------------

existing_keys = {
    (
        s.get("date"),
        s.get("puissance"),
        s.get("debut"),
        s.get("fin"),
        s.get("prix")
    )
    for s in data["slots"]
}

added = 0

for slot in new_slots:

    key = (
        slot["date"],
        slot["puissance"],
        slot["debut"],
        slot["fin"],
        slot["prix"]
    )

    if key not in existing_keys:
        data["slots"].append(slot)
        existing_keys.add(key)
        added += 1

data["slots"].sort(
    key=lambda s: (
        s.get("date", ""),
        s.get("puissance", ""),
        s.get("debut", "")
    )
)

# Toujours créer le fichier JSON
OUT.write_text(
    json.dumps(data, ensure_ascii=False, indent=2),
    encoding="utf-8"
)

print("\n--------------------------------")
print("SCRAPING TERMINE")
print("--------------------------------")
print(f"Créneaux détectés : {len(new_slots)}")
print(f"Nouveaux créneaux : {added}")
print(f"Total historique : {len(data['slots'])}")
print(f"Fichier : {OUT}")
