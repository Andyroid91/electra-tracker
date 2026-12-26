
import json
import re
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
    """Recherche un bouton visible par son texte."""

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


def click_day(page, label):
    """
    Clique sur un jour dans le DOM.
    Fonctionne également si le jour est dans un div ou un span.
    """

    result = page.evaluate("""
        (label) => {

            const normalize = text =>
                (text || '').replace(/\\s+/g, ' ').trim();

            const elements = [
                ...document.querySelectorAll(
                    'button, [role="button"], [role="tab"], ' +
                    'a, div, span'
                )
            ];

            const matches = elements.filter(
                element =>
                    normalize(element.innerText) === label
            );

            if (!matches.length) {
                return {
                    success: false,
                    reason: 'Jour introuvable dans le DOM'
                };
            }

            // Privilégier l'élément le plus petit
            matches.sort((a, b) => {
                return a.querySelectorAll('*').length -
                       b.querySelectorAll('*').length;
            });

            const target = matches[0];

            // Le clic remonte dans le DOM grâce au bubbling
            target.click();

            return {
                success: true,
                tag: target.tagName,
                className: target.className?.toString() || ''
            };
        }
    """, label)

    if not result["success"]:
        raise RuntimeError(
            f"Impossible de cliquer sur {label} : "
            f"{result['reason']}"
        )

    print(
        f"  Clic effectué sur {label} "
        f"({result['tag']})"
    )

    page.wait_for_timeout(2000)


def extract_slots(page):
    """Extrait les plages horaires facturées 0,39 €/kWh."""

    text = normalize(page.locator("body").inner_text())

    pattern = re.compile(
        r"(\d{2}:\d{2})\s*[-–]\s*"
        r"(\d{2}:\d{2})\s+"
        r"(\d+[,.]\d{2})\s*€\s*/\s*kWh",
        re.IGNORECASE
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


def save_debug(page, name):
    """Enregistre une capture pour analyser les erreurs."""

    try:
        page.screenshot(
            path=name,
            full_page=True
        )
        print(f"Capture enregistrée : {name}")
    except Exception as error:
        print(f"Impossible de créer la capture : {error}")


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

    try:

        page.goto(
            URL,
            wait_until="networkidle",
            timeout=60000
        )

        page.wait_for_timeout(5000)


        # ------------------------------------------
        # GESTION DU CONSENTEMENT AXEPTIO
        # ------------------------------------------
        
        print("Vérification du consentement Axeptio...")
        
        try:
            axeptio = page.locator("#axeptio_overlay")
        
            if axeptio.count() > 0 and axeptio.is_visible():
        
                print("Fenêtre Axeptio détectée.")
        
                accept_button = page.get_by_text(
                    "OK!",
                    exact=True
                )
        
                accept_button.click(
                    force=True,
                    timeout=10000
                )
        
                page.wait_for_timeout(3000)
        
                if axeptio.is_visible():
                    raise RuntimeError(
                        "La fenêtre Axeptio est toujours visible."
                    )
        
                print("Consentement accepté.")
        
            else:
                print("Aucune fenêtre Axeptio visible.")
        
        except Exception as error:
        
            page.screenshot(
                path="electra_cookie_debug.png",
                full_page=True
            )
        
            raise RuntimeError(
                    f"Impossible de traiter Axeptio : {error}"
            )

        # ------------------------------------------
        # DETECTION DES 7 JOURS
        # ------------------------------------------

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

        print("\nJours détectés :")

        for day in days_to_visit:

            print(
                f"  {day['label']} -> {day['date']}"
            )

        if len(days_to_visit) != 7:

            save_debug(page, "electra_debug.png")

            raise RuntimeError(
                f"7 jours attendus, "
                f"{len(days_to_visit)} détectés."
            )

        print("\n7 jours identifiés.")

        # ------------------------------------------
        # PARCOURS DES JOURS
        # ------------------------------------------

        for day in days_to_visit:

            print(
                f"\nJour : {day['label']}"
            )

            try:

                click_day(
                    page,
                    day["label"]
                )

            except Exception:

                save_debug(
                    page,
                    "electra_debug_day.png"
                )

                raise

            # --------------------------------------
            # PARCOURS DES PUISSANCES
            # --------------------------------------

            for power in POWERS:

                print(
                    f"  Puissance : {power}"
                )

                power_button = find_control(
                    page,
                    power
                )

                if power_button is None:

                    print(
                        f"  ATTENTION : bouton "
                        f"{power} introuvable."
                    )

                    save_debug(
                        page,
                        "electra_debug_power.png"
                    )

                    continue

                power_button.click()

                page.wait_for_timeout(2000)

                # ----------------------------------
                # EXTRACTION DES TARIFS
                # ----------------------------------

                slots = extract_slots(page)

                print(
                    f"  Créneaux à 0,39 € trouvés : "
                    f"{len(slots)}"
                )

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
                        f"    TROUVÉ : "
                        f"{slot['debut']} - "
                        f"{slot['fin']} : "
                        f"0,39 €/kWh"
                    )

    finally:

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


# ----------------------------------------------
# TRI DE L'HISTORIQUE
# ----------------------------------------------

data["slots"].sort(
    key=lambda s: (
        s.get("date", ""),
        s.get("puissance", ""),
        s.get("debut", "")
    )
)


# ----------------------------------------------
# ECRITURE JSON
# ----------------------------------------------

OUT.write_text(
    json.dumps(
        data,
        ensure_ascii=False,
        indent=2
    ),
    encoding="utf-8"
)


# --------------------------------------------------
# BILAN
# --------------------------------------------------

print("\n--------------------------------")
print("SCRAPING TERMINE")
print("--------------------------------")

print(
    f"Créneaux détectés : {len(new_slots)}"
)

print(
    f"Nouveaux créneaux : {added}"
)

print(
    f"Total historique : {len(data['slots'])}"
)

print(
    f"Fichier : {OUT}"
)
