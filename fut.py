#!/usr/bin/env python3
"""
Egyetlen mérés, három felhasználás.

A kikötői töltő (Parking Santísimo Cristo del Mar) állapotát percenként egyszer kérdezzük le
(07–23 óra között; éjjel kb. 7 percenként, csak a statisztikához), és ezt az egy eredményt
használjuk:
  1. push-értesítéshez (monitor.process_reading),
  2. a „Töltők” app élő kijelzőjéhez (ntfy élő-adat csatorna, percenként),
  3. a térképhez és a „Mikor érdemes menni?” statisztikához (kb. 7 percenként az "allapot" ágra,
     a percenkénti mintákkal együtt).
A többi töltőt (Moraira, Benidorm stb.) csak a térkép-frissítéskor, kb. 7 percenként kérdezzük le.
"""

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
from datetime import datetime

import allapot as a
import monitor as m

BUILD_TICK = 6                        # a kör 7. percében, és a kör végén frissül a térkép (~7 percenként)
PUBLISH = os.environ.get("PUBLISH") == "1"
TARGET = a.TARGETS[0]                 # a kikötő
ERRORS = (urllib.error.URLError, TimeoutError, ValueError, KeyError, RuntimeError)


def publish_live(row, now):
    """Az app élő kijelzőjének adata (csendes ntfy-csatorna, senki nem kap róla értesítést)."""
    if not a.LIVE_TOPIC:
        return
    try:
        m.post_json("https://ntfy.sh/", {
            "topic": a.LIVE_TOPIC, "priority": 1,
            "message": json.dumps({"t": now.isoformat(timespec="seconds"), "row": a.app_row(row)},
                                  ensure_ascii=False),
        }, {"Content-Type": "application/json"})
    except Exception as e:  # noqa: BLE001
        m.log(f"Élő adat küldése nem sikerült: {e}")


def build_and_push(row, samples, now):
    """Térkép + app + statisztika elkészítése és feltöltése az "allapot" ágra."""
    if not PUBLISH:
        m.log("Térkép-feltöltés kihagyva (a korábbi napló nem volt letölthető).")
        return False
    shutil.rmtree(a.OUT, ignore_errors=True)
    a.main(now=now, cristo_row=row, extra=samples)
    if not os.path.exists(f"{a.OUT}/README.md"):
        return False
    token = os.environ["TOKEN"]
    repo = os.environ.get("GITHUB_REPOSITORY", a.REPO)
    for cmd in (["git", "init", "-q", "-b", "allapot"],
                ["git", "add", "-A"],
                ["git", "-c", "user.name=allapot-bot", "-c", "user.email=allapot-bot@users.noreply.github.com",
                 "commit", "-qm", f"Állapot {now:%H:%M}"],
                ["git", "push", "-qf", f"https://x-access-token:{token}@github.com/{repo}.git", "allapot"]):
        subprocess.run(cmd, cwd=a.OUT, check=True)
    shutil.copy(f"{a.OUT}/naplo.csv", os.environ.get("NAPLO_IN", "naplo.csv"))
    m.log(f"Térkép és statisztika frissítve ({len(samples)} kikötői minta).")
    return True


def main():
    state = m.load_state()
    ids = m.CUPR_IDS or state.get("cupr_ids") or [cupr for _cp, cupr, _n in m.POSTS]
    if "--test" in sys.argv:
        m.notify("⚡ Teszt – Iberdrola figyelő", "Ha ezt látod, az értesítés működik.")

    # Az előző körből megmaradt, még fel nem töltött percenkénti minták
    samples = [(datetime.fromisoformat(t), n, f, o) for t, n, f, o in state.pop("pending_samples", [])]
    last = None
    ok_reads = errors = 0

    def measure(active):
        nonlocal last, ok_reads, errors
        now = datetime.now(m.TZ)
        try:
            recs, mode = m.socket_status(ids)
        except ERRORS as e:
            errors += 1
            m.log(f"Lekérdezési hiba ({errors}): {e}")
            return
        errors = 0
        ok_reads += 1
        free, total = m.process_reading(state, recs, mode, notify_ok=active)
        last = a.row_from_recs(TARGET, recs, mode)
        samples.append((now, TARGET[0], free, total))
        publish_live(last, now)

    def build():
        nonlocal samples
        try:
            if build_and_push(last, samples, datetime.now(m.TZ)):
                samples = []
        except Exception as e:  # noqa: BLE001
            m.log(f"Térkép-frissítés hiba: {e}")

    deadline = time.time() + m.LOOP_MINUTES * 60
    tick = 0
    while True:
        active = m.in_active_hours()
        if active or tick == BUILD_TICK:          # nappal percenként, éjjel csak a térkép-frissítéshez
            measure(active)
        if tick == BUILD_TICK:
            build()
        if time.time() + m.POLL_SECONDS > deadline:
            break
        time.sleep(m.POLL_SECONDS)
        tick += 1

    if not m.in_active_hours():                   # éjjel a kör végén még egy mérés a statisztikához
        measure(False)
    build()                                       # kör végi térkép-frissítés (~7 perc az előző óta)

    state["pending_samples"] = [(t.isoformat(), n, f, o) for t, n, f, o in samples][-200:]
    if ok_reads:
        state["failed_runs"] = 0
    else:
        state["failed_runs"] = state.get("failed_runs", 0) + 1
        m.log(f"Ebben a körben nem jött adat ({state['failed_runs']}. egymás utáni ilyen kör).")
    m.save_state(state)
    if state["failed_runs"] == m.FAIL_RUNS:
        m.log(f"{m.FAIL_RUNS} egymás utáni kör adat nélkül – hibajelzés (egyszer).")
        sys.exit(1)


if __name__ == "__main__":
    main()
