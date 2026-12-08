"""
Foglaltsági napló és statisztika a töltőkhöz.

Minden állapotfrissítéskor (kb. 7 percenként) egy sort ír töltőnként a naplo.csv-be:
    idő (spanyol helyi idő, percre),töltő-kulcs,szabad,összes
A statisztika napok × órák szerint megmutatja, az idő hány százalékában volt
legalább egy szabad hely – ebből látszik, mikor érdemes menni.
"""

import csv
import os
import re
import unicodedata
from datetime import datetime, timedelta

KEEP_DAYS = 60           # ennél régebbi sorokat eldobjuk (a friss minta számít)
MIN_SAMPLES = 3          # ennyi minta alatt egy cellát "nincs még adat"-nak mutatunk
FIELDS = ["ido", "tolto", "szabad", "osszes"]


def slug(name):
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:40]


def load(path):
    if not path or not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            try:
                out.append((datetime.fromisoformat(r["ido"]), r["tolto"],
                            int(r["szabad"]), int(r["osszes"])))
            except (KeyError, TypeError, ValueError):
                continue
    return out


def update(prev_path, out_path, now, rows, extra=None):
    """Hozzáfűzi a mostani mintát (és az extra, percenkénti mintákat), kidobja a régieket, elmenti.

    extra: [(idő, töltő-név, szabad, összes), ...] – pl. a kikötő percenkénti mérései.
    Visszaadja az összes sort."""
    recs = load(prev_path)
    stamp = now.replace(tzinfo=None, second=0, microsecond=0)
    for r in rows:
        if r.get("összes") and not r.get("_nincs_naplo"):
            recs.append((stamp, slug(r["név"]), int(r["szabad"]), int(r["összes"])))
    seen = {(x[0], x[1]) for x in recs}
    for when, name, fr, tot in (extra or []):
        k = (when.replace(tzinfo=None, second=0, microsecond=0), slug(name))
        if tot and k not in seen:
            recs.append((k[0], k[1], int(fr), int(tot)))
            seen.add(k)
    recs.sort(key=lambda x: x[0])
    limit = stamp - timedelta(days=KEEP_DAYS)
    recs = [x for x in recs if x[0] >= limit]
    with open(out_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        for t, k, fr, tot in recs:
            w.writerow([t.strftime("%Y-%m-%dT%H:%M"), k, fr, tot])
    return recs


def stats(recs, names):
    """Töltőnként: 7×24-es rács (hétfő=0), cellánként a 'volt szabad hely' aránya %-ban."""
    res = []
    for name in names:
        key = slug(name)
        mine = [x for x in recs if x[1] == key]
        if not mine:
            continue
        cnt = [[0] * 24 for _ in range(7)]
        hit = [[0] * 24 for _ in range(7)]
        free_sum = [[0] * 24 for _ in range(7)]
        for t, _, fr, _tot in mine:
            d, h = t.weekday(), t.hour
            cnt[d][h] += 1
            free_sum[d][h] += fr
            if fr > 0:
                hit[d][h] += 1
        grid = [[round(100 * hit[d][h] / cnt[d][h]) if cnt[d][h] >= MIN_SAMPLES else None
                 for h in range(24)] for d in range(7)]
        avg = [[round(free_sum[d][h] / cnt[d][h], 1) if cnt[d][h] >= MIN_SAMPLES else None
                for h in range(24)] for d in range(7)]
        days = len({t.date() for t, *_ in mine})
        res.append({"nev": name, "kulcs": key, "napok": days, "mintak": len(mine),
                    "tol": min(t for t, *_ in mine).strftime("%Y.%m.%d."),
                    "racs": grid, "atlag": avg})
    return res
