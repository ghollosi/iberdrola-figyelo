# Iberdrola töltő figyelő – Xàbia

Push-értesítést küld, amikor a **Parking Santísimo Cristo del Mar** (Xàbia, kikötő) Iberdrola töltőpontján 0 szabad helyről legalább 1 szabad lesz.

## Hogyan működik
- GitHub Actions 15 percenként indítja, egy futás ~14 percig **percenként** kérdezi le az iberdrola.es webes végpontját (tartalék: a térkép-lista végpont).
- Csak akkor szól, amikor a „tele” állapot megszűnik (nem spammel, amíg szabad marad).
- Csendes időszak: 23:00–07:00 (Madrid) – állítható: `ACTIVE_HOURS` a `.github/workflows/monitor.yml`-ben (`""` = egész nap).

## Értesítés a telefonra (ntfy)
1. Telepítsd az **ntfy** appot (App Store / Google Play, ingyenes, regisztráció nélkül).
2. „+” → téma (topic): `gabor-javea-toltes-a1693031` → Subscribe.
3. GitHub → Actions → „Iberdrola töltő figyelő” → **Run workflow** → teszt-értesítés érkezik.

Opcionális Telegram: Settings → Secrets → `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.

## Beállítások
- Első futáskor a szkript kilistázza a környék töltőpontjait (cuprId + név) a naplóban, és a „CRISTO DEL MAR” nevűeket figyeli.
- Ha másik pontot szeretnél: Settings → Variables → `CUPR_IDS` = vesszővel elválasztott cuprId-k.

## Korlátok
- Nem hivatalos API – az Iberdrola bármikor megváltoztathatja.
- A GitHub időzítése néha néhány percet késik.
- A repó legyen **publikus**: így korlátlan az ingyenes Actions-idő.
