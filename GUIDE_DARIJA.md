# AquaSmart - Guide b'darija (men el bdaya 7ata el lekher)

Had el guide ywarrik kifach tkhaddem kolchi: el noyau, AquaSmart, el login, w el ESP32.
Tab3ou el marahil b el ordre.

```
ESP32 --WiFi/MQTT--> Mosquitto --> agent.py (AquaSmart, port 5000) --> dashboard
                                        ^   \--> alertes --> noyau
noyau (port 8000) --souscription--> /tenant/activate (yeb3ath TENANT_ID + cle tak_...)
```

Kol entreprise ta3tiha el noyau **ID** (TENANT_ID) w **cle** (`tak_...`).
Bihom tdkhol l dashboard ta3ha, w bihom el ESP32 ta3ha yeb3ath el mesures. Entreprise ma tchoufch ta3 okhra.

---

## 0. Wach lazem tkoun 3andek

**Materiel**
- ESP32 (DevKit) + cable USB (ta3 data, machi ghir charge)
- Capteur ultrason waterproof **A02YYUW / SEN0311**
- Capteur ta3 lma (wet probe, module b pin DO) l el bac li ta7t el reservoir
- Fils dupont

**F el PC (Windows)**
- **Python 3.10+** (ki tinstalli cochi "Add to PATH")
- **Docker Desktop** (lazem ykoun lancé, el baleine khadra)
- **Arduino IDE 2** + board package **esp32 by Espressif** + library **PubSubClient**
- Driver **CP210x** ida el PC ma yechoufch el ESP32
- El dossier ta3 el noyau: `C:\Users\mouha\Downloads\noyau`
- El dossier ta3 AquaSmart: `C:\Users\mouha\Downloads\aquasmart\aquasmart`

**Reseau**: el ESP32 w el PC lazem ykounou f **nafs el WiFi**.

---

## 1. El branchement (cablage)

| Capteur | Fil | ESP32 |
|---|---|---|
| Ultrason A02YYUW | Rouge (VCC) | 5V (VIN) |
| | Noir (GND) | GND |
| | Jaune (TX) | GPIO16 |
| | Blanc (RX) | GPIO17 |
| Wet probe | VCC | 3.3V |
| | GND | GND |
| | DO | GPIO27 |

- Rakkeb el ultrason **f el fou9** ta3 el reservoir, ychouf **l ta7t** 3la el lma, droit.
- 7at el wet probe **f el bac ta7t** el reservoir.

---

## 2. Lanci el noyau (port 8000)

PowerShell jdida:
```
cd C:\Users\mouha\Downloads\noyau
.\start.bat
```
Khalliha m7lola. Hal http://localhost:8000 bach tet2akked ykhdem.

**Ida ma kanch 3andek compte admin** (marra wa7da berk):
```
cd C:\Users\mouha\Downloads\noyau
$env:DATABASE_URL="sqlite:///./noyau_test.db"
.\venv\Scripts\python.exe scripts\create_admin.py
```
(Comptes ta3 test li kaynin deja: admin `prof@test.dz`, entreprise `boss@test.dz`.)

---

## 3. Lanci AquaSmart (Mosquitto + InfluxDB + agent.py)

PowerShell okhra:
```
cd C:\Users\mouha\Downloads\aquasmart\aquasmart
docker compose up --build
```
Khalliha m7lola. Lazem tchouf f el logs: `MQTT connected` w `API + dashboard on http://0.0.0.0:5000`.

Test: hal http://localhost:5000/health -> lazem yeb3atlek `"status":"ok"`.

**Windows Firewall**: khalli el port **1883** (MQTT) w **5000** m7loulin, sinon el ESP32 ma yweslch.
F PowerShell **en administrateur**:
```
netsh advfirewall firewall add rule name="AquaSmart MQTT" dir=in action=allow protocol=TCP localport=1883
netsh advfirewall firewall add rule name="AquaSmart API" dir=in action=allow protocol=TCP localport=5000
```

---

## 4. Sajjel AquaSmart f el noyau (marra wa7da berk)

PowerShell tlata:
```
cd C:\Users\mouha\Downloads\aquasmart\aquasmart
python register_noyau.py --admin-email prof@test.dz --admin-password <mot_de_passe_admin>
```
Lazem tchouf `submit: 200`, `certify: 200`, `publish: 200`.

- Ida 9alek "Un agent avec ce slug existe deja": normal, raho msajjel deja. 3awed nafs el commande b l admin, ydir certify w publish berk.
- Bla admin: `python register_noyau.py`, men ba3d dkhol l http://localhost:8000/admin w dir **Certifier** men ba3d **Publier** 3la AquaSmart.

---

## 5. L'entreprise tsouscri (hna yetkhla9 el ID)

1. Hal http://localhost:8000/connexion w dkhol b compte entreprise (mathalan `boss@test.dz`),
   wela dir compte jdid f **/inscription**.
2. Rou7 l **Catalogue** -> l9a **AquaSmart** -> **Souscrire**.
3. Rou7 l **Mon compte**: lazem AquaSmart ykoun **Actif** (khder).
   - Ida **Suspendu**: AquaSmart ma kanch lancé (marhla 3). Lanci w 3awed souscrire.
4. Kopi **la cle API du tenant** (tebda b `tak_...`).

---

## 6. Dkhol l dashboard (el login)

1. Hal http://localhost:5000 -> ywarik page **Connexion**.
2. Colli la cle `tak_...` w dir **Ouvrir mon tableau de bord**.
3. Tchouf dashboard ta3 entreprise ta3ek berk.
4. Habet l carte **Mon ESP32**: fiha `TENANT_ID`, `TENANT_KEY`, `MQTT_HOST` w el topic. Kopihom, t7ajhom f el marhla jaya.

**Déconnexion** f el sidebar.

---

## 7. El firmware ta3 el ESP32

1. Arduino IDE -> File -> Open -> `firmware\aquasmart_esp32\aquasmart_esp32.ino`
2. Library Manager -> installi **PubSubClient** (Nick O'Leary).
3. Beddel el fou9 ta3 el fichier:
   ```
   const char* WIFI_SSID     = "esm_el_wifi";
   const char* WIFI_PASSWORD = "mot_de_passe_wifi";
   const char* MQTT_HOST     = "192.168.1.XX";   // IP ta3 el PC
   const char* TENANT_ID     = "...";            // men carte Mon ESP32
   const char* TENANT_KEY    = "tak_...";        // men carte Mon ESP32
   ```
   **IP ta3 el PC**: f PowerShell dir `ipconfig` w chouf **Adresse IPv4** ta3 el carte WiFi.
   **Machi** `localhost`: el ESP32 machi howa el PC.
4. Tools -> Board -> **ESP32 Dev Module**, Tools -> Port -> el port ta3 el ESP32 (COMx).
5. **Upload**. Ida b9a "Connecting....." bezzaf, dir press 3la bouton **BOOT** ta3 el ESP32.
6. Serial Monitor **115200**: lazem tchouf `WiFi OK`, `MQTT ... OK`, w kol 5 secondes `PUB aquasmart/.../telemetry`.
7. Rja3 l dashboard: el pill tweli **En ligne** w el niveau yban.

---

## 8. Test bla ESP32 (simulateur)

Ida ma 3andekch el hardware, el simulateur ydir kima el ESP32:
```
cd C:\Users\mouha\Downloads\aquasmart\aquasmart
pip install paho-mqtt
python simulator.py --tenant <TENANT_ID> --key <TENANT_KEY>
```
- `--leak`: el lma ten9as b sor3a w el bac yetbell -> tchouf les alertes (baisse rapide, bac humide).
- Ctrl+C bach t7absou. Ba3d 60 s bla données tji alerte "Pas de données".

Les alertes yeb3athhom AquaSmart tani l el noyau: tchoufhom f **Mon compte** (Derniers evenements recus).

---

## 9. Calibration ta3 el reservoir

Kis b metre:
- `EMPTY_DISTANCE_CM` = el masafa mel capteur 7ata l9a3 (reservoir fargh). Par defaut 120.
- `FULL_DISTANCE_CM` = el masafa mel capteur 7ata el lma ki ykoun 3amer. Par defaut 20.

Beddelhom f `docker-compose.yml` (service `agent`) men ba3d:
```
docker compose up --build
```
Niveau % = (EMPTY - distance) / (EMPTY - FULL) x 100.
Seuil ta3 niveau bas: `LOW_LEVEL_PCT` (par defaut 20 %).

---

## 10. Ida ma khdemch

| Mochkil | 3lach | El 7al |
|---|---|---|
| Souscription **Suspendu** f Mon compte | AquaSmart ma kanch lancé wa9t souscrire | Lanci `docker compose up`, 3awed souscrire |
| Login: "Cle inconnue" | Cle ghalta wela souscription annulée | 3awed kopi `tak_...` men Mon compte |
| `register_noyau.py`: connection refused | El noyau ma khdemch | Lanci `start.bat` (marhla 2) |
| Serial: `MQTT failed (-2)` | IP ghalta wela firewall | `ipconfig`, w rules ta3 firewall (marhla 3) |
| Serial `PUB` ok bessah dashboard "Hors ligne" | TENANT_ID wela TENANT_KEY ghaltin | Chouf logs ta3 docker: `Rejected message`. 3awed kopihom men Mon ESP32 |
| Serial: WiFi `.....` bla 7bes | SSID/mot de passe ghaltin, wela WiFi 5 GHz | ESP32 ychouf **2.4 GHz** berk |
| `Ultrasonic: no valid reading` / distance 0 | TX/RX m9loubin | Beddel GPIO16 w GPIO17 |
| Niveau ghalet | Calibration | Marhla 9 |
| Wet probe dima "Mouillé" | Module ye9ra 3aks | Beddel `WET_ACTIVE_LOW` f el `.ino` |
| Port 5000 / 1883 deja mosta3mel | Haja okhra khaddama | Sakkar-ha wela `docker compose down` w 3awed |

Logs ta3 AquaSmart: `docker compose logs -f agent`

---

## 11. Twa99ef kolchi

- AquaSmart: Ctrl+C, wela `docker compose down`
- El noyau: Ctrl+C f el PowerShell ta3ou

---

## 12. GitHub

```
cd C:\Users\mouha\Downloads\aquasmart\aquasmart
git init
git add .
git commit -m "AquaSmart v1 + login noyau"
git branch -M main
git remote add origin https://github.com/ELNtEL/aquasmart.git
git push -u origin main
```
**Ma tpushich** `TENANT_KEY` w mot de passe ta3 el WiFi: 9bel `git add`, rejja3 f el `.ino` el valeurs `PASTE_TENANT_ID`, `PASTE_TENANT_KEY`, `YOUR_WIFI`, `YOUR_PASSWORD`.
El `.gitignore` ynahhi deja les fichiers `.db`.
