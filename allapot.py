#!/usr/bin/env python3
"""
Ingyenes töltők élő állapota – Jávea, Moraira, Benidorm.

Lekérdezi az Iberdrola nyilvános (nem hivatalos) adatforrását, és az out/ mappába
írja:
  - README.md       – táblázat: szabad / foglalt, Google Térkép linkkel
  - allapot.geojson – térkép (a GitHub színes jelölőkkel rajzolja ki)
  - naplo.csv       – foglaltsági napló (az előző futás naplójához fűzve, ld. naplo.py)
  - index.html      – a "Töltők" app, benne a "Mikor érdemes menni?" statisztika
A workflow ezt az "allapot" ágra tölti fel.
"""

import json
import math
import os
import shutil
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import naplo
import monitor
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
LIVE_TOPIC = os.environ.get("LIVE_TOPIC", "gabor-javea-toltes-a1693031-adat")  # az app élő adata (ntfy)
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
    # iberdrola.es, ha az üres: az Iberdrola app adatforrása (monitor.list_box)
    return monitor.list_box(lat, lon, BOX)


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
           "szabad": None, "összes": None, "állapot": "nincs élő adat", "iberdrola_név": "",
           "egység": "hely"}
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
        res["egység"] = "oszlop"
        sts = [(cp.get("cpStatus") or {}).get("statusCode", "UNKNOWN") for cp in chosen]
        # A kikötőnél a 4. oszlop (100890) bal, 1-es csatlakozója rokkanthely. Oszlopszintű adatnál
        # nem tudjuk, melyik csatlakozó szabad, ezért figyelmeztetünk.
        if any(cp.get("cpId") == monitor.DISABLED[0] and
               (cp.get("cpStatus") or {}).get("statusCode") == "AVAILABLE" for cp in chosen):
            res["megjegyzés"] = ("♿ FIGYELEM: a 4. oszlopon lehet, hogy csak a rokkanthely szabad "
                                 "– nézd meg az appban! · " + res["megjegyzés"])
    apply_status(res, sts)
    print(f"   → {res['állapot']} {res['szabad']}/{len(sts)}  {sts}")
    return res


def apply_status(res, sts):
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
    return res


def row_from_recs(target, recs, mode):
    """A kikötő sora a percenkénti figyelő méréséből (nem kérdezünk le újra)."""
    name, lat, lon, note, _f = target
    res = {"név": name, "lat": lat, "lon": lon, "megjegyzés": note, "szabad": None, "összes": None,
           "állapot": "nincs élő adat", "iberdrola_név": "Parking Santísimo Cristo del Mar 1–4",
           "egység": "oszlop" if mode == "post" else "hely"}
    if mode == "post" and any(r["cp"] == monitor.DISABLED[0] and r["status"] == "AVAILABLE" for r in recs):
        res["megjegyzés"] = ("♿ FIGYELEM: a 4. oszlopon lehet, hogy csak a rokkanthely szabad "
                             "– nézd meg az appban! · " + note)
    if mode == "socket" and any((r["cp"], r["socket"]) == monitor.DISABLED and r["status"] == "AVAILABLE"
                                for r in recs):
        res["megjegyzés"] = "♿ A rokkanthely (4. oszlop, bal) szabad · " + note
    return apply_status(res, [r["status"] for r in recs])


def app_row(r):
    """Egy sor az app számára (index.html adatai és az élő frissítés)."""
    return {"nev": r["név"], "lat": r["lat"], "lon": r["lon"], "hely": r["megjegyzés"],
            "allapot": r["állapot"], "szabad": r["szabad"], "osszes": r["összes"],
            "szin": COLOR[r["állapot"]], "gmaps": gmaps(r), "egyseg": r.get("egység", "hely")}


COLOR = {"szabad": "#22b455", "foglalt": "#e5484d", "nem működik": "#f5a524",
         "ismeretlen": "#6b7a70", "nincs élő adat": "#6b7a70"}
EMOJI = {"szabad": "🟢", "foglalt": "🔴", "nem működik": "🟠",
         "ismeretlen": "⚪", "nincs élő adat": "⚪"}



PAGE = """<!DOCTYPE html>
<html lang="hu"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black">
<meta name="apple-mobile-web-app-title" content="Töltők">
<meta name="theme-color" content="#0f1a14">
<link rel="apple-touch-icon" href="apple-touch-icon.png">
<link rel="manifest" href="manifest.json">
<title>Töltők</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<style>
:root{--f:-apple-system,system-ui,sans-serif;--bg:#0f1a14;--card:#18251d;--ink:#eef3ef;--mute:#9fb3a6;--free:#22b455;--busy:#e5484d;--out:#f5a524;--none:#6b7a70}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.45 var(--f);padding-bottom:env(safe-area-inset-bottom)}
header{padding:16px 16px 10px;display:flex;align-items:flex-end;gap:12px}
header h1{margin:0;font-size:22px;letter-spacing:-.01em}
header p{margin:2px 0 0;font-size:13px;color:var(--mute)}
header button{margin-left:auto;background:var(--card);color:var(--ink);border:0;border-radius:22px;height:40px;padding:0 16px;font:600 15px var(--f)}
.hero{margin:4px 12px 12px;padding:16px;border-radius:18px;background:var(--card);display:flex;align-items:center;gap:16px}
.hero .big{flex:none;width:76px;height:76px;border-radius:50%;display:grid;place-items:center;font:800 24px/1 var(--f);color:#fff}
.hero b{display:block;font-size:17px}.hero small{color:var(--mute)}
#map{height:46vh;min-height:280px;margin:0 12px;border-radius:18px;overflow:hidden}
ul{list-style:none;margin:0;padding:6px 12px 24px}
li{display:flex;gap:12px;align-items:center;background:var(--card);margin:8px 0;padding:12px;border-radius:14px}
.dot{flex:none;width:42px;height:42px;border-radius:50%;color:#fff;font:700 14px var(--f);display:grid;place-items:center}
li b{display:block;font-size:15px}li small{color:var(--mute);font-size:13px}
li a,.hero a{margin-left:auto;white-space:nowrap;color:#7cd39a;text-decoration:none;font-weight:600;padding:10px 4px}
.pin{width:32px;height:32px;border-radius:50%;border:3px solid #fff;box-shadow:0 1px 5px #0008;color:#fff;font:700 13px system-ui;display:grid;place-items:center}
.stale{color:var(--out)}
#stat{margin:0 12px 12px;padding:14px;border-radius:18px;background:var(--card)}
#stat h2{margin:0 0 2px;font-size:17px}#stat .sub{margin:0 0 10px;font-size:13px;color:var(--mute)}
#stat select{width:100%;margin:0 0 10px;background:var(--bg);color:var(--ink);border:1px solid #2c3d32;border-radius:10px;height:38px;padding:0 8px;font:15px var(--f)}
.hm{display:grid;grid-template-columns:26px repeat(24,1fr);gap:2px;font-size:10px;color:var(--mute)}
.hm i{height:18px;border-radius:3px;background:#26332b;cursor:pointer}.hm i.sel{outline:2px solid #fff}
.hm span{text-align:center;line-height:18px}
#cell{min-height:20px;margin:8px 0 0;font-size:13px}
.best{margin:4px 0 0;padding:0;font-size:14px}.best li{background:none;margin:0;padding:3px 0;display:block}.best li b{display:inline}
#stat summary{cursor:pointer;list-style:none}#stat summary::-webkit-details-marker{display:none}#stat summary small{display:block;color:var(--mute);font-size:13px}#stat summary::after{content:'▾';float:right;margin-top:-34px;color:var(--mute)}#stat details[open] summary::after{content:'▴'}
#stat .in{margin-top:10px}
.leg{display:flex;gap:6px;align-items:center;font-size:11px;color:var(--mute);margin-top:8px}.leg b{width:28px;height:8px;border-radius:2px;display:inline-block;background:linear-gradient(90deg,#e5484d,#f5a524,#22b455)}
</style></head><body>
<header><div><h1>⚡ Töltők</h1><p id="upd">Frissítve: __TIME__</p></div><button id="refresh" onclick="fresh()">Frissítés</button></header>
<div id="hero"></div>
<section id="stat"></section>
<div id="map"></div>
<ul id="list"></ul>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script>
{
const D = __DATA__, T = __ISO__;
const esc = s => String(s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const cnt = r => r.osszes ? r.szabad + '/' + r.osszes : '–';
const lbl = r => r.allapot === 'nem működik' ? 'nem működik' : r.osszes ? (r.szabad ? (r.egyseg === 'oszlop' ? r.szabad + ' oszlopon van szabad hely (a ' + r.osszes + '-ből)' : r.szabad + ' szabad hely') : 'mind foglalt') : r.allapot;
let cur = T;
function showAge() {
  const age = Math.round((Date.now() - new Date(cur)) / 60000);
  const u = document.getElementById('upd');
  u.textContent = (age < 1 ? 'Frissítve: most' : 'Frissítve: ' + age + ' perce');
  u.classList.toggle('stale', age > 30);
}
function hero(h) {
  document.getElementById('hero').innerHTML = '<div class="hero"><div class="big" style="background:' + h.szin + '">' + esc(cnt(h)) + '</div><div><b>' + esc(h.nev) + '</b><small>' + esc(lbl(h)) + ' · ' + esc(h.hely) + '</small></div><a href="' + esc(h.gmaps) + '">Navigáció</a></div>';
}
showAge(); hero(D[0]); setInterval(showAge, 30000);
// Élő adat: a percenkénti figyelő minden mérését egy ntfy-csatornára is elküldi.
const LIVE = 'https://ntfy.sh/__LIVE__/json?poll=1&since=30m';
async function live() {
  try {
    const t = await (await fetch(LIVE, {cache: 'no-store'})).text();
    const msgs = t.trim().split(String.fromCharCode(10)).filter(Boolean).map(x => JSON.parse(x)).filter(x => x.event === 'message');
    if (!msgs.length) return;
    const p = JSON.parse(msgs[msgs.length - 1].message);
    if (new Date(p.t) <= new Date(cur)) return;
    Object.assign(D[0], p.row); cur = p.t; hero(D[0]); showAge();
  } catch (e) {}
}
live(); setInterval(() => { if (!document.hidden) live(); }, 60000);
document.getElementById('list').innerHTML = D.slice(1).map(r =>
  '<li><span class="dot" style="background:' + r.szin + '">' + esc(cnt(r)) + '</span><span><b>' + esc(r.nev) + '</b><small>' + esc(lbl(r)) + ' · ' + esc(r.hely) + '</small></span><a href="' + esc(r.gmaps) + '">Navigáció</a></li>').join('');
const S = __STATS__;
const NAP = ['hétfő','kedd','szerda','csütörtök','péntek','szombat','vasárnap'], RN = ['H','K','Sze','Cs','P','Szo','V'];
const col = p => p === null ? '#26332b' : 'hsl(' + Math.round(p * 1.3) + ',65%,' + (38 + p / 10) + '%)';
function drawStat(i, open) {
  const s = S[i], el = document.getElementById('stat');
  const best = [];
  s.racs.forEach((row, d) => row.forEach((p, o) => { if (p !== null && o >= 7 && o <= 22) best.push([p, s.atlag[d][o], d, o]); }));
  best.sort((a, b) => b[0] - a[0] || b[1] - a[1]);
  const fmt = b => NAP[b[2]] + ' ' + b[3] + '–' + (b[3] + 1) + ' óra';
  let h = '<details' + (open ? ' open' : '') + '><summary><h2>Mikor érdemes menni?</h2><small>' +
    (s.napok < 7 ? 'Még gyűlik az adat (' + s.napok + ' nap)' : 'Legjobb: ' + (best.length ? fmt(best[0]) + ' (' + best[0][0] + '%)' : '–')) + '</small></summary><div class="in">' +
    '<p class="sub">Az idő hány százalékában volt legalább 1 szabad hely · ' +
    (s.napok < 7 ? '1–2 hét adat után lesz megbízható' : s.napok + ' nap adata, ' + s.tol + ' óta') + '</p>';
  if (S.length > 1) h += '<select id="ssel">' + S.map((x, j) => '<option value="' + j + '"' + (j === i ? ' selected' : '') + '>' + esc(x.nev) + '</option>').join('') + '</select>';
  h += '<div class="hm"><span></span>';
  for (let o = 0; o < 24; o++) h += '<span>' + (o % 3 ? '' : o) + '</span>';
  s.racs.forEach((row, d) => {
    h += '<span>' + RN[d] + '</span>';
    row.forEach((p, o) => { h += '<i data-d="' + d + '" data-o="' + o + '" style="background:' + col(p) + '"></i>'; });
  });
  h += '</div><div class="leg">ritkán van hely <b></b> szinte mindig van hely</div><div id="cell">Koppints egy négyzetre a részletekért.</div>';
  if (best.length) h += '<b style="display:block;margin-top:10px;font-size:14px">Legjobb időpontok (7–23 óra között)</b><ul class="best">' +
    best.slice(0, 5).map(b => '<li>' + fmt(b) + ': <b>' + b[0] + '%</b></li>').join('') + '</ul>';
  el.innerHTML = h + '</div></details>';
  el.querySelectorAll('.hm i').forEach(c => c.onclick = () => {
    el.querySelectorAll('.hm i.sel').forEach(x => x.classList.remove('sel')); c.classList.add('sel');
    const d = +c.dataset.d, o = +c.dataset.o, p = s.racs[d][o];
    document.getElementById('cell').textContent = NAP[d] + ' ' + o + '–' + (o + 1) + ' óra: ' +
      (p === null ? 'még nincs elég adat' : 'az idő ' + p + '%-ában volt szabad hely, átlagosan ' + String(s.atlag[d][o]).replace('.', ',') + ' szabad csatlakozó/oszlop');
  });
  el.querySelector('details').addEventListener('toggle', e => { try { localStorage.setItem('statOpen', e.target.open ? '1' : '0'); } catch (x) {} });
  const sel = document.getElementById('ssel'); if (sel) sel.onchange = () => drawStat(+sel.value, true);
}
let wasOpen = false; try { wasOpen = localStorage.getItem('statOpen') === '1'; } catch (e) {}
if (S.length) drawStat(0, wasOpen); else document.getElementById('stat').style.display = 'none';
if (window.L) {
const map = L.map('map', {zoomControl: false});
L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom: 19, attribution: '© OpenStreetMap'}).addTo(map);
const pts = [];
D.forEach(r => {
  const icon = L.divIcon({className: '', html: '<div class="pin" style="background:' + r.szin + '">' + esc(r.osszes ? r.szabad : '?') + '</div>', iconSize: [32, 32], iconAnchor: [16, 16]});
  L.marker([r.lat, r.lon], {icon}).addTo(map).bindPopup('<b>' + esc(r.nev) + '</b><br>' + esc(lbl(r)) + '<br><small>' + esc(r.hely) + '</small><br><a href="' + esc(r.gmaps) + '">Navigáció →</a>');
  pts.push([r.lat, r.lon]);
});
map.fitBounds(pts, {padding: [24, 24]});
} else { document.getElementById('map').style.display = 'none'; }
// A GitHub Pages ~10 percig gyorsítótárazza az oldalt, ezért a sima újratöltés régi adatot adhat.
// Egyedi ?t= paraméterrel mindig a legfrissebb változatot kérjük le.
function fresh() {
  const b = document.getElementById('refresh');
  if (b) { b.textContent = 'Frissítés…'; b.disabled = true; }
  location.replace(location.pathname + '?t=' + Date.now());
}
setTimeout(fresh, 5 * 60 * 1000);
document.addEventListener('visibilitychange', () => { if (document.hidden) return; live(); if (Date.now() - new Date(T) > 7 * 60000) fresh(); });
}
</script></body></html>
"""


def gmaps(r):
    return f"https://www.google.com/maps/search/?api=1&query={r['lat']},{r['lon']}"


def main(now=None, cristo_row=None, extra=None):
    """Elkészíti az out/ mappát. cristo_row: a kikötő sora a percenkénti mérésből (ilyenkor azt
    nem kérdezzük le újra); extra: percenkénti minták a naplóba [(idő, név, szabad, összes)]."""
    now = now or datetime.now(TZ)
    rows = []
    for i, t in enumerate(TARGETS):
        if i == 0 and cristo_row is not None:
            row = dict(cristo_row)
            if extra:
                row["_nincs_naplo"] = True   # a percenkénti minták mennek a naplóba
            rows.append(row)
            continue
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
        cnt = (f"{r['szabad']}/{r['összes']} " + ("oszlopon van szabad hely" if r.get("egység") == "oszlop" else "szabad")) if r["összes"] else r["állapot"]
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
        f"**Frissítve: {now:%Y.%m.%d. %H:%M}** (spanyol idő) · kb. 7 percenként frissül (az appban a kikötő percenként)",
        "",
        f"🗺️ **[Színes térkép](https://{REPO.split('/')[0]}.github.io/{REPO.split('/')[1]}/)**",
        "",
        "| | Töltő | Állapot | Hely | Térkép |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        cnt = (f"**{r['szabad']}/{r['összes']}** " + ("oszlopon van szabad hely" if r.get("egység") == "oszlop" else r["állapot"])) if r["összes"] else r["állapot"]
        lines.append(f"| {EMOJI[r['állapot']]} | {r['név']} | {cnt} | {r['megjegyzés']} "
                     f"| [megnyit]({gmaps(r)}) |")
    lines += ["", "🟢 van szabad hely · 🔴 mind foglalt · 🟠 nem működik · "
              "⚪ nincs élő adat (nem az Iberdrola rendszerében van)", "",
              "Forrás: az iberdrola.es töltőtérképének nyilvános adatai."]
    data = [app_row(r) for r in rows]
    recs = naplo.update(os.environ.get("NAPLO_IN", "naplo.csv"), f"{OUT}/naplo.csv", now, rows, extra)
    st = naplo.stats(recs, [t[0] for t in TARGETS])
    print(f"Napló: {len(recs)} sor, statisztika {len(st)} töltőre")
    page = (PAGE.replace("__LIVE__", LIVE_TOPIC).replace("__TIME__", f"{now:%H:%M}").replace("__ISO__", json.dumps(now.isoformat()))
                .replace("__STATS__", json.dumps(st, ensure_ascii=False).replace("</", "<\\/"))
                .replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/")))
    with open(f"{OUT}/index.html", "w", encoding="utf-8") as f:
        f.write(page)
    open(f"{OUT}/.nojekyll", "w").close()
    for fn in os.listdir("web"):  # app-ikon és manifest
        shutil.copy(os.path.join("web", fn), OUT)
    with open(f"{OUT}/README.md", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
