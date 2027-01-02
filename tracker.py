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

STATIONS = {
    "Évry-Courcouronnes": (
        "https://stations.go-electra.com/fr/"
        "evry-courcouronnes-cc-le-spot-evry"
    ),
    "Courcouronnes Del Arte": (
        "https://stations.go-electra.com/fr/courcouronnes-del-arte"
    ),
    "Évry Novotel": (
        "https://stations.go-electra.com/fr/evry-courcouronnes-novotel"
    ),
    "Corbeil-DiscountCenter": (
        "https://stations.go-electra.com/fr/corbeil-essonnes-discount-center"
    ),
   "Viry-Chatillon ELeclrec": (
        "https://stations.go-electra.com/fr/viry-chatillon-e-leclerc"
    ),
}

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
# OUTILS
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


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def get_date(day_name: str, day_number: int, today) -> str:
    weekday = DAYS[day_name]
    for offset in range(-1, 8):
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


def dismiss_axeptio(page, wait_ms: int = 1200) -> None:
    if page.locator("#axeptio_overlay").count() == 0:
        return

    page.wait_for_timeout(min(wait_ms, 800))

    clicked = False
    for scope in [page, *page.frames]:
        for label in ACCEPT_LABELS:
            try:
                btn = scope.get_by_role(
                    "button",
                    name=re.compile(rf"^\s*{re.escape(label)}\s*$", re.I),
                )
                if btn.count() > 0 and btn.first.is_visible():
                    btn.first.click(force=True, timeout=5000)
                    clicked = True
                    break
            except Exception:
                continue
        if clicked:
            break

    if clicked:
        page.wait_for_timeout(800)

    try:
        neutralized = page.evaluate(
            """() => {
                const el = document.querySelector('#axeptio_overlay');
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                if (r.width === 0 || r.height === 0 || s.display === 'none' || s.visibility === 'hidden') {
                    return false;
                }
                el.style.pointerEvents = 'none';
                el.style.display = 'none';
                const mount = document.querySelector('.axeptio_mount');
                if (mount) mount.style.pointerEvents = 'none';
                return true;
            }"""
        )
        if neutralized:
            print("  Overlay Axeptio neutralisé.")
    except Exception:
        pass


def safe_click(page, locator, description: str, timeout: int = 15000) -> None:
    dismiss_axeptio(page, wait_ms=400)
    try:
        locator.scroll_into_view_if_needed(timeout=timeout)
        locator.click(timeout=timeout)
    except PlaywrightTimeoutError as err:
        if "axeptio_overlay" in str(err):
            dismiss_axeptio(page, wait_ms=900)
            locator.click(force=True, timeout=timeout)
            return
        raise


def find_power_button(page, power: str):
    candidates = page.locator('button, [role="button"], [role="tab"]').filter(
        has_text=re.compile(rf"^\s*{re.escape(power)}\s*$")
    )
    for i in range(candidates.count()):
        ctrl = candidates.nth(i)
        if ctrl.is_visible():
            return ctrl
    return None


def click_day(page, label: str) -> None:
    dismiss_axeptio(page, wait_ms=400)

    targets = page.locator('button, [role="button"], [role="tab"], a').filter(
        has_text=re.compile(rf"^\s*{re.escape(label)}\s*$")
    )
    for i in range(targets.count()):
        el = targets.nth(i)
        if el.is_visible():
            safe_click(page, el, f"jour {label}")
            page.wait_for_timeout(1200)
            print(f"  Clic effectué sur {label}")
            return

    res = page.evaluate(
        """(label) => {
            const norm = t => (t || '').replace(/\\s+/g, ' ').trim();
            const isVis = el => {
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
            };
            const matches = [...document.querySelectorAll('button, [role="button"], [role="tab"], a, div, span')]
                .filter(el => isVis(el) && norm(el.innerText) === label)
                .sort((a, b) => a.querySelectorAll('*').length - b.querySelectorAll('*').length);
            if (!matches.length) return false;
            matches[0].scrollIntoView({ block: 'center' });
            matches[0].click();
            return true;
        }""",
        label,
    )
    if not res:
        raise RuntimeError(f"Impossible de cliquer sur {label}")

    page.wait_for_timeout(1200)
    print(f"  Clic effectué sur {label} (fallback)")


def extract_slots(page) -> list[dict]:
    text = normalize(page.locator("body").inner_text())
    pattern = re.compile(
        r"(\d{2}:\d{2})\s*[-–]\s*(\d{2}:\d{2})\s+(\d+[,.]\d{2})\s*€\s*/\s*kWh",
        re.IGNORECASE,
    )
    seen = set()
    results = []
    for start, end, raw_price in pattern.findall(text):
        price = float(raw_price.replace(",", "."))
        if abs(price - TARGET_PRICE) < 0.001:
            key = (start, end, price)
            if key not in seen:
                seen.add(key)
                results.append({"debut": start, "fin": end, "prix": price})
    return results


# --------------------------------------------------
# EXÉCUTION
# --------------------------------------------------

def main() -> None:
    data = load_history(OUT)
    today = datetime.now(TZ).date()
    observed_at = datetime.now(TZ).isoformat()
    new_slots = []
    refreshed = set()
    errors = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(locale="fr-FR", timezone_id="Europe/Paris")
        page = context.new_page()
        page.set_default_timeout(20000)

        try:
            for ville, url in STATIONS.items():
                station_slots, station_keys = [], set()
                try:
                    print(f"\n=== Station : {ville} ===")
                    try:
                        page.goto(url, wait_until="domcontentloaded", timeout=60000)
                        page.wait_for_load_state("networkidle", timeout=20000)
                    except PlaywrightTimeoutError:
                        print("Avertissement : networkidle incomplet.")

                    page.wait_for_timeout(2000)
                    dismiss_axeptio(page, wait_ms=1500)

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

                    if len(days_to_visit) != 7:
                        save_debug(page, f"electra_debug_{ville}.png")
                        raise RuntimeError(f"{ville} : 7 jours attendus, {len(days_to_visit)} détectés.")

                    for day in days_to_visit:
                        print(f"\nJour : {day['label']} ({day['date']})")
                        click_day(page, day["label"])

                        for power in POWERS:
                            power_button = find_power_button(page, power)
                            if power_button is None:
                                print(f"  ATTENTION : {power} introuvable.")
                                continue

                            safe_click(page, power_button, f"{ville} {power}")
                            page.wait_for_timeout(1200)

                            # Attend la grille horaire avant de la lire
                            page.wait_for_function(
                                r"""() => /\d{2}:\d{2}\s*[-–]\s*\d{2}:\d{2}\s+\d+[,.]\d{2}\s*€/
                                    .test(document.body.innerText)"""
                            )
                            station_keys.add((ville, day["date"], power))

                            for slot in extract_slots(page):
                                station_slots.append({
                                    "ville": ville,
                                    "jour": day["label"],
                                    "date": day["date"],
                                    "puissance": power,
                                    "debut": slot["debut"],
                                    "fin": slot["fin"],
                                    "prix": slot["prix"],
                                    "observe_le": observed_at,
                                })
                                print(f"  TROUVÉ : {power} {slot['debut']}-{slot['fin']} @ 0,39 €")
                except Exception as error:
                    print(f"ERREUR {ville} : {error}")
                    save_debug(page, f"electra_debug_{ville}.png")
                    errors.append(ville)
                    continue
                new_slots += station_slots
                refreshed |= station_keys
        finally:
            browser.close()

    # Si un tarif a changé, l'ancien créneau du même jour est retiré
    data["slots"] = [
        s for s in data["slots"]
        if (s.get("ville"), s.get("date"), s.get("puissance")) not in refreshed
    ]
    data["maj"] = observed_at

    existing_keys = {
        (
            s.get("ville", "Évry-Courcouronnes"),
            s.get("date"),
            s.get("puissance"),
            s.get("debut"),
            s.get("fin"),
            s.get("prix"),
        )
        for s in data["slots"]
    }

    added = 0
    for slot in new_slots:
        key = (
            slot["ville"],
            slot["date"],
            slot["puissance"],
            slot["debut"],
            slot["fin"],
            slot["prix"],
        )
        if key not in existing_keys:
            data["slots"].append(slot)
            existing_keys.add(key)
            added += 1

    data["slots"].sort(
        key=lambda s: (
            s.get("ville", ""),
            s.get("date", ""),
            s.get("puissance", ""),
            s.get("debut", ""),
        )
    )

    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nTerminé : {len(new_slots)} détectés, {added} ajoutés, total {len(data['slots'])}.")
    if errors:
        raise SystemExit(f"Stations en échec : {', '.join(errors)}")


if __name__ == "__main__":
    main()
