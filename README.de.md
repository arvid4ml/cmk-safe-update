<p align="center">
  <img src="docs/ablauf.de.png" alt="Blaupause: eine Treppe von Checkmk 2.4.0p15 über 2.4.0p43 zu 2.5.0p23, unter jeder Stufe ein Backup, gestrichelte Rollback-Pfeile zurück nach unten und die sechs Phasen eines Laufs" width="100%">
</p>

<h1 align="center">cmk-safe-update</h1>

<p align="center">
  <b>Aktualisiert eine Checkmk-Raw/Community-Site Schritt für Schritt auf die neueste Version,<br>mit Backup vor jedem Schritt und Rollback, wenn ein Schritt scheitert.</b>
</p>

<p align="center">
  <img alt="Status: Alpha" src="https://img.shields.io/badge/Status-Alpha-C75B9B?style=flat-square">
  <img alt="Skript-Version 2.4-alpha" src="https://img.shields.io/badge/Skript-v2.4--alpha-3E9BD6?style=flat-square">
  <img alt="Lizenz: MIT" src="https://img.shields.io/badge/Lizenz-MIT-6F9436?style=flat-square">
  <img alt="Python 3.9+" src="https://img.shields.io/badge/Python-3.9%2B-B8860B?style=flat-square&logo=python&logoColor=white">
</p>

<p align="center"><a href="README.md">English</a> · <b>Deutsch</b></p>

---

> [!WARNING]
> **Alpha, ohne Gewähr.** Das Skript läuft als root und verändert ein produktives Monitoring-System. Probiere es zuerst auf einer Test-VM aus und lege vor jedem echten Lauf einen VM-Snapshot an. Der Code wurde mehrfach geprüft und ist mit 52 Tests gegen ein nachgestelltes `omd` abgedeckt; an einer echten Checkmk-Site wurde das Skript dabei **nicht** ausgeführt.

## Kurzfassung

`cmk_safe_update.py` ist eine einzelne Python-Datei. Sie liest den offiziellen Versionskatalog von Checkmk, ermittelt den Update-Pfad für dein Betriebssystem selbst und geht ihn Schritt für Schritt: zuerst der neueste Patch der aktuellen Major-Version, dann jede folgende Major-Version, ohne eine zu überspringen (zum Beispiel `2.4.0p15 → 2.4.0p43 → 2.5.0p23`). Pakete werden vor der Installation per SHA-256 und GPG-Signatur geprüft. Vor jedem Schritt wird die Site mit `omd backup` gesichert, nach jedem Schritt auf Gesundheit geprüft und bei einem Fehler aus dem Backup wiederhergestellt.

## Für wen

| Passt | Passt nicht |
|---|---|
| Admins eines **einzelnen Checkmk-Raw/Community-Servers** auf Debian, Ubuntu, RHEL-kompatiblen Systemen oder SLES | Checkmk Pro / Ultimate / Cloud / MSP (das Skript lehnt sie ab) |
| Sites, die mehrere Patch- oder Major-Versionen zurückliegen | Docker-Container und die Checkmk-Appliance |
| Wartungsfenster, auch unbeaufsichtigt (Cron) | Daily Builds und Beta-Versionen |
| Server ohne Internet, mit kopiertem Katalog, Schlüssel und Paketen | Verteilte Umgebungen in einem Rutsch (erst die Remote-Sites einzeln, zuletzt die Zentrale) |

Sinnvoll ist es, wenn du den manuellen Ablauf aus der Checkmk-Dokumentation (Backup, Paket installieren, `omd update`, prüfen) jedes Mal gleich haben willst, mit Log und Rückweg.

## Schnellstart

Immer als root ausführen. Mit [uv](https://docs.astral.sh/uv/getting-started/installation/) gibt es farbige Ausgabe; ohne uv läuft das Skript mit normalem `python3` (nur Standardbibliothek).

```bash
# 1. Skript holen und prüfen (siehe „Prüfsummen“)
curl -LO https://raw.githubusercontent.com/arvid4ml/cmk-safe-update/main/cmk_safe_update.py
curl -LO https://raw.githubusercontent.com/arvid4ml/cmk-safe-update/main/SHA256SUMS
sha256sum -c SHA256SUMS
chmod 700 cmk_safe_update.py

# 2. Stand anzeigen. Ändert nichts.
sudo python3 cmk_safe_update.py --status

# 3. Probelauf: Plan, Vorprüfungen, Download und Prüfung. Die Site bleibt unverändert.
sudo python3 cmk_safe_update.py --site mysite --dry-run

# 4. Update mit Rückfragen und den Konflikt-Dialogen von omd
sudo python3 cmk_safe_update.py --site mysite

# 5. Unbeaufsichtigt: Ein Konflikt bricht den Schritt ab und löst den automatischen Rollback aus
sudo python3 cmk_safe_update.py --site mysite --non-interactive --yes
```

Mit uv: `uv` für root verfügbar machen (zum Beispiel `/usr/local/bin/uv`), dann direkt `./cmk_safe_update.py …` aufrufen. Einmalig empfohlen: `uv lock --script cmk_safe_update.py` und `export UV_PYTHON_PREFERENCE=only-system`.

Offline: `--versions-file stable_downloads.json --pubkey-file Check_MK-pubkey.gpg --pkg-dir DIR`.

## Parameter

| Parameter | Vorgabe | Wirkung |
|---|---|---|
| `--site NAME` | die einzige Site | Site, die aktualisiert wird; mehrfach möglich |
| `--all-sites` | aus | Alle Sites dieses Hosts, alphabetisch |
| `--status` | aus | Versionen, Sites und Update-Pfade anzeigen; ändert nichts |
| `--dry-run` | aus | Nur Plan, Vorprüfungen, Download und Prüfung |
| `--non-interactive` | aus | Keine Dialoge; ein Konflikt bricht den Schritt ab |
| `--yes` | aus | Die Rückfrage des Skripts mit Ja beantworten |
| `--rollback BACKUP` | – | Site aus einer Backup-Datei wiederherstellen |
| `--rollback-mode ask\|auto\|none` | `ask` (mit `--non-interactive`: `auto`) | Was bei einem gescheiterten Schritt passiert |
| `--min-age-days N` | `0` | Nur Versionen, die mindestens N Tage alt sind; jüngere Schritte werden verschoben (Exitcode 5) |
| `--backup-once` | aus | Nur ein Backup vor dem ersten Schritt |
| `--backup-dir DIR` | `/var/backups/checkmk` | Ablage der Backups |
| `--keep-backups N` | `5` | Je Site die N neuesten Backups behalten (`0` = alle); Backups des laufenden Laufs werden nie gelöscht |
| `--allow-unsigned-deb` | aus | `.deb` ohne eingebetteten GPG-Signaturblock zulassen (nur SHA-256). **Schwächt die Sicherheit.** |
| `--gpg-fingerprint FPR` | Checkmk-Release-Schlüssel | Erwarteter Fingerprint des Signaturschlüssels |
| `--pkg-dir DIR` | `/var/tmp/cmk_update_pkgs` | Download-Verzeichnis; muss allein root gehören |
| `--versions-file DATEI` | – | Lokaler Katalog (offline) |
| `--pubkey-file DATEI` | – | Lokaler Signaturschlüssel (offline) |
| `--distributed-ok` | aus | Bestätigt, dass die Reihenfolge im verteilten Monitoring geklärt ist |
| `--ignore-blockers` | aus | Trotz blockierender Vorprüfung weitermachen. **Schwächt die Sicherheit.** |
| `--cleanup` | aus | Danach unbenutzte Checkmk-Versionen entfernen; Versionen, die ein Backup braucht, bleiben |
| `--plain` | aus | Einfache Textausgabe |
| `-v`, `--verbose` | aus | Debug-Ausgabe auch auf der Konsole |

Exitcodes: `0` OK · `1` Update oder Prüfung gescheitert · `2` nicht root / kein Terminal · `3` läuft bereits · `4` unerwarteter Fehler · `5` verschoben · `130` abgebrochen.

## Wie sicher ist das

Was das Skript zum Schutz tut:

| Schutz | Einzelheit |
|---|---|
| Geprüfte Pakete | SHA-256 aus dem Katalog (per TLS mit Zertifikatsprüfung geladen) **und** eine verpflichtende GPG-Signatur des fest hinterlegten Checkmk-Schlüssels. Bei `.deb` werden die signierten Inhalts-Hashes mit dem Paket verglichen; Pakete mit doppelten oder zusätzlichen Bestandteilen werden abgelehnt |
| Backup vor jedem Schritt | `omd backup`; danach wird das ganze Archiv zurückgelesen und geprüft, bevor das Update beginnt |
| Vorprüfungen | Platz für Backups, Versionen und Pakete; MKPs und lokale Dateien; pip-Module; nicht aktivierte Änderungen; verteiltes Monitoring |
| Gesundheitscheck nach jedem Schritt | `omd status` muss alles als laufend melden; die Login-Seite muss lokal antworten |
| Rollback | Automatisch oder auf Rückfrage aus dem Backup des gescheiterten Schritts; das Archiv wird gelesen und der Site zugeordnet, bevor etwas überschrieben wird |
| Abbrüche | Strg+C, SIGTERM und eine abgerissene SSH-Sitzung werden während Paketinstallation, Backup, Update, Restore und Start zurückgehalten und an der nächsten sicheren Stelle ausgeführt |
| Keine Major-Version wird übersprungen | Der Pfad wird in Einzelschritte zerlegt |
| Nur ein Lauf gleichzeitig | Sperrdatei; Dateien entstehen nur für root lesbar (umask 077) |
| Nachvollziehbarkeit | Vollständiges Log und eine Statusdatei je Site |

Ergebnisse der Code-Reviews (v2.3 und v2.4):

- Kein Shell-Aufruf: Jedes Kommando ist eine Argumentliste; Site-Namen werden für `su` gequotet. Kommandos als Site-Benutzer bekommen keinen Zugriff auf das Terminal von root.
- Keine Zugangsdaten, keine Telemetrie. Netzwerkziele sind `download.checkmk.com` (nur HTTPS, Weiterleitungen nur innerhalb von `*.checkmk.com`), `127.0.0.1` für den Gesundheitscheck und PyPI, wenn uv `rich` installiert.
- Dateinamen aus dem Katalog werden geprüft, bevor sie in Pfaden oder URLs landen.
- Der hinterlegte Fingerprint `B1E7 1065 75B7 23F0 0611 C612 434D AC48 C450 3261` stimmte am 07.12.2026 mit dem Schlüssel überein, den `download.checkmk.com` ausliefert. Vergleiche ihn selbst mit der Checkmk-Dokumentation.
- Die Update-Pfade wurden aus dem echten Katalog für Ubuntu 22.04/24.04, Debian 12, EL 8/9 und SLES 15 SP6 richtig berechnet; unter Ubuntu 20.04 hält das Skript richtig an und verlangt ein OS-Upgrade.

Was v2.4-alpha nach drei Prüfrunden behoben hat (zwei kritische Prüfer, ein Abschluss-Review):

- `.deb`-Signaturen sind Pflicht; präparierte Pakete (doppelte oder zusätzliche Bestandteile, fremder Schlüssel, Signaturblock aus einem anderen Paket) werden abgelehnt.
- RPM-Pakete brauchen eine gültige Signatur des hinterlegten Checkmk-Schlüssels, nicht irgendeines Schlüssels im RPM-Schlüsselbund.
- Strg+C oder SIGTERM beendet `omd` nicht mehr mitten in Backup, Update oder Restore und rollt kein gelungenes Update mehr zurück.
- `--rollback` findet bei Namen wie `prod_2` die richtige Site und prüft vorher das Archiv.
- Die Optionen für das unbeaufsichtigte `omd update` ab 2.5 stehen jetzt hinter dem Kommando `update`, wie es der omd-Quelltext verlangt.
- Ein Probelauf schreibt keinen Status mehr; die Backup-Rotation verwechselt `prod` und `prod_2` nicht mehr; eine nicht schreibbare Statusdatei überspringt die Fehlerbehandlung nicht mehr.

Bekannte Grenzen:

1. **In diesen Reviews nie an einer echten Site gelaufen.** Der Ablauf ist nur mit einem nachgestellten `omd` getestet.
2. **RPM-Zweig auf keinem echten RPM-System getestet.** Die Prüfung wertet die Ausgabe von `rpm -Kv` aus und lehnt alles ab, was sie nicht erkennt; schlimmstenfalls wird ein Paket zu Unrecht abgelehnt. Der Checkmk-Schlüssel wird dauerhaft in den RPM-Schlüsselbund des Systems eingetragen, auch bei `--dry-run`.
3. **`omd update` ab 2.5:** Die Reihenfolge der Optionen folgt dem Quelltext von omd 2.5.0; die Checkmk-Dokumentation zeigt eine andere. Ausgeführt wurde hier keine von beiden.
4. **Echte `.deb`-Prüfung:** Der Signaturblock des echten Pakets `check-mk-raw-2.4.0p43` wurde mit dem echten Checkmk-Schlüssel als gültig erkannt. Die Inhalts-Hashes sind mit erzeugten Testpaketen geprüft, nicht mit dem 286 MB großen Original.
5. **Der Gesundheitscheck ist flach:** Er belegt nicht, dass Checks, Benachrichtigungen oder Agenten funktionieren.
6. **Backups enthalten Geheimnisse** (Passwort-Hashes, Automation-Keys). Sie sind nur für root lesbar, aber nicht verschlüsselt.
7. **Interaktiver Modus:** Strg+C geht an `omd` selbst, das das Update dann von sich aus abbricht.

## Tests

```bash
python3 -m unittest discover -s tests
```

52 Tests, ohne root, ohne Netz, ohne Checkmk (einige brauchen `gpg`). Sie decken ab: Pfadplanung, Katalogprüfung, die Signaturprüfung der Pakete mit einem erzeugten Schlüssel, die Auswertung der RPM-Ausgabe, die Site-Erkennung beim Rollback, das Verhalten bei Abbruch und den kompletten Update-Ablauf gegen ein nachgestelltes `omd`: Erfolg, Konflikt, gescheiterter Gesundheitscheck mit Rollback, Abbruch während eines Updates, Probelauf.

## Zurückrollen

Jedes Backup ist eine vollständige Kopie der Site: `/var/backups/checkmk/<site>/<site>_<version>_vor-<ziel>_<zeit>.tar.gz`.

```bash
# Mit dem Skript (stoppt die Site, stellt sie wieder her, startet und prüft sie)
sudo python3 cmk_safe_update.py --site mysite --rollback /var/backups/checkmk/mysite/<backup>.tar.gz

# Von Hand, falls das Skript selbst das Problem ist
omd stop mysite
omd restore --reuse --kill /var/backups/checkmk/mysite/<backup>.tar.gz
omd start mysite
```

- Die Checkmk-Version, mit der das Backup entstand, muss noch installiert sein. Das Skript prüft das; `--cleanup` entfernt eine solche Version nie.
- Ein Rollback setzt die Site auf den Zeitpunkt des Backups zurück. Alles, was danach geändert wurde, geht verloren.
- Die Pakete der neueren Versionen bleiben installiert und stören nicht.
- Ein VM-Snapshot ist der zweite Rückweg und deckt auch das Betriebssystem ab.

Nach einem erfolgreichen Update von Hand: inkompatible Werks in der GUI quittieren, Service-Discovery ausführen, Agenten auf den Hosts aktualisieren.

## Ablage

| Was | Wo |
|---|---|
| Log | `/var/log/cmk_safe_update/update_<datum>.log` |
| Status | `/var/lib/cmk_safe_update/state_<site>.json` |
| Backups | `/var/backups/checkmk/<site>/` |
| Pakete | `/var/tmp/cmk_update_pkgs/` |

## Prüfsummen

`cmk_safe_update.py` v2.4-alpha, so wie in diesem Repository abgelegt:

```text
SHA-256  40bcbfafbebc913afe93b666c71b10c19d710da3090c1c9f66e0651a0100b32c
SHA-512  0726b4ca8ed9d3e4f3c3b95290c5c107a023f58e33d2206cf72b0007cb8f439bc2cc75ae8771b8e47727a1cafd126a29292224e87c36c017ba008d7aa5793616
```

```bash
sha256sum -c SHA256SUMS      # macOS: shasum -a 256 -c SHA256SUMS
```

Eine passende Prüfsumme zeigt, dass deine Kopie die hier geprüfte Datei ist. Sie beweist nicht, dass der Code fehlerfrei ist; lies ihn, bevor du ihn als root ausführst.

## Lizenz

[MIT](LICENSE). Checkmk ist eine Marke der Checkmk GmbH. Dieses Projekt ist unabhängig und steht in keiner Verbindung zur Checkmk GmbH.
