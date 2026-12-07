#!/usr/bin/env python3
"""Napi egyszeri ellenőrzés: kiadja-e már az Iberdrola az élő töltőadatot?

Kimenet (GITHUB_OUTPUT): ok=true/false, mode=socket/post/none, summary=...
"""
import json
import os

import monitor as m

IDS = [cupr for _cp, cupr, _n in m.POSTS]


def main():
    mode, recs = "none", []
    try:
        recs = m.socket_status_web(IDS)
        if recs:
            mode = "socket"
    except Exception as e:  # noqa: BLE001
        print("Csatlakozónkénti adat: nincs –", e)
    if not recs:
        try:
            recs = m.socket_status_list(IDS)
            if recs:
                mode = "post"
        except Exception as e:  # noqa: BLE001
            print("Oszloponkénti adat: nincs –", e)

    free = sum(1 for r in recs if r["status"] == "AVAILABLE")
    if mode == "none":
        summary = "Az Iberdrola továbbra sem ad élő adatot."
    else:
        kind = "csatlakozónként" if mode == "socket" else "oszloponként"
        summary = f"Az Iberdrola újra ad élő adatot ({kind}). Most {free}/{len(recs)} szabad."
    print(summary)
    if mode != "none":
        title, text = m.describe(recs, mode, free, len(recs))
        with open("napi_uzenet.json", "w", encoding="utf-8") as f:
            json.dump({"title": "✅ Újra van Iberdrola-adat · " + title,
                       "message": text + "\nA percenkénti figyelés és a térkép újraindult."}, f, ensure_ascii=False)
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"ok={'true' if mode != 'none' else 'false'}\nmode={mode}\nsummary={summary}\n")


if __name__ == "__main__":
    main()
