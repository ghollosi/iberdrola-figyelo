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
ACTIVE_HOURS = os.environ.get("ACTIVE_HOURS", "07-23")  # helyi idő, "" = egész nap.
# Ezen kívül a figyelő NEM kérdez le és nem is értesít (kíméli az Iberdrola-szervert).
TZ = ZoneInfo(os.environ.get("TZ_NAME", "Europe/Madrid"))

NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
# Kattintásra: iPhone-os "Iberdrola" parancs (Shortcuts) -> megnyitja a Movilidad Iberdrola appot
CLICK_URL = os.environ.get("CLICK_URL", "shortcuts://run-shortcut?name=Iberdrola")
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

FAIL_RUNS = int(os.environ.get("FAIL_RUNS", "3"))
STATE_FILE = os.environ.get("STATE_FILE", "state/state.json")
APP_VERSION = os.environ.get("IBERDROLA_APP_VERSION", "4.45.0")  # 4.42 alatt a szerver 418-cal elutasít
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
EVA = "https://eva.iberdrola.com/vecomges/api/appchargepoint"
_app_version = [APP_VERSION]


def app_headers(lat, lon, version):
    return {
        "Content-Type": "application/json; charset=UTF-8",
        "Accept": "application/json",
        "Accept-Language": "es-ES",
        "Authorization": "",
        "versionApp": f"ANDROID-{version}",
        "Plataforma": "Android",
        "societyId": "1",
        "deviceid": DEVICE_ID,
        "deviceModel": "samsung-o1s-SM-G991B",
        "c-rid": "-".join(secrets.token_hex(n) for n in (3, 2, 2, 2, 5)),
        "darkMode": "0",
        "numLat": str(lat),
        "numLon": str(lon),
        "User-Agent": f"Iberdrola/{version}/Dalvik/2.1.0 (Linux; U; Android 13; SM-G991B)",
    }


def _bump(version):
    major, minor, *_ = (int(x) for x in version.split("."))
    return f"{major}.{minor + 1}.0"


def eva_post(path, payload, lat=None, lon=None):
    """Az Iberdrola app adatforrása. Ha a verziónk elavult (418), feljebb lép (max. 15 lépés)."""
    lat = CENTER_LAT if lat is None else lat
    lon = CENTER_LON if lon is None else lon
    version = _app_version[0]
    for _ in range(16):
        try:
            data = post_json(f"{EVA}/{path}", payload, app_headers(lat, lon, version))
            if version != _app_version[0]:
                log(f"App-verzió frissítve: {_app_version[0]} -> {version}")
                _app_version[0] = version
            return data
        except urllib.error.HTTPError as e:
            if e.code != 418:
                raise
            version = _bump(version)
    raise RuntimeError("Az app-adatforrás minden kipróbált verzióra 418-at ad.")


def list_eva(lat, lon, box):
    payload = {"advantageous": False, "chargePointTypesCodes": [], "connectorsType": [],
               "favoriteInd": None, "loadSpeed": [], "socketStatus": [],
               "latitudeMin": lat - box, "latitudeMax": lat + box,
               "longitudeMin": lon - box, "longitudeMax": lon + box,
               "parkingRestrictionsList": [], "tagIds": [], "chargerOperator": [], "sites": []}
    data = eva_post("listChargePoints", payload, lat, lon)
    return data if isinstance(data, list) else (data.get("entidad") or data.get("data") or [])


def list_box(lat, lon, box):
    """Töltőpontok listája (oszloponkénti állapottal): előbb iberdrola.es, ha az üres, az app adatforrása."""
    if time.time() >= _web_dead_until["list"]:
        try:
            payload = {"dto": {
                "chargePointTypesCodes": ["P", "R", "I", "N"], "socketStatus": [],
                "advantageous": False, "connectorsType": [], "loadSpeed": [],
                "latitudeMax": lat + box, "latitudeMin": lat - box,
                "longitudeMax": lon + box, "longitudeMin": lon - box,
            }, "language": "es"}
            items = post_json(f"{WEB}/getListarPuntosRecarga", payload, web_headers()).get("entidad") or []
            if items:
                return items
        except Exception:  # noqa: BLE001  (2026-12-02 óta üres választ ad)
            pass
        _web_dead_until["list"] = time.time() + WEB_RETRY_SECONDS
    return list_eva(lat, lon, box)


def list_web():
    """A figyelt környék töltőpontjai."""
    return list_box(CENTER_LAT, CENTER_LON, SEARCH_RADIUS)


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


# A kikötői oszlopok valódi sorrendje: szemből nézve balról jobbra.
# (matrica-azonosító / cpId, Iberdrola cuprId, Iberdrola-név)
POSTS = [
    (100889, 104482, "Cristo del Mar 3"),
    (100995, 104483, "Cristo del Mar 2"),
    (100997, 104484, "Cristo del Mar 1"),
    (100890, 104481, "Cristo del Mar 4"),
]
POS_BY_CUPR = {cupr: i + 1 for i, (_cp, cupr, _n) in enumerate(POSTS)}
CPID_BY_CUPR = {cupr: cp for cp, cupr, _n in POSTS}
# Rokkantaknak fenntartott hely: a jobb szélső oszlop (100890) 1-es (bal) csatlakozója.
DISABLED = (100890, "1")


def socket_status_web(cupr_ids):
    """iberdrola.es: csatlakozónkénti állapot (2026-12-01 óta üres választ ad)."""
    data = post_json(f"{WEB}/getDatosPuntoRecarga",
                     {"dto": {"cuprId": cupr_ids}, "language": "es"}, web_headers())
    out = []
    for cp in data.get("entidad", []):
        cupr = cp_cupr(cp)
        for ls in cp.get("logicalSocket", []):
            code = (ls.get("physicalSocket") or [{}])[0].get("physicalSocketCode")
            st = (ls.get("status") or {}).get("statusCode", "UNKNOWN")
            out.append({"cupr": cupr, "cp": cp.get("cpId") or CPID_BY_CUPR.get(cupr),
                        "socket": str(code) if code is not None else None, "status": st})
    return out


def socket_status_list(cupr_ids):
    """Tartalék: oszlop-szintű állapot (AVAILABLE = legalább 1 csatlakozó szabad)."""
    out = []
    for cp in list_web():
        cupr = cp_cupr(cp)
        if cupr in cupr_ids:
            out.append({"cupr": cupr, "cp": cp.get("cpId") or CPID_BY_CUPR.get(cupr), "socket": None,
                        "status": (cp.get("cpStatus") or {}).get("statusCode", "UNKNOWN")})
    return out


_web_dead_until = {"detail": 0.0, "list": 0.0}
WEB_RETRY_SECONDS = 3600  # az üres iberdrola.es végpontokat óránként egyszer próbáljuk újra


def socket_status(cupr_ids):
    """Visszaad: (rekordok, mód), ahol mód 'socket' (csatlakozónként) vagy 'post' (oszloponként)."""
    if time.time() >= _web_dead_until["detail"]:
        try:
            res = socket_status_web(cupr_ids)
            if res:
                return res, "socket"
        except Exception:  # noqa: BLE001  (a részletes végpont 2026-12-01 óta nem működik)
            pass
        _web_dead_until["detail"] = time.time() + WEB_RETRY_SECONDS
    return socket_status_list(cupr_ids), "post"


def label(rec):
    pos = POS_BY_CUPR.get(rec["cupr"], "?")
    return f"{pos}. oszlop ({rec['cp']})"


# ---------------------------------------------------------------- értesítés
def notify(title, text, priority=4, tags=("zap",)):
    if NTFY_TOPIC:
        try:
            post_json("https://ntfy.sh/", {
                "topic": NTFY_TOPIC, "title": title, "message": text,
                "priority": priority, "tags": list(tags),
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


def describe(recs, mode, free, total):
    """Értesítés címe és szövege – a valódi sorrendben (szemből, balról jobbra)."""
    now = f"({datetime.now(TZ):%H:%M})"
    order = sorted(recs, key=lambda r: (POS_BY_CUPR.get(r["cupr"], 9), r["socket"] or ""))
    lines = []
    if mode == "socket":
        disabled_free = any((r["cp"], r["socket"]) == DISABLED and r["status"] == "AVAILABLE" for r in recs)
        normal_free = free - (1 if disabled_free else 0)
        title = f"⚡ {free} szabad hely a {total}-ból – Cristo del Mar"
        if disabled_free:
            title += " (♿ is)"
        lines.append(f"Most {free} szabad hely van a {total}-ból" +
                     (f", ebből {normal_free} normál + 1 rokkanthely ♿." if disabled_free else "."))
        for r in order:
            if r["status"] == "AVAILABLE":
                side = {"1": "1-es (bal)", "2": "2-es (jobb)"}.get(r["socket"], f"{r['socket']}.")
                extra = " ♿ ROKKANTHELY" if (r["cp"], r["socket"]) == DISABLED else ""
                lines.append(f"• {label(r)}: {side} csatlakozó{extra}")
    else:
        free_cps = [r["cp"] for r in recs if r["status"] == "AVAILABLE"]
        post4 = DISABLED[0] in free_cps
        if post4 and len(free_cps) == 1:
            title = "♿ Csak a 4. oszlopon van hely – lehet, hogy a ROKKANTHELY"
        elif post4:
            title = f"⚡ {free} oszlopon van szabad hely (köztük a 4. ♿) – Cristo del Mar"
        else:
            title = f"⚡ {free} oszlopon van szabad hely – Cristo del Mar"
        lines.append(f"{free} oszlopon (a 4-ből) van legalább 1 szabad csatlakozó:")
        for r in order:
            if r["status"] == "AVAILABLE":
                extra = (" – ♿ FIGYELEM: lehet, hogy csak a rokkanthely (bal, 1-es) szabad; nézd meg az appban!"
                         if r["cp"] == DISABLED[0] else "")
                lines.append(f"• {label(r)}{extra}")
        lines.append("Az Iberdrola most csak oszloponként adja ki az adatot.")
    lines.append(now)
    return title, "\n".join(lines)


WORKING = {"AVAILABLE", "OCCUPIED", "RESERVED", "CHARGING"}
FOCUS_CP = int(os.environ.get("FOCUS_CP", "0") or 0)   # kiemelt oszlop (pl. ahol a kocsi áll)


def check_recovered(state, recs, mode, notify_ok=True):
    """Push, ha egy üzemen kívüli oszlop/csatlakozó újra működik (akkor is, ha foglalt marad).
    Csendes időszakban a jelzést reggelre tartogatjuk."""
    prev = state.get("unit_status", {})
    now_st = {}
    recovered = list(state.get("pending_recovered", []))
    for r in recs:
        k = f"{r['cp']}#{r['socket'] or ''}"
        now_st[k] = r["status"]
        if k in prev and prev[k] not in WORKING and r["status"] in WORKING:
            # ha szabad lett, a "szabad hely" push úgyis szól – külön csak a kiemelt oszlopnál jelzünk
            if r["status"] != "AVAILABLE" or r["cp"] == FOCUS_CP:
                recovered.append([r["cp"], r["socket"], r["status"]])
    state["unit_status"] = now_st
    if not recovered:
        state["pending_recovered"] = []
        return
    if not (notify_ok and in_active_hours()):
        state["pending_recovered"] = recovered[-10:]
        log(f"Újra működik: {recovered} – csendes időszak, reggel szólok.")
        return
    state["pending_recovered"] = []
    lines, focus = [], False
    for cp, sock, st in recovered:
        rec = {"cp": cp, "cupr": next((c for p_, c, _n in POSTS if p_ == cp), None), "socket": sock}
        star = " ★ (kiemelt oszlop)" if cp == FOCUS_CP else ""
        focus = focus or cp == FOCUS_CP
        what = "és SZABAD" if st == "AVAILABLE" else "(foglalt – pl. most indulhat a töltés)"
        lines.append(f"• {label(rec)}{star} újra működik {what}")
    title = ("🔧 Újra működik a kiemelt oszlop (100889)!" if focus and FOCUS_CP == 100889
             else "🔧 Újra működik: " + ", ".join(label({"cp": cp, "cupr": next((c for p_, c, _n in POSTS if p_ == cp), None)})
                                                  for cp, _s, _st in recovered))
    notify(title, "\n".join(lines) + f"\n({datetime.now(TZ):%H:%M})", priority=5 if focus else 4, tags=("wrench",))


MODE_CONFIRM_READS = int(os.environ.get("MODE_CONFIRM_READS", "3"))


def check_mode_change(state, mode):
    """Egyszeri értesítés, ha tartósan (3 egymás utáni lekérdezés) megváltozik az adat részletessége."""
    if state.get("mode_pending") == mode:
        state["mode_streak"] = state.get("mode_streak", 0) + 1
    else:
        state["mode_pending"], state["mode_streak"] = mode, 1
    confirmed = state.get("mode_confirmed")
    if state["mode_streak"] < MODE_CONFIRM_READS or confirmed == mode:
        return
    state["mode_confirmed"] = mode
    if confirmed is None:          # első futás: csak megjegyezzük, nem szólunk
        return
    if mode == "socket":
        notify("✅ Újra van csatlakozónkénti adat",
               "Az Iberdrola ismét csatlakozónként adja ki a foglaltságot. Az értesítések mostantól "
               "pontosan megmondják, melyik csatlakozó szabad, a ♿ rokkanthelyet is.",
               priority=3, tags=("white_check_mark",))
    else:
        notify("ℹ️ Megint csak oszloponkénti adat",
               "Az Iberdrola újra csak oszloponként adja ki a foglaltságot. Az értesítés azt mondja meg, "
               "melyik oszlopon van legalább 1 szabad hely; a pontos csatlakozót az appban látod.",
               priority=3, tags=("information_source",))
    log(f"Adatmód-váltás jelezve: {confirmed} -> {mode}")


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
def process_reading(state, recs, mode, notify_ok=True):
    """Egy mérés feldolgozása: napló, push (ha nőtt a szabad helyek száma), állapot mentése."""
    free = sum(1 for r in recs if r["status"] == "AVAILABLE")
    total = len(recs)
    order = sorted(recs, key=lambda r: (POS_BY_CUPR.get(r["cupr"], 9), r["socket"] or ""))
    codes = ", ".join(f"{POS_BY_CUPR.get(r['cupr'], '?')}/{r['cp']}" + (f"#{r['socket']}" if r["socket"] else "")
                      + f":{r['status']}" for r in order)
    log(f"Szabad: {free}/{total} ({mode})  [{codes}]")
    key = f"free_{mode}"
    prev = state.get(key)
    disabled_now = mode == "socket" and any(
        (r["cp"], r["socket"]) == DISABLED and r["status"] == "AVAILABLE" for r in recs)
    disabled_new = disabled_now and not state.get("disabled_free")
    # Értesítés, ha nőtt a szabad helyek száma, vagy felszabadult a rokkanthely
    if free > 0 and (prev is None or free > prev or disabled_new):
        if notify_ok and in_active_hours():
            title, text = describe(recs, mode, free, total)
            notify(title, text)
        else:
            log("Szabad hely van, de csendes időszak – nincs értesítés.")
    check_recovered(state, recs, mode, notify_ok)
    state[key] = free
    state["disabled_free"] = disabled_now
    state["mode"] = mode
    check_mode_change(state, mode)
    state["updated"] = datetime.now(TZ).isoformat(timespec="seconds")
    save_state(state)
    return free, total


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

    if not in_active_hours():
        log(f"Csendes időszak ({ACTIVE_HOURS} órán kívül) – nincs lekérdezés.")
        return

    deadline = time.time() + LOOP_MINUTES * 60
    errors = 0
    ok_reads = 0
    while True:
        try:
            recs, mode = socket_status(ids)
            errors = 0
            ok_reads += 1
            process_reading(state, recs, mode)
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as e:
            errors += 1
            log(f"Lekérdezési hiba ({errors}): {e}")
            if errors == 5:
                log("5 egymást követő hiba – valószínű átmeneti tiltás, tovább próbálkozom.")

        if time.time() + POLL_SECONDS > deadline:
            break
        if not in_active_hours():
            log("Elkezdődött a csendes időszak – a lekérdezés leáll reggelig.")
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
    # Csak egyszer jelzünk (egy GitHub-levél), amikor eléri a küszöböt – nem minden körben.
    if state["failed_runs"] == FAIL_RUNS:
        log(f"{FAIL_RUNS} egymás utáni kör adat nélkül – hibajelzés (egyszer).")
        sys.exit(1)
    if state["failed_runs"] > FAIL_RUNS:
        log("Továbbra sincs adat – csendben próbálkozom tovább.")


if __name__ == "__main__":
    main()
