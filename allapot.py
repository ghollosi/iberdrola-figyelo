#!/usr/bin/env python3
"""
Ingyenes töltők élő állapota – Jávea, Moraira, Benidorm.

Lekérdezi az Iberdrola nyilvános (nem hivatalos) adatforrását, és az out/ mappába
írja:
  - README.md       – táblázat: szabad / foglalt, Google Térkép linkkel
  - allapot.geojson – térkép (a GitHub színes jelölőkkel rajzolja ki)
A workflow ezt az "allapot" ágra tölti fel.
"""

import json
import math
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from monitor import WEB, cp_cupr, cp_name, post_json, web_headers

TZ = ZoneInfo("Europe/Madrid")
OUT = "out"
REPO = os.environ.get("GITHUB_REPOSITORY", "ghollosi/iberdrola-figyelo")
DEBUG = "--debug" in sys.argv

# név, szélesség, hosszúság, megjegyzés, (opcionális) névszűrő
TARGETS = [
    ("Parking Santísimo Cristo del Mar (kikötő)", 38.7951, 0.1792, "Jávea · figyelt töltő", "CRISTO DEL MAR"),
    ("Parking Portal del Clot", 38.7885055, 0.1659292, "Jávea · parkolás fizetős", None),
    ("Parking Plaça de la Constitució", 38.7897733, 0.1609423, "Jávea · parkolás fizetős", None),
    ("Plaza Virgen del Carmen", 38.68893, 0.135491, "Moraira", None),
    ("Hotel Swiss Moraira (Tesla)", 38.6929376, 0.1101466, "Moraira · valószínűleg csak vendégeknek", None),
    ("Racó de Loix egészségház", 38.5374321, -0.1069748, "Benidorm", None),
    ("Calle Tomás Ortuño 80", 38.5403412, -0.1312285, "Benidorm", None),
    ("Avenida de Uruguay 1", 38.5391511, -0.1493884, "Benidorm", None),
    ("Ford Benidorm – Iberdrola (La Cala)", 38.5318699, -0.1761333, "Villajoyosa · ingyenesség bizonytalan", None),
]
BOX = 0.004        # keresési négyzet fele, fok (~400 m)
MAX_DIST_M = 250   # ennél messzebbi töltőt nem tekintünk azonosnak

LABEL = {
    "AVAILABLE": "szabad",
    "OCCUPIED": "foglalt", "CHARGING": "foglalt", "RESERVED": "foglalt",
    "OUT_OF_SERVICE": "nem működik", "UNAVAILABLE": "nem működik",
    "FAULTED": "nem működik", "BLOCKED": "nem működik",
}


def find(obj, *keys):
    """Első előforduló kulcs értéke egy egymásba ágyazott dict/list szerkezetben."""
    if isinstance(obj, dict):
        for k in keys:
            if obj.get(k) not in (None, ""):
                return obj[k]
        for v in obj.values():
            r = find(v, *keys)
            if r not in (None, ""):
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = find(v, *keys)
            if r not in (None, ""):
                return r
    return None


def dist_m(lat1, lon1, lat2, lon2):
    dy = (lat2 - lat1) * 111_320
    dx = (lon2 - lon1) * 111_320 * math.cos(math.radians(lat1))
    return math.hypot(dx, dy)


def list_box(lat, lon):
    payload = {"dto": {
        "chargePointTypesCodes": ["P", "R", "I", "N"], "socketStatus": [],
        "advantageous": False, "connectorsType": [], "loadSpeed": [],
        "latitudeMax": lat + BOX, "latitudeMin": lat - BOX,
        "longitudeMax": lon + BOX, "longitudeMin": lon - BOX,
    }, "language": "es"}
    return post_json(f"{WEB}/getListarPuntosRecarga", payload, web_headers()).get("entidad") or []


def sockets_of(cupr_ids):
    data = post_json(f"{WEB}/getDatosPuntoRecarga",
                     {"dto": {"cuprId": cupr_ids}, "language": "es"}, web_headers())
    out = []
    for cp in data.get("entidad", []):
        if DEBUG:
            print("   részletes kulcsok:", sorted(cp.keys()))
        for ls in cp.get("logicalSocket", []):
            out.append((ls.get("status") or {}).get("statusCode", "UNKNOWN"))
    return out


def check(target):
    name, lat, lon, note, name_filter = target
    res = {"név": name, "lat": lat, "lon": lon, "megjegyzés": note,
           "szabad": None, "összes": None, "állapot": "nincs élő adat", "iberdrola_név": ""}
    items = list_box(lat, lon)
    cands = []
    for cp in items:
        plat = find(cp, "latitude", "lat")
        plon = find(cp, "longitude", "lon", "lng")
        try:
            d = dist_m(lat, lon, float(plat), float(plon))
        except (TypeError, ValueError):
            d = 9e9
        cands.append((d, cp))
    cands.sort(key=lambda x: x[0])
    print(f"== {name}: {len(items)} pont a környéken")
    for d, cp in cands[:6]:
        st = (cp.get("cpStatus") or {}).get("statusCode", "?")
        print(f"   {d:6.0f} m  cuprId={cp_cupr(cp)}  {st:<14} {cp_name(cp)}")
    if DEBUG and items:
        print("   lista kulcsok:", sorted(items[0].keys()))
        print("   minta:", json.dumps(items[0], ensure_ascii=False)[:900])

    if name_filter:
        chosen = [cp for _, cp in cands if name_filter in cp_name(cp).upper()]
    else:
        near = [(d, cp) for d, cp in cands if d <= MAX_DIST_M]
        chosen = [cp for _, cp in near if near and cp_name(cp) == cp_name(near[0][1])]
    if not chosen:
        return res

    ids = list(dict.fromkeys(cp_cupr(cp) for cp in chosen if cp_cupr(cp)))
    res["iberdrola_név"] = cp_name(chosen[0])
    try:
        sts = sockets_of(ids)
    except Exception as e:  # noqa: BLE001
        print("   részletes lekérdezés hiba:", e)
        sts = []
    if not sts:  # tartalék: oszlopszintű állapot
        sts = [(cp.get("cpStatus") or {}).get("statusCode", "UNKNOWN") for cp in chosen]
    free = sum(1 for s in sts if s == "AVAILABLE")
    res["szabad"], res["összes"] = free, len(sts)
    if free:
        res["állapot"] = "szabad"
    elif all(LABEL.get(s) == "nem működik" for s in sts):
        res["állapot"] = "nem működik"
    elif any(LABEL.get(s) == "foglalt" for s in sts):
        res["állapot"] = "foglalt"
    else:
        res["állapot"] = "ismeretlen"
    print(f"   → {res['állapot']} {free}/{len(sts)}  {sts}")
    return res


COLOR = {"szabad": "#1f9d3a", "foglalt": "#d62f2f", "nem működik": "#e08a00",
         "ismeretlen": "#8a8a8a", "nincs élő adat": "#8a8a8a"}
EMOJI = {"szabad": "🟢", "foglalt": "🔴", "nem működik": "🟠",
         "ismeretlen": "⚪", "nincs élő adat": "⚪"}



PAGE = """<!DOCTYPE html>
<html lang="hu"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="300">
<title>Ingyenes töltők – élő</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<style>
body{margin:0;font:16px/1.45 system-ui,-apple-system,sans-serif;background:#f4f5f7;color:#111}
header{padding:12px 16px;background:#111;color:#fff}
header h1{margin:0;font-size:19px}header p{margin:2px 0 0;font-size:13px;opacity:.8}
#map{height:58vh;min-height:320px}
ul{list-style:none;margin:0;padding:8px 12px 24px}
li{display:flex;gap:12px;align-items:center;background:#fff;margin:8px 0;padding:10px 12px;border-radius:10px;box-shadow:0 1px 2px #0002}
.dot{flex:none;width:34px;height:34px;border-radius:50%;color:#fff;font-weight:700;font-size:13px;display:grid;place-items:center}
li b{display:block}li small{color:#555}li a{margin-left:auto;white-space:nowrap;color:#0b5cd6;text-decoration:none;font-weight:600}
.legend{font-size:13px;color:#444;padding:0 16px}
.pin{width:30px;height:30px;border-radius:50%;border:3px solid #fff;box-shadow:0 1px 4px #0006;color:#fff;font:700 12px system-ui;display:grid;place-items:center}
</style></head><body>
<header><h1>⚡ Ingyenes töltők – élő állapot</h1><p>Frissítve: __TIME__ · az oldal 5 percenként magától újratölt</p></header>
<div id="map"></div>
<p class="legend">🟢 van szabad hely · 🔴 mind foglalt · 🟠 nem működik · ⚪ nincs élő adat</p>
<ul id="list"></ul>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script>
const D = __DATA__;
const esc = s => String(s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const map = L.map('map');
L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom: 19, attribution: '© OpenStreetMap'}).addTo(map);
const pts = [];
D.forEach(r => {
  const txt = r.osszes ? r.szabad + '/' + r.osszes : '–';
  const icon = L.divIcon({className: '', html: '<div class="pin" style="background:' + r.szin + '">' + esc(r.osszes ? r.szabad : '?') + '</div>', iconSize: [30, 30], iconAnchor: [15, 15]});
  L.marker([r.lat, r.lon], {icon}).addTo(map).bindPopup('<b>' + esc(r.nev) + '</b><br>' + esc(r.allapot) + (r.osszes ? ' – ' + txt + ' szabad' : '') + '<br><small>' + esc(r.hely) + '</small><br><a href="' + esc(r.gmaps) + '" target="_blank">Google Térkép →</a>');
  pts.push([r.lat, r.lon]);
  document.getElementById('list').insertAdjacentHTML('beforeend',
    '<li><span class="dot" style="background:' + r.szin + '">' + esc(txt) + '</span><span><b>' + esc(r.nev) + '</b><small>' + esc(r.allapot) + ' · ' + esc(r.hely) + '</small></span><a href="' + esc(r.gmaps) + '" target="_blank">Térkép</a></li>');
});
map.fitBounds(pts, {padding: [30, 30]});
</script></body></html>
"""


def gmaps(r):
    return f"https://www.google.com/maps/search/?api=1&query={r['lat']},{r['lon']}"


def main():
    now = datetime.now(TZ)
    rows = []
    for t in TARGETS:
        try:
            rows.append(check(t))
        except Exception as e:  # noqa: BLE001
            print(f"!! {t[0]}: {e}")
            rows.append({"név": t[0], "lat": t[1], "lon": t[2], "megjegyzés": t[3],
                         "szabad": None, "összes": None, "állapot": "nincs élő adat",
                         "iberdrola_név": ""})

    os.makedirs(OUT, exist_ok=True)
    feats = []
    for r in rows:
        cnt = f"{r['szabad']}/{r['összes']} szabad" if r["összes"] else r["állapot"]
        feats.append({"type": "Feature",
                      "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                      "properties": {
                          "title": f"{EMOJI[r['állapot']]} {r['név']}",
                          "Állapot": cnt, "Hely": r["megjegyzés"],
                          "Iberdrola név": r["iberdrola_név"] or "–",
                          "Frissítve": f"{now:%m.%d. %H:%M}",
                          "Google Térkép": gmaps(r),
                          "marker-color": COLOR[r["állapot"]], "marker-size": "large",
                          "marker-symbol": "fuel"}})
    with open(f"{OUT}/allapot.geojson", "w", encoding="utf-8") as f:
        json.dump({"type": "FeatureCollection", "features": feats}, f, ensure_ascii=False, indent=1)

    lines = [
        "# ⚡ Ingyenes töltők – élő állapot",
        "",
        f"**Frissítve: {now:%Y.%m.%d. %H:%M}** (spanyol idő) · kb. 7 percenként frissül",
        "",
        f"🗺️ **[Színes térkép](https://{REPO.split('/')[0]}.github.io/{REPO.split('/')[1]}/)**",
        "",
        "| | Töltő | Állapot | Hely | Térkép |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        cnt = f"**{r['szabad']}/{r['összes']}** {r['állapot']}" if r["összes"] else r["állapot"]
        lines.append(f"| {EMOJI[r['állapot']]} | {r['név']} | {cnt} | {r['megjegyzés']} "
                     f"| [megnyit]({gmaps(r)}) |")
    lines += ["", "🟢 van szabad hely · 🔴 mind foglalt · 🟠 nem működik · "
              "⚪ nincs élő adat (nem az Iberdrola rendszerében van)", "",
              "Forrás: az iberdrola.es töltőtérképének nyilvános adatai."]
    data = [{"nev": r["név"], "lat": r["lat"], "lon": r["lon"], "hely": r["megjegyzés"],
             "allapot": r["állapot"], "szabad": r["szabad"], "osszes": r["összes"],
             "szin": COLOR[r["állapot"]], "gmaps": gmaps(r)} for r in rows]
    page = (PAGE.replace("__TIME__", f"{now:%Y.%m.%d. %H:%M}")
                .replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/")))
    with open(f"{OUT}/index.html", "w", encoding="utf-8") as f:
        f.write(page)
    open(f"{OUT}/.nojekyll", "w").close()
    with open(f"{OUT}/README.md", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
