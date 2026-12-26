import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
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

ACCEPT_LABELS = ("OK!", "Tout accepter", "Accepter", "Accepter tout")


# --------------------------------------------------
# CHARGEMENT DE L'HISTORIQUE
# --------------------------------------------------

def load_history(path: Path) -> dict:
    if not path.exists():
        return {"slots": []}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"slots": []}
    if not isinstance(payload, dict) or not isinstance(payload.get("slots"), list):
        return {"slots": []}
    return payload


# --------------------------------------------------
# OUTILS
# --------------------------------------------------

def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def get_date(day_name: str, day_number: int, today) -> str:
    weekday = DAYS[day_name]
    for offset in range(8):
        candidate = today + timedelta(days=offset)
        if candidate.weekday() == weekday and candidate.day == day_number:
            return candidate.strftime("%Y-%m-%d")
    raise ValueError(f"Date introuvable : {day_name} {day_number}")


def save_debug(page, name: str) -> None:
    try:
        page.screenshot(path=name, full_page=True)
        print(f"Capture enregistrée : {name}")
    except Exception as error:
        print(f"Impossible de créer la capture {name} : {error}")


def dismiss_axeptio(page, wait_ms: int = 1500) -> None:
    """Ferme le bandeau Axeptio s'il est présent (page principale ou iframe)."""
    overlay = page.locator("#axeptio_overlay")
    if overlay.count() == 0:
        return

    # Laisser un court instant si le SDK vient de s'injecter
    page.wait_for_timeout(min(wait_ms, 800))

    scopes = [page, *page.frames]
    clicked = False

    for scope in scopes:
        for label in ACCEPT_LABELS:
            try:
                btn = scope.get_by_role("button", name=re.compile(rf"^\s*{re.escape(label)}\s*$", re.I))
                if btn.count() > 0 and btn.first.is_visible():
                    btn.first.click(force=True, timeout=5000)
                    clicked = True
                    break
            except Exception:
                continue
        if clicked:
            break

    if clicked:
        page.wait_for_timeout(1000)

    # Si l'overlay intercepte toujours les événements, on le neutralise en dernier recours
    try:
        still_blocking = page.evaluate("""
            () => {
                const el = document.querySelector('#axeptio_overlay');
                if (!el) return false;
                const rect = el.getBoundingClientRect();
                const style = getComputedStyle(el);
                const visible = style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
                if (!visible) return false;
                el.style.pointerEvents = 'none';
                el.style.display = 'none';
                const badge = document.querySelector('.axeptio_mount');
                if (badge) badge.style.pointerEvents = 'none';
                return true;
            }
        """)
        if still_blocking:
            print("  Overlay Axeptio neutralisé pour débloquer les clics.")
    except Exception:
        pass


def safe_click(page, locator, description: str, timeout: int = 15000) -> None:
    """Clique sur un locator en gérant l'apparition tardive d'Axeptio."""
    dismiss_axeptio(page, wait_ms=400)
    try:
        locator.scroll_into_view_if_needed(timeout=timeout)
        locator.click(timeout=timeout)
        return
    except PlaywrightTimeoutError as err:
        if "axeptio_overlay" in str(err):
            print(f"  Clic intercepté par Axeptio sur {description}, nouvelle tentative...")
            dismiss_axeptio(page, wait_ms=1000)
            locator.click(force=True, timeout=timeout)
            return
        raise


def find_power_button(page, power: str):
    candidates = page.locator('button, [role="button"], [role="tab"]').filter(
        has_text=re.compile(rf"^\s*{re.escape(power)}\s*$")
    )
    count = candidates.count()
    for i in range(count):
        ctrl = candidates.nth(i)
        if ctrl.is_visible():
            return ctrl
    return None


def click_day(page, label: str) -> None:
    dismiss_axeptio(page, wait_ms=400)

    target = page.locator('button, [role="button"], [role="tab"], a').filter(
        has_text=re.compile(rf"^\s*{re.escape(label)}\s*$")
    )
    if target.count() > 0:
        for i in range(target.count()):
            el = target.nth(i)
            if el.is_visible():
                safe_click(page, el, f"jour {label}")
                page.wait_for_timeout(1200)
                print(f"  Clic effectué sur {label} (locator)")
                return

    result = page.evaluate(
        """(label) => {
            const norm = t => (t || '').replace(/\\s+/g, ' ').trim();
            const isVisible = el => {
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
            };
            const matches = [...document.querySelectorAll('button, [role="button"], [role="tab"], a, div, span')]
                .filter(el => isVisible(el) && norm(el.innerText) === label)
                .sort((a, b) => a.querySelectorAll('*').length - b.querySelectorAll('*').length);
            if (!matches.length) return { ok: false };
            matches[0].scrollIntoView({ block: 'center' });
            matches[0].click();
            return { ok: true, tag: matches[0].tagName };
        }""",
        label,
    )
    if not result.get("ok"):
        raise RuntimeError(f"Impossible de cliquer sur {label}")

    page.wait_for_timeout(1200)
    print(f"  Clic effectué sur {label} ({result['tag']})")


def extract_slots(page) -> list[dict]:
    text = normalize(page.locator("body").inner_text())
    pattern = re.compile(
        r"(\d{2}:\d{2})\s*[-–]\s*(\d{2}:\d{2})\s+(\d+[,.]\d{2})\s*€\s*/\s*kWh",
        re.IGNORECASE,
    )
    results = []
    seen = set()
    for start, end, raw_price in pattern.findall(text):
        price = float(raw_price.replace(",", "."))
        if abs(price - TARGET_PRICE) < 0.001:
            key = (start, end, price)
            if key not in seen:
                seen.add(key)
                results.append({"debut": start, "fin": end, "prix": price})
    return results


# --------------------------------------------------
# SCRAPING ELECTRA
# --------------------------------------------------

def main() -> None:
    data = load_history(OUT)
    today = datetime.now(TZ).date()
    observed_at = datetime.now(TZ).isoformat()
    new_slots = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(locale="fr-FR", timezone_id="Europe/Paris")
        page = context.new_page()
        page.set_default_timeout(20000)

        print("Ouverture de la station Electra...")
        try:
            page.goto(URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_load_state("networkidle", timeout=20000)
        except PlaywrightTimeoutError:
            print("Avertissement : networkidle incomplet, poursuite de l'analyse.")

        page.wait_for_timeout(2500)
        dismiss_axeptio(page, wait_ms=2000)

        try:
            body_text = page.locator("body").inner_text()
            day_pattern = re.compile(r"\b(Sam|Dim|Lun|Mar|Mer|Jeu|Ven)\s+(\d{1,2})\b")

            days_to_visit = []
            detected = set()
            for day_name, day_num_str in day_pattern.findall(body_text):
                day_number = int(day_num_str)
                label = f"{day_name} {day_number}"
                if label in detected:
                    continue
                detected.add(label)
                days_to_visit.append({
                    "label": label,
                    "jour": day_name,
                    "date": get_date(day_name, day_number, today),
                })

            print("\nJours détectés :")
            for day in days_to_visit:
                print(f"  {day['label']} -> {day['date']}")

            if len(days_to_visit) != 7:
                save_debug(page, "electra_debug.png")
                raise RuntimeError(f"7 jours attendus, {len(days_to_visit)} détectés.")

            for day in days_to_visit:
                print(f"\nJour : {day['label']}")
                try:
                    click_day(page, day["label"])
                except Exception:
                    save_debug(page, "electra_debug_day.png")
                    raise

                for power in POWERS:
                    print(f"  Puissance : {power}")
                    power_button = find_power_button(page, power)
                    if power_button is None:
                        print(f"  ATTENTION : bouton {power} introuvable.")
                        save_debug(page, "electra_debug_power.png")
                        continue

                    try:
                        safe_click(page, power_button, f"puissance {power}")
                    except Exception:
                        save_debug(page, "electra_debug_power_click.png")
                        raise

                    page.wait_for_timeout(1200)
                    slots = extract_slots(page)
                    print(f"  Créneaux à 0,39 € trouvés : {len(slots)}")

                    for slot in slots:
                        record = {
                            "jour": day["label"],
                            "date": day["date"],
                            "puissance": power,
                            "debut": slot["debut"],
                            "fin": slot["fin"],
                            "prix": slot["prix"],
                            "observe_le": observed_at,
                        }
                        new_slots.append(record)
                        print(f"    TROUVÉ : {slot['debut']} - {slot['fin']} : 0,39 €/kWh")
        finally:
            browser.close()

    existing_keys = {
        (s.get("date"), s.get("puissance"), s.get("debut"), s.get("fin"), s.get("prix"))
        for s in data["slots"]
    }

    added = 0
    for slot in new_slots:
        key = (slot["date"], slot["puissance"], slot["debut"], slot["fin"], slot["prix"])
        if key not in existing_keys:
            data["slots"].append(slot)
            existing_keys.add(key)
            added += 1

    data["slots"].sort(
        key=lambda s: (s.get("date", ""), s.get("puissance", ""), s.get("debut", ""))
    )

    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n--------------------------------")
    print("SCRAPING TERMINE")
    print("--------------------------------")
    print(f"Créneaux détectés : {len(new_slots)}")
    print(f"Nouveaux créneaux : {added}")
    print(f"Total historique : {len(data['slots'])}")
    print(f"Fichier : {OUT}")


if __name__ == "__main__":
    main()
