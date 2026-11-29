#!/usr/bin/env python3
"""
Iberdrola töltőpont-figyelő – Parking Santísimo Cristo del Mar, Xàbia.

Percenként lekérdezi az Iberdrola nyilvános (nem hivatalos) app-API-ját, és
push-értesítést küld (ntfy, opcionálisan Telegram), amikor a figyelt
töltőponton 0 szabad helyről legalább 1 szabad lesz.

Csak a Python standard könyvtárát használja.
"""

import json
import re
import os
import secrets
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------- beállítások
NAME_FILTER = os.environ.get("NAME_FILTER", "CRISTO DEL MAR")
CUPR_IDS = [int(x) for x in os.environ.get("CUPR_IDS", "").split(",") if x.strip()]
CENTER_LAT = float(os.environ.get("CENTER_LAT", "38.7951"))
CENTER_LON = float(os.environ.get("CENTER_LON", "0.1792"))
SEARCH_RADIUS = float(os.environ.get("SEARCH_RADIUS", "0.03"))  # fok, ~3 km

LOOP_MINUTES = float(os.environ.get("LOOP_MINUTES", "14"))
POLL_SECONDS = int(os.environ.get("POLL_SECONDS", "60"))
ACTIVE_HOURS = os.environ.get("ACTIVE_HOURS", "07-23")  # helyi idő, "" = egész nap
TZ = ZoneInfo(os.environ.get("TZ_NAME", "Europe/Madrid"))

NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
# Kattintásra: iPhone-os "Iberdrola" parancs (Shortcuts) -> megnyitja a Movilidad Iberdrola appot
CLICK_URL = os.environ.get("CLICK_URL", "shortcuts://run-shortcut?name=Iberdrola")
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

FAIL_RUNS = int(os.environ.get("FAIL_RUNS", "3"))
STATE_FILE = os.environ.get("STATE_FILE", "state/state.json")
APP_VERSION = os.environ.get("IBERDROLA_APP_VERSION", "4.36.7")
WEB = "https://www.iberdrola.es/o/webclipb/iberdrola/puntosrecargacontroller"
DEVICE_ID = os.environ.get("DEVICE_ID") or secrets.token_hex(8)


def log(msg):
    print(f"[{datetime.now(TZ):%H:%M:%S}] {msg}", flush=True)


def norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).upper()


# ---------------------------------------------------------------- HTTP
def post_json(url, payload, headers, timeout=20):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers=headers, method="POST"
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def web_headers():
    return {
        "Content-Type": "application/json; charset=UTF-8",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Origin": "https://www.iberdrola.es",
        "Referer": "https://www.iberdrola.es/movilidad-electrica/productos/puntos-de-recarga",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
    }


# ---------------------------------------------------------------- Iberdrola
def list_web():
    """iberdrola.es: töltőpontok listája a középpont körüli téglalapban."""
    payload = {"dto": {
        "chargePointTypesCodes": ["P", "R", "I", "N"], "socketStatus": [],
        "advantageous": False, "connectorsType": [], "loadSpeed": [],
        "latitudeMax": CENTER_LAT + SEARCH_RADIUS, "latitudeMin": CENTER_LAT - SEARCH_RADIUS,
        "longitudeMax": CENTER_LON + SEARCH_RADIUS, "longitudeMin": CENTER_LON - SEARCH_RADIUS,
    }, "language": "es"}
    data = post_json(f"{WEB}/getListarPuntosRecarga", payload, web_headers())
    return data.get("entidad") or []


def cp_name(cp):
    return (cp.get("locationData") or {}).get("cuprName") or cp.get("cuprName") or ""


def cp_cupr(cp):
    return (cp.get("locationData") or {}).get("cuprId") or cp.get("cuprId")


def find_cupr_ids():
    """Megkeresi a NAME_FILTER-re illő töltőpontokat a középpont körül."""
    items = list_web()
    log(f"{len(items)} töltőpont a környéken:")
    if items:
        log(f"   (mezők: {sorted(items[0].keys())})")
    found = []
    for cp in items:
        cid, name = cp_cupr(cp), cp_name(cp)
        status = (cp.get("cpStatus") or {}).get("statusCode", "?")
        log(f"   cuprId={str(cid):<8} cpId={str(cp.get('cpId')):<8} {status:<12} {name}")
        if norm(NAME_FILTER) in norm(name) and cid not in [c for c, _ in found]:
            found.append((cid, name))
    return found


def socket_status_web(cupr_ids):
    """iberdrola.es: csatlakozónkénti állapot cuprId alapján."""
    data = post_json(f"{WEB}/getDatosPuntoRecarga",
                     {"dto": {"cuprId": cupr_ids}, "language": "es"}, web_headers())
    out = []
    for cp in data.get("entidad", []):
        name = cp_name(cp)
        for ls in cp.get("logicalSocket", []):
            code = (ls.get("physicalSocket") or [{}])[0].get("physicalSocketCode")
            st = (ls.get("status") or {}).get("statusCode", "UNKNOWN")
            out.append((name, code, st))
    return out


def socket_status_list(cupr_ids):
    """Tartalék: a lista végpont töltőoszlop-szintű állapota."""
    out = []
    for cp in list_web():
        if cp_cupr(cp) in cupr_ids:
            out.append((cp_name(cp), cp.get("cpId"),
                        (cp.get("cpStatus") or {}).get("statusCode", "UNKNOWN")))
    return out


def socket_status(cupr_ids):
    try:
        res = socket_status_web(cupr_ids)
        if res:
            return res
        log("Részletes végpont üres választ adott, tartalék: lista végpont")
    except Exception as e:  # noqa: BLE001
        log(f"Részletes végpont hiba: {e} – tartalék: lista végpont")
    return socket_status_list(cupr_ids)


# ---------------------------------------------------------------- értesítés
def notify(title, text):
    if NTFY_TOPIC:
        try:
            post_json("https://ntfy.sh/", {
                "topic": NTFY_TOPIC, "title": title, "message": text,
                "priority": 4, "tags": ["zap"],
                "click": CLICK_URL,
                "actions": [{"action": "view", "label": "Térkép",
                             "url": f"https://maps.google.com/?q={CENTER_LAT},{CENTER_LON}"}],
            }, {"Content-Type": "application/json"})
            log("ntfy értesítés elküldve")
        except Exception as e:  # noqa: BLE001
            log(f"ntfy hiba: {e}")
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        try:
            post_json(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
                      {"chat_id": TELEGRAM_CHAT_ID, "text": f"{title}\n{text}"},
                      {"Content-Type": "application/json"})
            log("Telegram értesítés elküldve")
        except Exception as e:  # noqa: BLE001
            log(f"Telegram hiba: {e}")


def describe(sockets, free, total):
    """Értesítés címe és szövege: pontos szám + oszloponkénti bontás."""
    per_post = {}
    for name, _code, st in sockets:
        m = re.search(r"(\d+)\s*$", name or "")
        post = m.group(1) if m else (name or "?")
        per_post.setdefault(post, 0)
        if st == "AVAILABLE":
            per_post[post] += 1
    title = f"⚡ {free} szabad hely a 8-ból – Cristo del Mar" if total == 8 else f"⚡ {free} szabad hely ({free}/{total})"
    lines = [f"Most {free} szabad hely van a {total}-ból."]
    for post in sorted(per_post, key=lambda x: (len(x), x)):
        if per_post[post]:
            lines.append(f"• {post}. oszlop: {per_post[post]} szabad")
    lines.append(f"({datetime.now(TZ):%H:%M})")
    return title, "\n".join(lines)


def in_active_hours():
    if not ACTIVE_HOURS:
        return True
    start, end = (int(x) for x in ACTIVE_HOURS.split("-"))
    h = datetime.now(TZ).hour
    return start <= h < end if start < end else (h >= start or h < end)


# ---------------------------------------------------------------- állapot
def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_FILE) or ".", exist_ok=True)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- fő ciklus
def main():
    state = load_state()
    ids = CUPR_IDS or state.get("cupr_ids") or []
    if not ids:
        found = find_cupr_ids()
        if not found:
            log(f"Nem találtam '{NAME_FILTER}' nevű töltőt. Állítsd be a CUPR_IDS-t a fenti listából.")
            sys.exit(1)
        ids = [cid for cid, _ in found]
        log(f"Figyelt pont(ok): {found}")
        state["cupr_ids"] = ids
        save_state(state)

    if "--test" in sys.argv:
        notify("⚡ Teszt – Iberdrola figyelő", "Ha ezt látod, az értesítés működik.")

    deadline = time.time() + LOOP_MINUTES * 60
    errors = 0
    ok_reads = 0
    while True:
        try:
            sockets = socket_status(ids)
            errors = 0
            ok_reads += 1
            free = sum(1 for _, _, st in sockets if st == "AVAILABLE")
            total = len(sockets)
            codes = ", ".join(f"{c}:{s}" for _, c, s in sockets)
            log(f"Szabad: {free}/{total}  [{codes}]")

            prev = state.get("free")
            # Értesítés, ha nőtt a szabad helyek száma (0 -> 1, 1 -> 2, ...)
            if free > 0 and (prev is None or free > prev):
                if in_active_hours():
                    title, text = describe(sockets, free, total)
                    notify(title, text)
                else:
                    log("Szabad hely van, de csendes időszak – nincs értesítés.")
            state["free"] = free
            state["updated"] = datetime.now(TZ).isoformat(timespec="seconds")
            save_state(state)
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as e:
            errors += 1
            log(f"Lekérdezési hiba ({errors}): {e}")
            if errors == 5:
                log("5 egymást követő hiba – valószínű átmeneti tiltás, tovább próbálkozom.")

        if time.time() + POLL_SECONDS > deadline:
            break
        time.sleep(POLL_SECONDS)

    # Az Iberdrola időnként pár percre letilt egy-egy GitHub-szervert (403).
    # Csak akkor jelzünk hibát (és jön GitHub-levél), ha egymás után
    # FAIL_RUNS kör egyáltalán nem kapott adatot (kb. 45 perc kiesés).
    if ok_reads:
        state["failed_runs"] = 0
    else:
        state["failed_runs"] = state.get("failed_runs", 0) + 1
        log(f"Ebben a körben nem jött adat ({state['failed_runs']}. egymás utáni ilyen kör).")
    save_state(state)
    if state["failed_runs"] >= FAIL_RUNS:
        log(f"{FAIL_RUNS} egymás utáni kör adat nélkül – hibajelzés.")
        sys.exit(1)


if __name__ == "__main__":
    main()
