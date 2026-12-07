#!/usr/bin/env -S uv run --script
# -*- coding: utf-8 -*-
# =============================================================================================
#  cmk_safe_update.py  v2.4-alpha  -  mehrstufiges Update von Checkmk Raw/Community
#
#  ALPHA-VERSION: noch an keiner produktiven Site erprobt. Ohne Gewaehr. Zuerst auf einer
#  Test-VM ausprobieren und vor jedem echten Lauf einen VM-Snapshot anlegen.
# =============================================================================================
#
#  KURZ: Das Script ermittelt das Ziel SELBST und aktualisiert Schritt fuer Schritt, bis die
#        aktuellste fuer dieses Betriebssystem verfuegbare Checkmk-Version erreicht ist.
#        Zu grosse Spruenge werden automatisch in mehrere Updates zerlegt, z.B.:
#            2.4.0p15 -> 2.4.0p43 -> 2.5.0p23
#        Vor jedem Schritt: Backup. Nach jedem Schritt: Gesundheitscheck. Bei Fehler: Rollback
#        (interaktiv nach Rueckfrage, mit --non-interactive automatisch).
#
#  ---------------------------------------------------------------------------------------------
#  BENUTZUNG (immer als root)
#  ---------------------------------------------------------------------------------------------
#  1) Einmalig vorbereiten
#       - uv systemweit verfuegbar machen (z.B. /usr/local/bin/uv), da sudo PATH zuruecksetzt
#       - chmod 700 cmk_safe_update.py
#       - uv lock --script cmk_safe_update.py      # Lockfile mit Hashes erzeugen + mit ablegen
#       - export UV_PYTHON_PREFERENCE=only-system  # uv soll kein Python aus dem Internet laden
#       - VM-Snapshot anlegen (zusaetzlich zu den Backups des Scripts)
#
#  2) Stand anzeigen (aendert nichts)
#       ./cmk_safe_update.py --status
#
#  3) Probelauf: Plan, Vorpruefungen, Download + Pruefung der Pakete (Sites unveraendert;
#     auf RPM-Systemen wird der Checkmk-Schluessel in den RPM-Schluesselbund eingetragen)
#       ./cmk_safe_update.py --site mysite --dry-run
#
#  4) Update bis zur aktuellsten Version (interaktiv: Rueckfragen + Konflikt-Dialoge von omd)
#       ./cmk_safe_update.py --site mysite
#
#  5) Unbeaufsichtigt (z.B. Wartungsfenster/Cron): Konflikt -> Abbruch -> automatischer Rollback
#       ./cmk_safe_update.py --site mysite --non-interactive --yes
#
#  6) Rollback von Hand auf einen beliebigen gesicherten Stand
#       ./cmk_safe_update.py --rollback /var/backups/checkmk/mysite/<backup>.tar.gz
#
#  Weitere Optionen
#       --all-sites            alle Sites auf diesem Host (verteilt: erst Remote-, dann Zentrale!)
#       --min-age-days N       nur Versionen, die mind. N Tage alt sind. Zu neue Schritte werden
#                              verschoben (rc=5, Site unveraendert bzw. nur die alten Schritte)
#       --backup-once          nur ein Backup vor dem ersten Schritt (spart Platz)
#       --keep-backups N       je Site nur die N neuesten Backups behalten (Standard 5, 0 = alle;
#                              Backups des aktuellen Laufs werden nie geloescht)
#       --allow-unsigned-deb   .deb ohne GPG-Signaturblock zulassen (nur SHA256; unsicherer).
#                              Standard seit v2.4: Signatur des Checkmk-Schluessels ist Pflicht
#       --backup-dir DIR       Standard /var/backups/checkmk
#       --rollback-mode M      ask | auto | none   (Standard ask, mit --non-interactive auto)
#       --cleanup              danach unbenutzte Versionen entfernen (Rollback-Versionen bleiben)
#       --distributed-ok       Reihenfolge im verteilten Monitoring ist geklaert
#       --plain                einfache Textausgabe ohne rich
#       -v / --verbose         Debug-Ausgabe auch auf der Konsole
#  Offline (ohne Internet)
#       --versions-file stable_downloads.json  --pubkey-file Check_MK-pubkey.gpg  --pkg-dir DIR
#       uv run --offline --script cmk_safe_update.py ...
#  Ohne uv (Fallback, nur Standardbibliothek, einfache Ausgabe)
#       python3 cmk_safe_update.py --status
#
#  Ablage
#       Log      : /var/log/cmk_safe_update/update_<datum>.log   (vollstaendig, inkl. Ausgaben)
#       Status   : /var/lib/cmk_safe_update/state_<site>.json   (Verlauf, letztes Backup)
#       Backups  : /var/backups/checkmk/<site>/<site>_<version>_vor-<ziel>_<zeit>.tar.gz
#       Pakete   : /var/tmp/cmk_update_pkgs/
#
#  Exitcodes: 0 OK | 1 Update-/Pruefungsfehler | 2 nicht root/Aufruffehler | 3 laeuft bereits
#             4 unerwarteter Fehler | 5 verschoben (--min-age-days)
#             130 Abbruch (Strg+C/SIGTERM)
#
#  Nach dem Update (manuell): inkompatible Werks in der GUI quittieren, Service-Discovery,
#  Agenten auf den Hosts aktualisieren, Backups pruefen/archivieren.
#
#  Ohne Gewaehr - zuerst auf Test-VM / mit VM-Snapshot pruefen.
# =============================================================================================
#
# ---- Inline-Abhaengigkeiten (PEP 723) - werden von "uv run" automatisch aufgeloest ----
# /// script
# requires-python = ">=3.9"
# dependencies = [
#     "rich>=13.7,<15",
# ]
#
# [tool.uv]
# # Reproduzierbar + Schutz vor frisch kompromittierten Paketversionen:
# # nur Pakete beruecksichtigen, die vor diesem Datum veroeffentlicht wurden.
# exclude-newer = "2026-12-01T00:00:00Z"
# ///
"""
Technische Beschreibung
  * Versionskatalog: https://download.checkmk.com/stable_downloads.json (neuester Patch je
    Major-Version, Dateiname je Distribution, SHA256)
  * Zielbestimmung: automatisch - neuester Patch der aktuellen Major-Version, dann jede
    folgende Major-Version (ohne Ueberspringen), bis zur neuesten fuer dieses OS. Nach jeder
    Runde wird der Katalog neu geladen; erschien inzwischen eine neuere Version, geht es weiter.
  * Paketpruefung: SHA256 (Katalog) + GPG-Signatur (gepinnter Fingerprint, .deb inkl. Inhalt)
  * Systembefehle laufen ohne uv-Venv-Umgebung (child_env), damit omd/apt/dnf das
    System-Python nutzen.
"""

import argparse
import datetime
import fcntl
import hashlib
import http.client
import json
import logging
import os
import re
import shutil
import signal
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

try:  # optionale, schoenere Konsolenausgabe (ueber uv automatisch installiert)
    from rich.console import Console
    from rich.logging import RichHandler
    from rich.progress import (BarColumn, DownloadColumn, Progress, TextColumn,
                               TimeRemainingColumn, TransferSpeedColumn)
    from rich.table import Table
    HAVE_RICH = True
except ImportError:  # Fallback: reine Standardbibliothek
    HAVE_RICH = False

CONSOLE = None  # wird in setup_logging() gesetzt, wenn rich aktiv ist

__version__ = "2.4-alpha"

# ---------------------------------------------------------------- Konstanten
VERSIONS_URL = "https://download.checkmk.com/stable_downloads.json"
DOWNLOAD_BASE = "https://download.checkmk.com/checkmk"
PUBKEY_URL = DOWNLOAD_BASE + "/Check_MK-pubkey.gpg"
CHECKMK_GPG_FPR = "B1E7106575B723F00611C612434DAC48C4503261"  # lt. Checkmk-Doku
USER_AGENT = "cmk-safe-update/" + __version__
LOCKFILE = "/run/cmk_safe_update.lock"
BACKUP_DIR_GLOBAL = ["/var/backups/checkmk"]
RUN_START = time.time()
DEFERRED = []  # Sites, deren Update wegen --min-age-days (teilweise) verschoben wurde
RC_DEFERRED = 5
LOGDIR = "/var/log/cmk_safe_update"
STATEDIR = "/var/lib/cmk_safe_update"
OMD_SITES = "/omd/sites"
OMD_VERSIONS = "/omd/versions"

log = logging.getLogger("cmkupd")


# ---------------------------------------------------------------- Fehler
class UpdateError(Exception):
    """Fehler mit genauer Quellenangabe."""

    def __init__(self, msg, phase=None, cmd=None, rc=None, output=None, hint=None):
        Exception.__init__(self, msg)
        self.msg, self.phase, self.cmd, self.rc = msg, phase, cmd, rc
        self.output, self.hint = output, hint

    def report(self):
        lines = ["FEHLER: %s" % self.msg]
        if self.phase:
            lines.append("  Phase      : %s" % self.phase)
        if self.cmd:
            lines.append("  Kommando   : %s" % self.cmd)
        if self.rc is not None:
            lines.append("  Exitcode   : %s" % self.rc)
        if self.output:
            tail = "\n".join(self.output.strip().splitlines()[-25:])
            lines.append("  Ausgabe (letzte Zeilen):\n    " + tail.replace("\n", "\n    "))
        if self.hint:
            lines.append("  Hinweis    : %s" % self.hint)
        return "\n".join(lines)


class Ctx(object):
    """Merkt sich die aktuelle Phase, damit jede Fehlermeldung zeigt, WO es passiert ist."""
    phase = "Initialisierung"

    @classmethod
    def set(cls, phase):
        cls.phase = phase
        if CONSOLE is not None:
            CONSOLE.rule("[bold cyan]%s" % phase)
            log.debug("==== %s ====", phase)  # nur ins Log
        else:
            log.info("")
            log.info("==== %s ====", phase)


# ---------------------------------------------------------------- Versionen
VER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:p(\d+))?(?:\.([a-z]+))?$")


class Version(object):
    def __init__(self, s):
        m = VER_RE.match(s.strip())
        if not m:
            raise UpdateError("Unbekanntes Versionsformat: %r" % s, phase=Ctx.phase)
        self.major = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        self.patch = int(m.group(4) or 0)
        self.suffix = m.group(5)
        self.filename = self.sha256 = self.release_date = self.cls = None

    @property
    def major_str(self):
        return "%d.%d.%d" % self.major

    @property
    def base(self):
        return self.major_str + ("p%d" % self.patch if self.patch else "")

    def key(self):
        return (self.major, self.patch)

    def __str__(self):
        return self.base + ("." + self.suffix if self.suffix else "")


def omd_suffix(major):
    """Raw heisst ab 2.5 Community (Paketname + omd-Suffix)."""
    return "community" if major >= (2, 5, 0) else "cre"


# ---------------------------------------------------------------- Kommandos
def child_env():
    """Umgebung fuer omd/apt/dnf/gpg OHNE die uv-Venv.
    Sonst wuerden Hilfsskripte mit '#!/usr/bin/env python3' (Paketmanager-Hooks,
    omd-Komponenten) den Python-Interpreter der uv-Umgebung erwischen."""
    env = dict(os.environ)
    venv = env.pop("VIRTUAL_ENV", None) or (sys.prefix if sys.prefix != sys.base_prefix else None)
    for k in list(env):
        if k in ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONNOUSERSITE",
                 "CONDA_PREFIX") or k.startswith("UV_"):
            env.pop(k, None)
    parts = env.get("PATH", "").split(os.pathsep)
    if venv:
        parts = [x for x in parts if not os.path.realpath(x).startswith(os.path.realpath(venv))]
    for d in ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin"):
        if d not in parts:
            parts.append(d)
    env["PATH"] = os.pathsep.join(p for p in parts if p)
    env["DEBIAN_FRONTEND"] = "noninteractive"  # apt/dpkg nie mit Dialogen haengen lassen
    env.setdefault("LC_ALL", "C.UTF-8")         # stabile, parsebare Ausgaben
    return env


CHILD_ENV = child_env()


def qjoin(cmd):
    return " ".join(c if re.fullmatch(r"[\w./:=@%+,-]+", c) else "'%s'" % c.replace("'", "'\\''")
                    for c in cmd)


def run(cmd, check=True, dry=False, as_user=None, interactive=False, hint=None, timeout=None):
    """Fuehrt ein Kommando aus; jede Ausgabe landet im Log, Fehler mit voller Quelle."""
    if as_user:
        cmd = ["su", "-", as_user, "-c", qjoin(cmd)]
    s = qjoin(cmd)
    if dry:
        log.info("[dry-run] %s", s)
        return 0, ""
    log.debug("CMD: %s", s)
    t0 = time.time()
    p, shield = None, False
    try:
        if interactive:
            # Strg+C geht vom Terminal direkt an omd (gleiche Prozessgruppe); omd bricht dann
            # selbst geordnet ab. Hier nur warten - subprocess.call() wuerde omd nach 0,25 s
            # hart beenden (SIGKILL).
            p = subprocess.Popen(cmd, env=CHILD_ENV)
            while True:
                try:
                    rc, out = p.wait(), ""
                    break
                except KeyboardInterrupt:
                    # Kam das Signal nur an dieses Script (kill), laeuft omd normal zu Ende;
                    # der Abbruch wird dann nach dem Schritt ausgefuehrt.
                    Critical.pending = True
                    log.warning("Abbruch angefordert - warte auf das Ende von %s ...", cmd[0])
        else:
            # Eigene Session ohne Terminal in zwei Faellen:
            #  * kritische Abschnitte: Strg+C im Terminal geht sonst an die ganze Prozessgruppe
            #    und wuerde omd backup/update/restore direkt abbrechen;
            #  * Kommandos als Site-User: dessen Code (.profile, mkp) darf keinen Zugriff auf
            #    das Terminal von root bekommen (Tastatureingaben einschleusen).
            shield = bool(Critical.depth or as_user)
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL if shield else None,
                                 env=CHILD_ENV, start_new_session=shield)
            raw, _ = p.communicate(timeout=timeout)
            out, rc = raw.decode("utf-8", "replace"), p.returncode
    except FileNotFoundError:
        raise UpdateError("Programm nicht gefunden: %s" % cmd[0], phase=Ctx.phase, cmd=s)
    except subprocess.TimeoutExpired:
        if p:
            try:  # eigene Session -> ganze Prozessgruppe beenden, sonst nur das Kind
                os.killpg(p.pid, signal.SIGKILL) if shield else p.kill()
            except OSError:
                p.kill()
            p.wait()
        raise UpdateError("Zeitueberschreitung", phase=Ctx.phase, cmd=s, hint=hint)
    except BaseException:
        if p and p.poll() is None:  # Abbruch von aussen: Kind nicht verwaist weiterlaufen lassen
            try:
                os.killpg(p.pid, signal.SIGTERM) if shield else p.terminate()
                p.wait(timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                pass
        raise
    for line in out.splitlines():
        log.debug("  | %s", line)
    log.debug("  -> rc=%s (%.1fs)", rc, time.time() - t0)
    if check and rc != 0:
        raise UpdateError("Kommando fehlgeschlagen", phase=Ctx.phase, cmd=s, rc=rc,
                          output=out, hint=hint)
    return rc, out


class Critical(object):
    """Strg+C/SIGTERM/SIGHUP waehrend Backup/Update/Restore/Start nur VORMERKEN.
    Ein Abbruch mitten in 'omd restore' koennte die Site unbrauchbar hinterlassen.
    Solange depth > 0 ist, startet run() Kindprozesse in einer eigenen Session.
    Der vorgemerkte Abbruch wird erst an einer sicheren Stelle ausgefuehrt
    (check_interrupt), nie beim Verlassen des Abschnitts - sonst wuerde z.B. ein
    erfolgreiches Update als Fehler behandelt und zurueckgerollt."""

    depth = 0
    pending = False

    def __init__(self, what):
        self.what, self.old = what, {}

    def _h(self, signum, _frame):
        Critical.pending = True
        log.warning("Signal %s empfangen - Abbruch erfolgt nach '%s' an sicherer Stelle.",
                    signum, self.what)

    def __enter__(self):
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            if signal.getsignal(sig) is signal.SIG_IGN:
                continue  # z.B. SIGHUP unter nohup: ignoriert lassen
            self.old[sig] = signal.signal(sig, self._h)
        Critical.depth += 1
        return self

    def __exit__(self, *exc):
        Critical.depth -= 1
        for sig, h in self.old.items():
            signal.signal(sig, h)
        return False


def check_interrupt():
    """Fuehrt einen vorgemerkten Abbruch aus. Nur an Stellen aufrufen, an denen die Site in
    einem sauberen Zustand ist."""
    if Critical.pending:
        Critical.pending = False
        raise KeyboardInterrupt()


def confirm(question, assume_yes):
    if assume_yes:
        log.info("%s -> ja (--yes)", question)
        return True
    if not sys.stdin.isatty():
        raise UpdateError("Rueckfrage noetig, aber keine TTY", phase=Ctx.phase,
                          hint="Mit --yes starten oder interaktiv ausfuehren.")
    try:
        return input("%s [j/N]: " % question).strip().lower() in ("j", "ja", "y", "yes")
    except (EOFError, OSError):  # Terminal weg (z.B. SSH abgerissen) = nein
        log.warning("Keine Antwort moeglich (Terminal geschlossen) -> nein")
        return False


def gib(b):
    return "%.1f GiB" % (b / 1024.0 ** 3)


def free_bytes(path):
    while not os.path.exists(path):
        path = os.path.dirname(path) or "/"
    return shutil.disk_usage(path).free


# ---------------------------------------------------------------- Netzwerk
class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """Weiterleitungen nur zu https://*.checkmk.com folgen (kein Downgrade, kein Fremdserver)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        host = (urllib.parse.urlsplit(newurl).hostname or "").lower()
        if not newurl.lower().startswith("https://") or \
                not (host == "checkmk.com" or host.endswith(".checkmk.com")):
            raise urllib.error.URLError("Weiterleitung abgelehnt (nur https://*.checkmk.com): %s"
                                        % newurl)
        return urllib.request.HTTPRedirectHandler.redirect_request(
            self, req, fp, code, msg, headers, newurl)


def http_get(url, dest=None, timeout=60):
    """HTTPS-Abruf mit Zertifikatspruefung (urllib-Standard). Proxy via https_proxy."""
    if not url.lower().startswith("https://"):
        raise UpdateError("Nur https:// ist erlaubt", phase=Ctx.phase, cmd="GET " + url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    opener = urllib.request.build_opener(_HttpsOnlyRedirect())
    try:
        with opener.open(req, timeout=timeout) as r:
            if dest is None:
                return r.read()
            tmp = dest + ".part"
            total = int(r.headers.get("Content-Length") or 0) or None
            with open(tmp, "wb") as f:
                if CONSOLE is not None:
                    with Progress(TextColumn("[bold]{task.description}"), BarColumn(),
                                  DownloadColumn(), TransferSpeedColumn(),
                                  TimeRemainingColumn(), console=CONSOLE,
                                  transient=True) as prog:
                        task = prog.add_task(os.path.basename(dest), total=total)
                        for chunk in iter(lambda: r.read(1 << 20), b""):
                            f.write(chunk)
                            prog.update(task, advance=len(chunk))
                else:
                    shutil.copyfileobj(r, f, 1 << 20)
            os.rename(tmp, dest)
            return None
    except urllib.error.HTTPError as e:
        raise UpdateError("HTTP %s beim Abruf" % e.code, phase=Ctx.phase, cmd="GET " + url,
                          hint="Version/Datei auf dem Server nicht vorhanden?")
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        if dest and os.path.exists(dest + ".part"):
            os.unlink(dest + ".part")
        raise UpdateError("Download fehlgeschlagen: %s" % e, phase=Ctx.phase,
                          cmd="GET " + url,
                          hint="Firewall/Proxy pruefen (https_proxy setzen) oder "
                               "--versions-file/--pubkey-file/--pkg-dir offline nutzen.")


# ---------------------------------------------------------------- Plattform
class Platform(object):
    def __init__(self):
        osr = {}
        with open("/etc/os-release") as f:
            for line in f:
                if "=" in line:
                    k, v = line.rstrip("\n").split("=", 1)
                    osr[k] = v.strip('"')
        fam_set = set((osr.get("ID", "") + " " + osr.get("ID_LIKE", "")).lower().split())
        fam = " ".join(sorted(fam_set))
        vid = osr.get("VERSION_ID", "")
        self.pretty = osr.get("PRETTY_NAME", fam)
        if "debian" in fam or "ubuntu" in fam:
            self.kind = "deb"
            self.dist = osr.get("UBUNTU_CODENAME") or osr.get("VERSION_CODENAME", "")
        elif "suse" in fam or "sles" in fam:
            maj, _, sp = vid.partition(".")
            if not maj.isdigit():
                raise UpdateError("SLES-Version nicht lesbar: %r" % vid, phase=Ctx.phase)
            self.kind = "rpm"
            # Katalog-Kennungen: sles15sp6, sles16.0
            self.dist = ("sles%s.%s" % (maj, sp or "0")) if int(maj) >= 16 else \
                ("sles%ssp%s" % (maj, sp or "0"))
        elif fam_set & {"rhel", "centos", "fedora", "rocky", "almalinux", "ol"}:
            self.kind, self.dist = "rpm", "el" + vid.split(".")[0]
        else:
            raise UpdateError("Nicht unterstuetzte Distribution: %s" % self.pretty,
                              phase=Ctx.phase)
        if not self.dist:
            raise UpdateError("Distributions-Kennung nicht ermittelbar", phase=Ctx.phase)

    def install_cmd(self, path):
        if self.kind == "deb":
            return ["apt-get", "install", "-y", "-o", "Dpkg::Options::=--force-confold", path]
        if "sles" in self.dist:
            return ["zypper", "--non-interactive", "install", path]
        return ["dnf" if shutil.which("dnf", path=CHILD_ENV["PATH"]) else "yum", "install", "-y", path]

    def owner_pkg(self, version_dir):
        f = os.path.join(version_dir, "bin", "omd")
        if self.kind == "deb":
            rc, out = run(["dpkg", "-S", f], check=False)
            return out.split(":")[0].strip() if rc == 0 else None
        rc, out = run(["rpm", "-qf", f], check=False)
        return out.strip() if rc == 0 else None

    def remove_cmd(self, pkg):
        if self.kind == "deb":
            return ["apt-get", "remove", "--purge", "-y", pkg]
        if "sles" in self.dist:
            return ["zypper", "--non-interactive", "remove", pkg]
        return ["dnf" if shutil.which("dnf", path=CHILD_ENV["PATH"]) else "yum", "remove", "-y", pkg]


# ---------------------------------------------------------------- Versionskatalog
class Catalog(object):
    """stable_downloads.json: je Major neuester Patch, Datei + SHA256 je Distribution."""

    def __init__(self, data, platform):
        if data.get("version") != 1 or "checkmk" not in data:
            raise UpdateError("Unerwartetes Format von stable_downloads.json", phase=Ctx.phase,
                              hint="Format hat sich evtl. geaendert - Script anpassen.")
        self.platform = platform
        self.majors = {}
        for _, info in data["checkmk"].items():
            v = Version(info["version"])
            rd = info.get("release_date")  # Unix-Zeit; alles andere wie "unbekannt" behandeln
            v.release_date = rd if isinstance(rd, (int, float)) and 0 < rd < 4102444800 else None
            v.cls = info.get("class")
            eds = info.get("editions", {})
            entry = (eds.get("community") or eds.get("raw") or {}).get(platform.dist)
            if entry:
                fn, sha = entry[0], entry[1].lower()
                # Katalogdaten nie ungeprueft in Pfade/URLs uebernehmen (Pfad-Traversal)
                if not re.fullmatch(r"check-mk-(raw|community)-%s[\w.+-]*\.(deb|rpm)"
                                    % re.escape(v.base), fn) or "/" in fn or ".." in fn:
                    raise UpdateError("Unzulaessiger Dateiname im Katalog: %r" % fn,
                                      phase=Ctx.phase, hint="Katalog manipuliert? Abbruch.")
                if not re.fullmatch(r"[0-9a-f]{64}", sha):
                    raise UpdateError("Unzulaessiger SHA256 im Katalog fuer %s" % fn,
                                      phase=Ctx.phase)
                v.filename, v.sha256 = fn, sha
            v.suffix = omd_suffix(v.major)
            self.majors[v.major] = v

    def sorted_majors(self):
        return sorted(self.majors)

    def newest_for_os(self):
        av = [self.majors[m] for m in self.sorted_majors() if self.majors[m].filename]
        return av[-1] if av else None

    def plan(self, current):
        """Update-Pfad ohne Major-Sprung: neuester Patch jeder Major-Version nacheinander.
        Liefert (schritte, stopgrund)."""
        steps, reason = [], None
        majors = self.sorted_majors()
        if current.major not in majors:
            raise UpdateError("Aktuelle Major-Version %s nicht im Katalog" % current.major_str,
                              phase=Ctx.phase)
        for mj in majors[majors.index(current.major):]:
            v = self.majors[mj]
            if not v.filename:
                reason = ("Checkmk %s wird fuer '%s' nicht angeboten -> zuerst OS-Upgrade "
                          "(Update-Matrix pruefen)." % (v.major_str, self.platform.dist))
                break
            if v.key() > current.key():
                steps.append(v)
        return steps, reason


# ---------------------------------------------------------------- Signaturpruefung
class Verifier(object):
    def __init__(self, workdir, fpr, pubkey_file=None, allow_unsigned_deb=False):
        self.allow_unsigned_deb = allow_unsigned_deb
        self.fpr = fpr.replace(" ", "").upper()
        if not re.fullmatch(r"[0-9A-F]{40}", self.fpr):
            raise UpdateError("--gpg-fingerprint muss 40 Hex-Zeichen haben", phase=Ctx.phase)
        stage = os.path.join(workdir, "gnupg-import")
        os.makedirs(stage, mode=0o700, exist_ok=True)
        keyfile = pubkey_file or os.path.join(workdir, "Check_MK-pubkey.gpg")
        if not pubkey_file:
            http_get(PUBKEY_URL, keyfile)
        run(["gpg", "--batch", "--homedir", stage, "--import", keyfile])
        _, out = run(["gpg", "--batch", "--homedir", stage, "--with-colons", "--fingerprint"])
        fprs = [l.split(":")[9] for l in out.splitlines() if l.startswith("fpr:")]
        if self.fpr not in fprs:
            raise UpdateError("Signaturschluessel hat nicht den erwarteten Fingerprint",
                              phase=Ctx.phase, output="gefunden: %s" % fprs,
                              hint="Moegliche Manipulation ODER Key-Rotation bei Checkmk. "
                                   "Fingerprint unabhaengig pruefen, ggf. --gpg-fingerprint.")
        # Die Schluesseldatei kann weitere Schluessel enthalten. Geprueft wird nur gegen einen
        # zweiten Schluesselbund, der AUSSCHLIESSLICH den gepinnten Schluessel enthaelt - dann
        # kann keine Signatur eines anderen Schluessels als gueltig durchgehen.
        self.home = os.path.join(workdir, "gnupg")
        os.makedirs(self.home, mode=0o700, exist_ok=True)
        pinned = os.path.join(workdir, "pinned-key.gpg")
        run(["gpg", "--batch", "--homedir", stage, "--yes", "--output", pinned,
             "--export", self.fpr])
        run(["gpg", "--batch", "--homedir", self.home, "--import", pinned])
        _, out = run(["gpg", "--batch", "--homedir", self.home, "--with-colons", "--fingerprint"])
        prim = [l for l in out.splitlines() if l.startswith("pub:")]
        self.key_fprs = [l.split(":")[9].upper() for l in out.splitlines()
                         if l.startswith("fpr:")]  # Hauptschluessel + Unterschluessel
        if len(prim) != 1 or not self.key_fprs or self.key_fprs[0] != self.fpr:
            raise UpdateError("Schluesselbund enthaelt nicht genau den gepinnten Schluessel",
                              phase=Ctx.phase, output=out)
        log.info("Signaturschluessel OK (Fingerprint %s)", self.fpr)

    def _signed_text(self, path):
        """Prueft eine Klartext-Signatur und liefert NUR den signierten Text (sonst None).
        Genau eine gueltige Signatur des gepinnten Schluessels, nichts Fehlgeschlagenes."""
        fd, status = tempfile.mkstemp(dir=self.home)
        os.close(fd)
        fd, text = tempfile.mkstemp(dir=self.home)
        os.close(fd)
        try:
            subprocess.call(["gpg", "--batch", "--homedir", self.home, "--status-file", status,
                             "--yes", "--output", text, "--decrypt", path],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, env=CHILD_ENV)
            with open(status, errors="replace") as f:
                st = [l.split() for l in f.read().splitlines() if l.startswith("[GNUPG:] ")]
            with open(text, "rb") as f:
                body = f.read(1 << 20)
        finally:
            os.unlink(status)
            os.unlink(text)
        kinds = [l[1] for l in st if len(l) > 1]
        if kinds.count("GOODSIG") != 1 or kinds.count("VALIDSIG") != 1 or \
                set(kinds) & {"BADSIG", "ERRSIG", "EXPSIG", "EXPKEYSIG", "REVKEYSIG",
                              "NO_PUBKEY"}:
            return None
        valid = [l for l in st if l[1] == "VALIDSIG"][0]
        if self.fpr not in (valid[2].upper(), valid[-1].upper()):
            return None
        return body.decode("utf-8", "replace")

    @staticmethod
    def sha256_of(path):
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    def verify(self, path, kind, sha256):
        name = os.path.basename(path)
        # 1) SHA256 aus dem per TLS geladenen Versionskatalog
        if sha256:
            got = self.sha256_of(path)
            if got != sha256:
                raise UpdateError("SHA256 von %s stimmt nicht" % name, phase=Ctx.phase,
                                  output="ist : %s\nsoll: %s" % (got, sha256),
                                  hint="Datei loeschen und neu laden; bei Wiederholung: "
                                       "Manipulation/Proxy pruefen.")
            log.info("SHA256 OK          : %s", name)
        # 2) GPG-Signatur (unabhaengig vom Katalog)
        if kind == "rpm":
            exp = os.path.join(self.home, "export.asc")
            run(["gpg", "--batch", "--homedir", self.home, "--armor", "--yes", "--output", exp,
                 "--export", self.fpr])
            # rpm prueft gegen den RPM-Schluesselbund des Systems; der Checkmk-Schluessel wird
            # dort dauerhaft eingetragen (auch im Dry-Run, sonst waere keine Pruefung moeglich).
            run(["rpm", "--import", exp])
            rc, out = run(["rpm", "-Kv", path], check=False)
            # rpm -K akzeptiert JEDEN Schluessel im RPM-Schluesselbund und meldet unsignierte
            # Pakete mit rc=0. Daher: mindestens eine gueltige Signatur genau des gepinnten
            # Schluessels verlangen und keine fehlgeschlagene Pruefung dulden.
            if rc != 0 or not rpm_signed_by(out, self.key_fprs):
                raise UpdateError("RPM ist nicht gueltig mit dem Checkmk-Schluessel signiert: %s"
                                  % name, phase=Ctx.phase, cmd="rpm -Kv " + path, rc=rc,
                                  output=out,
                                  hint="Paket NICHT installieren. Erwartet wird eine Zeile "
                                       "'... Signature, key ID %s: OK'."
                                       % self.fpr[-8:].lower())
            log.info("GPG-Signatur OK    : %s (Schluessel %s)", name, self.fpr[-16:])
            return
        # .deb: 'gpg --verify paket.deb' prueft NUR den eingebetteten Block, nicht den
        # Inhalt (getestet). Daher Signatur von _gpgbuilder + Hashes aller ar-Member.
        res = self._verify_dpkg_sig(path)
        if res is True:
            log.info("GPG-Signatur OK    : %s (inkl. Inhalts-Hashes)", name)
        elif res is None and sha256 and self.allow_unsigned_deb:
            log.warning("Kein Signaturblock in %s - wegen --allow-unsigned-deb nur ueber "
                        "SHA256 belegt (Katalog und Paket kommen vom selben Server!).", name)
        elif res is None:
            raise UpdateError("Kein GPG-Signaturblock in %s" % name, phase=Ctx.phase,
                              hint="Paket NICHT installieren. Offizielle Checkmk-Pakete sind "
                                   "signiert. Nur wenn du die Quelle sicher kennst: "
                                   "--allow-unsigned-deb.")
        else:
            raise UpdateError("GPG-Signatur/Inhalt ungueltig: %s" % name, phase=Ctx.phase,
                              hint="Paket NICHT installieren. Neu laden, Quelle pruefen.")

    def _verify_dpkg_sig(self, path):
        """True = gueltig, False = ungueltig, None = kein Signaturblock.
        Streng: Das Paket muss aus genau debian-binary, control.tar.*, data.tar.* und
        _gpgbuilder bestehen (keine doppelten oder zusaetzlichen Bestandteile), und die
        Hash-Liste wird nur aus dem tatsaechlich signierten Text gelesen."""
        try:
            members = ar_members(path)
        except ValueError as e:
            log.error("Paketarchiv ist fehlerhaft aufgebaut: %s", e)
            return False
        if "_gpgbuilder" not in members:
            return None
        content = sorted(n for n in members if n != "_gpgbuilder")
        if len(content) != 3 or content[2] != "debian-binary" or \
                not content[0].startswith("control.tar") or not content[1].startswith("data.tar"):
            log.error("Unerwartete Paketbestandteile: %s", sorted(members))
            return False
        off, size = members["_gpgbuilder"]
        if size > 64 * 1024:
            return False
        with open(path, "rb") as f:
            f.seek(off)
            data = f.read(size)
        fd, sig = tempfile.mkstemp(dir=self.home)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            text = self._signed_text(sig)
        finally:
            os.unlink(sig)
        if text is None:
            return False
        files = re.findall(r"^[ \t]*([0-9a-f]{32})[ \t]+([0-9a-f]{40})[ \t]+(\d+)[ \t]+(\S+)[ \t]*$",
                           text, re.M)
        if sorted(f[3] for f in files) != content:
            log.error("Signierte Liste passt nicht zum Paket: signiert %s, enthalten %s",
                      sorted(f[3] for f in files), content)
            return False
        for md5, sha1, sz, n in files:
            if members[n][1] != int(sz):
                return False
            h5, h1 = hashlib.md5(), hashlib.sha1()
            with open(path, "rb") as f:
                f.seek(members[n][0])
                left = members[n][1]
                while left:
                    c = f.read(min(left, 1 << 20))
                    if not c:
                        return False  # Datei kuerzer als im Kopf behauptet
                    h5.update(c)
                    h1.update(c)
                    left -= len(c)
            if (h5.hexdigest(), h1.hexdigest()) != (md5, sha1):
                log.error("Hash-Abweichung im Paketbestandteil %s", n)
                return False
        return True


def rpm_signed_by(output, fprs):
    """Wertet 'rpm -Kv' aus: True nur, wenn mindestens eine Signaturzeile mit einer
    Schluessel-ID aus fprs auf OK endet und keine Zeile fehlschlaegt.
    Beispielzeile: '    Header V4 RSA/SHA256 Signature, key ID c4503261: OK'"""
    wanted = [f.lower() for f in fprs]
    good = False
    for line in output.splitlines():
        low = line.strip().lower()
        if re.search(r":\s*(bad|nokey|nottrusted|notfound|not ok)\b", low) or "not ok" in low:
            return False
        if "signature" in low and re.search(r":\s*ok$", low):
            ids = re.findall(r"\b[0-9a-f]{8,40}\b", low)
            if any(w.endswith(i) for i in ids for w in wanted):
                good = True
            else:
                return False  # gueltige Signatur, aber von einem fremden Schluessel
    return good


def ar_members(path):
    """Bestandteile eines ar-Archivs (.deb) als {name: (offset, groesse)}.
    Kein ar-Archiv -> {}. Alles Mehrdeutige ist ein Fehler (ValueError): doppelte Namen,
    kaputte Koepfe, Groessen ueber das Dateiende hinaus. Sonst koennten diese Pruefung und
    dpkg unterschiedliche Bestandteile fuer 'den' Inhalt halten."""
    res = {}
    total = os.path.getsize(path)
    with open(path, "rb") as f:
        if f.read(8) != b"!<arch>\n":
            return res
        while True:
            hdr = f.read(60)
            if not hdr or hdr == b"\n":
                break
            if len(hdr) < 60 or hdr[58:60] != b"`\n":
                raise ValueError("defekter Kopf bei Byte %d" % (f.tell() - len(hdr)))
            name = hdr[:16].decode("ascii", "replace").strip().rstrip("/")
            raw = hdr[48:58].strip()
            if not re.fullmatch(rb"[0-9]{1,10}", raw):
                raise ValueError("ungueltige Groesse fuer %r" % name)
            size, off = int(raw), f.tell()
            if not name or name in res:
                raise ValueError("leerer oder doppelter Name %r" % name)
            if off + size > total:
                raise ValueError("%r reicht ueber das Dateiende hinaus" % name)
            res[name] = (off, size)
            f.seek(size + size % 2, 1)
    return res


# ---------------------------------------------------------------- Site-Helfer
def list_sites():
    return sorted(d for d in os.listdir(OMD_SITES) if os.path.isdir(os.path.join(OMD_SITES, d)))


def site_version(site):
    return Version(os.path.basename(os.readlink(os.path.join(OMD_SITES, site, "version"))))


def site_state(site):
    """rc: 0 = laeuft, 1 = gestoppt, 2 = teilweise"""
    return run(["omd", "status", site], check=False)


def installed_versions():
    return {d for d in os.listdir(OMD_VERSIONS) if d != "default"}


class State(object):
    """Fortschritt je Site als JSON (fuer --status und Nachvollziehbarkeit/Audit)."""

    def __init__(self, site, dry=False):
        self.dry = dry
        os.makedirs(STATEDIR, mode=0o700, exist_ok=True)
        self.path = os.path.join(STATEDIR, "state_%s.json" % site)
        self.data = {"site": site, "history": []}
        if os.path.isfile(self.path):
            try:
                with open(self.path) as f:
                    data = json.load(f)
                if isinstance(data, dict) and isinstance(data.get("history", []), list):
                    self.data = data
            except (ValueError, OSError):
                pass

    def event(self, kind, **kw):
        if self.dry:  # ein Probelauf darf nicht als echter Lauf im Status stehen
            return
        kw.update(kind=kind, time=datetime.datetime.now().isoformat(timespec="seconds"))
        self.data.setdefault("history", []).append(kw)
        self.data["history"] = self.data["history"][-200:]
        self.data.update({k: v for k, v in kw.items() if k in ("backup", "version", "status")})
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f, indent=2)
        os.rename(tmp, self.path)


# ---------------------------------------------------------------- Vorpruefungen
def prechecks(site, current, steps, args):
    warn, block = [], []
    home = os.path.join(OMD_SITES, site)
    major_jump = steps[-1].major != current.major

    # ohne -L und mit -xdev: ein Symlink ~/local -> / darf root nicht durchs ganze System schicken
    _, out = run(["find", home + "/local/", "-xdev", "(", "-type", "f", "-o", "-type", "l", ")"],
                 check=False, timeout=300)
    lf = [l for l in out.splitlines() if l.strip()]
    if lf:
        warn.append("%d lokale Datei(en) unter ~/local (Liste im Log)" % len(lf))
        for l in lf:
            log.debug("local: %s", l)

    rc, out = run(["mkp", "list"], as_user=site, check=False, timeout=180)
    if rc == 0 and re.search(r"\S", out) and "no packages" not in out.lower():
        log.info("Installierte MKPs:\n%s", out.rstrip())
        warn.append("MKPs installiert - Kompatibilitaet mit %s pruefen" % steps[-1].major_str)
    rc, out = run(["mkp", "find"], as_user=site, check=False, timeout=180)
    if rc == 0 and re.search(r"/|\.py", out):
        log.info("Unpaketierte lokale Dateien (mkp find):\n%s", out.rstrip())
        warn.append("Unpaketierte lokale Dateien vorhanden (mkp find)")

    pydir = home + "/local/lib/python3"
    if os.path.isdir(pydir):
        mods = [d for d in os.listdir(pydir) if d.endswith((".dist-info", ".egg-info"))]
        if mods:
            m = "pip-Module in ~/local/lib/python3: %s" % ", ".join(mods)
            if major_jump:
                block.append(m + " -> vor Major-Update notieren und als Site-User "
                                 "'pip3 uninstall' ausfuehren, danach neu installieren")
            else:
                warn.append(m)

    for fn in ("replication_changes_%s.mk" % site, "pending_changes.mk"):
        p = os.path.join(home, "var/check_mk/wato", fn)
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            warn.append("Evtl. nicht aktivierte Aenderungen (%s) - vorher aktivieren" % fn)

    sm = os.path.join(home, "etc/check_mk/multisite.d/sites.mk")
    if os.path.isfile(sm) and not os.path.islink(sm) and os.path.getsize(sm) < 8 << 20:
        with open(sm, errors="replace") as f:
            n = len(re.findall(r"['\"]socket['\"]\s*:", f.read(8 << 20)))
        if n > 1:
            m = ("Verteiltes Monitoring (%d Sites): erst ALLE Remote-Sites, zuletzt die "
                 "Zentrale aktualisieren! Bestaetigen mit --distributed-ok" % n)
            (warn if args.distributed_ok else block).append(m)

    rc, out = run(["du", "-sbx", home], check=False)
    site_bytes = int(out.split()[0]) if rc == 0 and out.split() else 0
    nb = 1 if args.backup_once else len(steps)
    need = int(site_bytes * 1.1 * nb)
    bdir = os.path.join(args.backup_dir, site)
    if free_bytes(bdir) < need:
        block.append("Zu wenig Platz fuer %d Backup(s) in %s: frei %s, benoetigt ~%s"
                     % (nb, bdir, gib(free_bytes(bdir)), gib(need)))
    needv = int(1.5 * 1024 ** 3 * len(steps))
    if free_bytes("/opt/omd") < needv:
        block.append("Zu wenig Platz in /opt/omd: frei %s, benoetigt ~%s"
                     % (gib(free_bytes("/opt/omd")), gib(needv)))
    if free_bytes(args.pkg_dir) < len(steps) * 400 * 1024 ** 2:
        block.append("Zu wenig Platz fuer Pakete in %s" % args.pkg_dir)
    log.info("Site-Groesse ~%s, %d Backup(s) geplant", gib(site_bytes), nb)
    return warn, block


# ---------------------------------------------------------------- Update-Kern
def update_cmd(site, step, non_interactive):
    v = str(step)
    if not non_interactive:
        return ["omd", "-V", v, "update", site]
    if step.major >= (2, 5, 0):
        # Ab omd 2.5: --skeleton/--pre-flight ersetzen --conflict. Es sind Optionen des
        # Kommandos 'update' und muessen NACH 'update' stehen; vor dem Kommando kennt omd nur
        # -V/-f/-v (omdlib/global_options.py, sonst "Invalid global option").
        return ["omd", "-V", v, "update", "--skeleton=abort", "--pre-flight=abort",
                "--confirm-version", site]
    return ["omd", "-f", "-V", v, "update", "--conflict=abort", site]  # omd <= 2.4


def stop_site(site, dry):
    run(["omd", "stop", site], check=False, dry=dry)
    if dry:
        return
    rc, out = site_state(site)
    if rc != 1:
        raise UpdateError("Site %s laesst sich nicht vollstaendig stoppen" % site,
                          phase=Ctx.phase, cmd="omd status " + site, rc=rc, output=out,
                          hint="Haengende Prozesse? 'ps -u %s' pruefen." % site)


def start_and_check(site, dry):
    with Critical("omd start"):
        run(["omd", "update-apache-config", site], check=False, dry=dry)
        _, out = run(["omd", "start", site], check=False, dry=dry)
    if dry:
        return
    time.sleep(3)
    st, sout = site_state(site)
    if st != 0:
        raise UpdateError("Site %s laeuft nach dem Start nicht vollstaendig" % site,
                          phase=Ctx.phase, cmd="omd start/status " + site, rc=st,
                          output=out + "\n" + sout,
                          hint="Dienste mit Status 'stopped' pruefen; Logs unter "
                               "/omd/sites/%s/var/log/" % site)
    url = gui_check(site)
    if url:
        log.info("GUI erreichbar     : %s", url)
    else:
        log.warning("GUI-Login lokal nicht erreichbar - bitte manuell pruefen.")


def gui_check(site):
    ctx = ssl._create_unverified_context()  # nur lokaler Erreichbarkeitstest auf 127.0.0.1
    for scheme in ("http", "https"):
        url = "%s://127.0.0.1/%s/check_mk/login.py" % (scheme, site)
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                 urllib.request.HTTPSHandler(context=ctx))
            with opener.open(url, timeout=20) as r:
                if r.status == 200:
                    return url
        except Exception as e:  # noqa
            log.debug("GUI-Check %s: %s", url, e)
    return None


def make_backup(site, version, args, state, label):
    bdir = os.path.join(args.backup_dir, site)
    created = not os.path.isdir(args.backup_dir)
    os.makedirs(bdir, mode=0o700, exist_ok=True)
    if created or args.backup_dir == "/var/backups/checkmk":
        os.chmod(args.backup_dir, 0o700)  # nie ein fremdes, geteiltes Verzeichnis umstellen
    os.chmod(bdir, 0o700)  # Backups enthalten Secrets (htpasswd, Automation-Keys)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    f = os.path.join(bdir, "%s_%s_%s_%s.tar.gz" % (site, version, label, ts))
    log.info("Backup -> %s", f)
    try:
        with Critical("omd backup"):
            run(["omd", "backup", site, f], dry=args.dry_run,
                hint="Speicherplatz / Schreibrechte in %s pruefen" % bdir)
    except BaseException:
        if os.path.exists(f):
            os.unlink(f)  # unvollstaendiges Archiv nie als Backup liegen lassen
        raise
    if args.dry_run:
        return f
    os.chmod(f, 0o600)
    rc, out = tar_check(f, site)
    if rc != 0:
        os.rename(f, f + ".defekt")  # zaehlt nicht als Backup, bleibt zur Analyse
        raise UpdateError("Backup-Archiv ist unvollstaendig/defekt", phase=Ctx.phase,
                          cmd="tar -tzf " + f, rc=rc, output=out[-2000:],
                          hint="Update wurde NICHT gestartet.")
    log.info("Backup OK (%s, Version %s)", gib(os.path.getsize(f)), version)
    state.event("backup", backup=f, version=str(version))
    return f


def rotate_backups(site, keep, dry):
    """Behaelt je Site die 'keep' neuesten Backups (0 = alle behalten)."""
    if keep <= 0:
        return
    bdir = os.path.join(BACKUP_DIR_GLOBAL[0], site)
    if not os.path.isdir(bdir):
        return
    files = sorted((os.path.join(bdir, f) for f in os.listdir(bdir)
                    if re.match(r"^%s_\d+\.\d+\.\d+" % re.escape(site), f)
                    and f.endswith(".tar.gz")),
                   key=os.path.getmtime, reverse=True)
    for f in files[keep:]:
        if os.path.getmtime(f) >= RUN_START - 60:
            continue  # Backups dieses Laufs nie loeschen (Rueckweg zur Ausgangsversion)
        log.info("Backup-Rotation: entferne %s", f)
        if not dry:
            os.unlink(f)


def tar_check(f, site):
    """Archiv komplett lesen (gzip-CRC) und pruefen, ob es die Site enthaelt - streamend."""
    p = subprocess.Popen(["tar", "-tzf", f], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env=CHILD_ENV)
    found, n = False, 0
    for line in p.stdout:
        n += 1
        if line.rstrip(b"\n") in (("%s/version" % site).encode(), ("./%s/version" % site).encode()):
            found = True
    err = p.stderr.read().decode("utf-8", "replace")
    rc = p.wait()
    log.debug("tar-Pruefung: %d Eintraege, version-Link gefunden: %s", n, found)
    if rc == 0 and not found:
        return 1, "Eintrag %s/version fehlt im Archiv (%d Eintraege)" % (site, n)
    return rc, err


def site_from_backup(name, sites):
    """Site zu einem Backup-Dateinamen '<site>_<version>_...' - nur wenn eindeutig.
    Verglichen wird mit den vorhandenen Sites, damit 'prod_2_2.4.0...' nicht als
    Site 'prod' gelesen wird."""
    hits = [s for s in sites
            if re.match(r"^%s_\d+\.\d+\.\d+(?:p\d+)?\.[a-z]+_" % re.escape(s), name)]
    return hits[0] if len(hits) == 1 else None


def restore(site, backup, dry):
    """Rollback: komplette Site aus Backup (Ursprungsversion muss installiert sein)."""
    if not os.path.isfile(backup):
        raise UpdateError("Backup-Datei nicht gefunden: %s" % backup, phase="Rollback")
    # Vor dem Ueberschreiben der Site: Archiv komplett lesbar UND gehoert zu genau dieser Site?
    rc, out = tar_check(backup, site)
    if rc != 0:
        raise UpdateError("Backup ist defekt oder gehoert nicht zur Site '%s'" % site,
                          phase="Rollback", cmd="tar -tzf " + backup, rc=rc, output=out[-2000:],
                          hint="Es wurde NICHTS veraendert. Richtiges Backup bzw. --site waehlen.")
    m = re.match(r"^%s_(\d+\.\d+\.\d+(?:p\d+)?\.[a-z]+)_" % re.escape(site),
                 os.path.basename(backup))
    if m and m.group(1) not in installed_versions():
        raise UpdateError("Fuer den Rollback fehlt die Version %s" % m.group(1),
                          phase="Rollback", hint="Paket dieser Version erneut installieren.")
    with Critical("omd restore"):
        run(["omd", "stop", site], check=False, dry=dry)
        run(["omd", "restore", "--reuse", "--kill", backup], dry=dry,
            hint="Site ist jetzt GESTOPPT. Manuell: omd restore --reuse --kill %s "
                 "&& omd start %s" % (backup, site))
    start_and_check(site, dry)


def process_site(site, catalog, platform, verifier, args):
    state = State(site, dry=args.dry_run)
    Ctx.set("Analyse Site '%s'" % site)
    current = site_version(site)
    if current.suffix not in ("cre", "community"):
        raise UpdateError("Site %s nutzt Edition '%s'" % (site, current.suffix), phase=Ctx.phase,
                          hint="Script ist nur fuer Raw/Community.")
    steps, stop_reason = catalog.plan(current)  # Ziel = automatisch die aktuellste Version
    log.info("Aktuelle Version   : %s", current)
    log.info("Neueste fuer '%s' : %s", platform.dist, catalog.newest_for_os())
    if not steps:
        log.info("Kein Update noetig - Site ist auf dem neuesten verfuegbaren Stand.")
        if stop_reason:
            log.warning(stop_reason)
        return {"site": site, "from": str(current), "to": str(current)}
    log.info("Ziel (automatisch) : %s", steps[-1])
    log.info("Update-Pfad        : %s -> %s", current, " -> ".join(str(s) for s in steps))
    if len(steps) > 1:
        log.info("Sprung zu gross fuer einen Schritt -> %d Updates nacheinander.", len(steps))
    allowed = None  # Anzahl Schritte, die --min-age-days erfuellen (Prefix des Pfads)
    for i, s in enumerate(steps, 1):
        rel = datetime.datetime.fromtimestamp(s.release_date) if s.release_date else None
        age = (datetime.date.today() - rel.date()).days if rel else None
        too_young = age is not None and age < args.min_age_days
        if age is None and args.min_age_days > 0:
            log.warning("Kein Veroeffentlichungsdatum fuer %s im Katalog - --min-age-days "
                        "kann fuer diesen Schritt nicht geprueft werden.", s)
        log.info("  Schritt %d/%d: %-22s veroeffentlicht %s%s", i, len(steps), s,
                 rel.strftime("%d.%m.%Y") if rel else "?",
                 ("  (erst %d Tag(e) alt%s)" % (age, ", zu neu" if too_young else ""))
                 if age is not None and age < max(3, args.min_age_days) else "")
        if too_young and allowed is None:
            allowed = i - 1
            earliest = (rel + datetime.timedelta(days=args.min_age_days)).strftime("%d.%m.%Y")
    if allowed is not None:
        if allowed == 0:
            log.warning("Verschoben: %s ist juenger als --min-age-days=%d. Fruehestens am %s "
                        "erneut ausfuehren. An der Site wurde nichts veraendert.",
                        steps[0], args.min_age_days, earliest)
            DEFERRED.append(site)
            return {"site": site, "from": str(current), "to": str(current), "deferred": True}
        log.warning("--min-age-days=%d: nur %d von %d Schritt(en) jetzt, Rest fruehestens am %s.",
                    args.min_age_days, allowed, len(steps), earliest)
        steps = steps[:allowed]
        DEFERRED.append(site)
    if stop_reason:
        log.warning(stop_reason)
    if any(s.major != current.major for s in steps):
        log.warning("Major-Update enthalten: Doku 'Update to version X' lesen, inkompatible "
                    "Werks in der GUI quittieren, Erweiterungen pruefen.")

    Ctx.set("Vorpruefungen '%s'" % site)
    warn, block = prechecks(site, current, steps, args)
    for w in warn:
        log.warning("HINWEIS : %s", w)
    for b in block:
        log.error("BLOCKER : %s", b)
    if block and not args.ignore_blockers:
        raise UpdateError("Vorpruefung nicht bestanden (%d Blocker)" % len(block),
                          phase=Ctx.phase, output="\n".join(block),
                          hint="Blocker beheben. Es wurde NICHTS veraendert.")

    Ctx.set("Pakete laden & pruefen")
    pkgs = []
    for s in steps:
        if str(s) in installed_versions():
            log.info("%s bereits installiert", s)
            pkgs.append(None)
            continue
        local = os.path.join(args.pkg_dir, s.filename)
        if os.path.isfile(local) and Verifier.sha256_of(local) != s.sha256:
            log.warning("Vorhandene Datei %s passt nicht zum Hash - lade neu", local)
            os.unlink(local)
        if not os.path.isfile(local):
            log.info("Download %s", s.filename)
            http_get("%s/%s/%s" % (DOWNLOAD_BASE, s.base, s.filename), local, timeout=120)
        verifier.verify(local, platform.kind, s.sha256)
        pkgs.append(local)

    if args.dry_run:
        Ctx.set("Dry-Run: geplante Aktionen")
    elif not confirm("Site '%s' von %s auf %s aktualisieren? (Downtime je Schritt)"
                     % (site, current, steps[-1]), args.yes):
        log.info("Abgebrochen durch Benutzer - nichts veraendert.")
        return {"site": site, "from": str(current), "to": str(current)}

    Ctx.set("Pakete installieren (ohne Downtime)")
    for s, p in zip(steps, pkgs):
        if p:
            with Critical("Paketinstallation"):  # dpkg/rpm nie mittendrin abbrechen
                run(platform.install_cmd(p), dry=args.dry_run,
                    hint="Paketabhaengigkeiten / Paketquellen des OS pruefen.")
            check_interrupt()  # Site ist noch unveraendert
            if not args.dry_run and str(s) not in installed_versions():
                raise UpdateError("Version %s nach Installation nicht in %s" % (s, OMD_VERSIONS),
                                  phase=Ctx.phase)
    state.event("start", version=str(current), status="running", plan=[str(s) for s in steps])

    first_backup = last_backup = backup_version = None
    for i, s in enumerate(steps, 1):
        before = current if args.dry_run else site_version(site)
        try:
            Ctx.set("Schritt %d/%d: %s -> %s" % (i, len(steps), before, s))
            stop_site(site, args.dry_run)
            if i == 1 or not args.backup_once:
                last_backup = make_backup(site, before, args, state, "vor-%s" % s.base)
                backup_version = before
                first_backup = first_backup or last_backup
            check_interrupt()  # vor dem Update: Site wird unten wieder gestartet
            cmd = update_cmd(site, s, args.non_interactive)
            if args.non_interactive:
                with Critical("omd update"):
                    rc, uout = run(cmd, check=False, dry=args.dry_run)
            else:  # interaktiv: omd selbst bekommt Strg+C (eigener Abbruch inkl. Restore)
                rc, uout = run(cmd, check=False, dry=args.dry_run, interactive=True)
            if not args.dry_run:
                now = site_version(site)
                if rc != 0 or now.key() != s.key():
                    raise UpdateError("omd update auf %s fehlgeschlagen" % s, phase=Ctx.phase,
                                      cmd=qjoin(cmd), rc=rc,
                                      output="%s\nSite-Version jetzt: %s" % (uout, now),
                                      hint="Konflikt oder Pre-Flight-Fehler; omd hat die "
                                           "Konfiguration zurueckgesetzt. Details im Log; "
                                           "ggf. interaktiv (ohne --non-interactive) wiederholen.")
            Ctx.set("Gesundheitscheck nach %s" % s)
            start_and_check(site, args.dry_run)
            state.event("step_ok", version=str(s))
            log.info("Fortschritt        : %d/%d erledigt, Site jetzt auf %s", i, len(steps), s)
        except BaseException as e:  # auch unerwartete Fehler: Site nie gestoppt zuruecklassen
            if isinstance(e, SystemExit):
                raise
            log.debug(traceback.format_exc())
            try:  # ein Schreibfehler der Statusdatei darf die Fehlerbehandlung nicht verhindern
                state.event("failed", version=str(before), status="failed",
                            error=getattr(e, "msg", "%s: %s" % (type(e).__name__, e)),
                            phase=Ctx.phase)
            except Exception as se:  # noqa
                log.error("Statusdatei nicht schreibbar: %s", se)
            handle_failure(site, before, last_backup, first_backup, args, state,
                           backup_version or before)
            raise
        check_interrupt()  # Schritt ist komplett und geprueft: jetzt darf abgebrochen werden
    state.event("done", version=str(steps[-1]), status="ok")
    rotate_backups(site, args.keep_backups, args.dry_run)
    return {"site": site, "from": str(current), "to": str(steps[-1])}


def handle_failure(site, before, last_backup, first_backup, args, state, backup_version=None):
    backup_version = backup_version or before  # mit --backup-once ist das die Ausgangsversion
    failed_phase = Ctx.phase
    log.error("")
    log.error("!!!! Update von '%s' fehlgeschlagen in Phase: %s", site, failed_phase)
    if args.dry_run:
        return
    now = site_version(site)
    if now.key() == before.key():
        log.error("Site ist noch auf %s (Versionswechsel hat nicht stattgefunden).", now)
        if site_state(site)[0] != 0:
            log.info("Starte Site in bisheriger Version ...")
            try:
                start_and_check(site, False)
                log.info("Site laeuft wieder auf %s - kein Rollback noetig.", now)
                return
            except Exception as e:  # noqa
                log.error(e.report() if isinstance(e, UpdateError) else str(e))
        else:
            return
    if not last_backup:
        log.error("Kein Backup vorhanden - manuelle Pruefung noetig.")
        return
    log.error("Rollback-Moeglichkeiten:\n  Stand vor Schritt : omd restore --reuse --kill %s"
              "\n  Ausgangsstand     : omd restore --reuse --kill %s", last_backup, first_backup)
    if args.rollback_mode == "none":
        return
    if args.rollback_mode == "ask":
        try:
            yes = confirm("Jetzt aus dem letzten Backup (Stand %s) zurueckrollen?"
                          % backup_version, False)
        except UpdateError:
            yes = False
        if not yes:
            log.error("Kein Rollback ausgefuehrt. Site-Zustand pruefen: omd status %s", site)
            return
    Ctx.set("Rollback '%s' auf %s" % (site, backup_version))
    try:
        restore(site, last_backup, False)
        log.info("Rollback erfolgreich - Site laeuft auf %s.", site_version(site))
        state.event("rollback", version=str(site_version(site)), backup=last_backup,
                    status="rolled_back")
    except Exception as e:  # noqa
        log.error("ROLLBACK FEHLGESCHLAGEN:\n%s", e.report() if isinstance(e, UpdateError)
                  else "%s: %s" % (type(e).__name__, e))
        log.error("Manuell: omd restore --reuse --kill %s && omd start %s", last_backup, site)
    Ctx.phase = failed_phase


# ---------------------------------------------------------------- Ausgabe
def table(title, headers, rows, styles=None):
    """Tabelle: mit rich farbig auf der Konsole, immer zusaetzlich als Text ins Log."""
    for r in rows:
        log.debug("%s | %s", title, " | ".join(str(c) for c in r))
    if CONSOLE is not None:
        t = Table(title=title, title_justify="left", header_style="bold")
        for h in headers:
            t.add_column(h)
        for i, r in enumerate(rows):
            t.add_row(*[str(c) for c in r], style=(styles or {}).get(i))
        CONSOLE.print(t)
    else:
        w = [max(len(str(x)) for x in col) for col in zip(headers, *rows)]
        log.info("%s", title)
        log.info("  " + "  ".join(str(h).ljust(n) for h, n in zip(headers, w)))
        for r in rows:
            log.info("  " + "  ".join(str(c).ljust(n) for c, n in zip(r, w)))


# ---------------------------------------------------------------- Status / Cleanup
def show_status(catalog, platform, sites):
    log.info("System: %s (Katalog-Kennung '%s')", platform.pretty, platform.dist)
    rows, styles = [], {}
    for m in catalog.sorted_majors():
        v = catalog.majors[m]
        if m < (2, 2, 0):
            continue
        rel = datetime.datetime.fromtimestamp(v.release_date).strftime("%d.%m.%Y") \
            if v.release_date else "?"
        if not v.filename:
            styles[len(rows)] = "red"
        rows.append((v.major_str, v.base, v.cls or "", rel,
                     "ja" if v.filename else "NEIN (OS-Upgrade noetig)"))
    table("Verfuegbare Versionen (Raw/Community)",
          ("Major", "Neuester Patch", "Klasse", "Veroeffentlicht", "fuer dieses OS"), rows, styles)
    rows, styles = [], {}
    for s in sites:
        cur = site_version(s)
        steps, reason = catalog.plan(cur)
        rc, _ = site_state(s)
        st = {0: "laeuft", 1: "gestoppt", 2: "teilweise"}.get(rc, "?")
        last = "-"
        stf = os.path.join(STATEDIR, "state_%s.json" % s)
        if os.path.isfile(stf):
            try:
                with open(stf) as f:
                    last = json.load(f).get("status") or "-"
            except (ValueError, OSError, AttributeError):
                last = "? (Statusdatei defekt)"
        styles[len(rows)] = "green" if not steps else "yellow"
        rows.append((s, str(cur), st, "AKTUELL" if not steps else
                     " -> ".join(str(x) for x in steps), last))
        if reason:
            log.warning("%s: %s", s, reason)
    table("Sites", ("Site", "Version", "Zustand", "Update-Pfad", "letzter Lauf"), rows, styles)
    log.info("Installierte Versionen: %s", ", ".join(sorted(installed_versions())))


def cleanup_versions(platform, args):
    """Entfernt nur Versionen, die weder benutzt, default noch Basis eines Backups sind."""
    Ctx.set("Aufraeumen alter Versionen")
    used = {str(site_version(s)) for s in list_sites()}
    needed = set()
    for _, _, files in os.walk(args.backup_dir):
        for f in files:
            m = re.match(r"^.+?_(\d+\.\d+\.\d+(?:p\d+)?\.[a-z]+)_vor-", f)
            if m:
                needed.add(m.group(1))
    default = os.path.basename(os.path.realpath(os.path.join(OMD_VERSIONS, "default")))
    for v in sorted(installed_versions()):
        if v in used or v in needed or v == default:
            log.info("behalte %-22s (%s)", v, "in Benutzung" if v in used else
                     "fuer Rollback-Backup" if v in needed else "default")
            continue
        pkg = platform.owner_pkg(os.path.join(OMD_VERSIONS, v))
        if pkg:
            log.info("entferne %s (%s)", v, pkg)
            run(platform.remove_cmd(pkg), check=False, dry=args.dry_run)


def final_summary(catalog, results, dry=False):
    Ctx.set("Zusammenfassung")
    if results:
        table("Geplant (Dry-Run, nichts veraendert)" if dry else "Durchgefuehrt",
              ("Site", "von", "nach"),
              [(r["site"], r["from"], r["to"]) for r in results])
    if not catalog:
        return
    newest = catalog.newest_for_os()
    rows, styles = [], {}
    for s in list_sites():
        v = site_version(s)
        if newest and v.key() >= newest.key():
            styles[len(rows)] = "green"
            rows.append((s, str(v), "JA", ""))
        else:
            mj = catalog.majors.get(v.major)
            note = ("neuester Patch von %s" % v.major_str) if mj and v.key() >= mj.key() else ""
            styles[len(rows)] = "yellow" if note else "red"
            rows.append((s, str(v), "NEIN (neueste: %s)" % newest, note))
            log.warning("Site %s ist NICHT auf der aktuellsten Version (%s)", s, newest)
    table("Ist das die aktuellste Version?", ("Site", "Version", "aktuellste?", "Hinweis"),
          rows, styles)
    if dry or not any(r["from"] != r["to"] for r in results):
        return
    log.info("Nacharbeiten: inkompatible Werks in der GUI quittieren, Service-Discovery, "
             "Agenten auf den Hosts aktualisieren, Backups nach Pruefung archivieren.")


# ---------------------------------------------------------------- main
def setup_logging(verbose, plain=False):
    global CONSOLE
    os.makedirs(LOGDIR, mode=0o750, exist_ok=True)
    lf = os.path.join(LOGDIR, datetime.datetime.now().strftime("update_%Y%m%d-%H%M%S.log"))
    log.setLevel(logging.DEBUG)
    fh = logging.FileHandler(lf)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
    if HAVE_RICH and not plain:
        CONSOLE = Console()
        ch = RichHandler(console=CONSOLE, show_path=False, markup=False,
                         rich_tracebacks=False, log_time_format="%H:%M:%S")
        ch.setFormatter(logging.Formatter("%(message)s"))
    else:
        ch = logging.StreamHandler(sys.stdout)
        ch.setFormatter(logging.Formatter("%(levelname)-7s %(message)s"))
    ch.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.addHandler(fh)
    log.addHandler(ch)
    os.chmod(lf, 0o640)
    return lf


def _sigterm(*_):
    raise KeyboardInterrupt()


def main():
    ap = argparse.ArgumentParser(
        description="Mehrstufiges Checkmk-Update (Raw/Community) mit Backup und Rollback. "
                    "ALPHA-Version %s: ohne Gewaehr, zuerst auf einer Test-VM pruefen."
                    % __version__)
    ap.add_argument("--version", action="version", version="cmk_safe_update " + __version__)
    ap.add_argument("--site", action="append", help="Site (mehrfach moeglich)")
    ap.add_argument("--all-sites", action="store_true")
    ap.add_argument("--status", action="store_true", help="nur Stand anzeigen")
    ap.add_argument("--rollback", metavar="BACKUP", help="Site aus Backup wiederherstellen")
    ap.add_argument("--min-age-days", type=int, default=0,
                    help="nur Versionen, die mind. N Tage alt sind (Standard 0)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--non-interactive", action="store_true",
                    help="Konflikte -> Abbruch statt Rueckfrage")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--rollback-mode", choices=("ask", "auto", "none"), default=None,
                    help="bei Fehler (Standard: ask; mit --non-interactive: auto)")
    ap.add_argument("--backup-once", action="store_true",
                    help="nur ein Backup vor dem ersten Schritt (spart Platz)")
    ap.add_argument("--backup-dir", default="/var/backups/checkmk")
    ap.add_argument("--keep-backups", type=int, default=5,
                    help="je Site nur die N neuesten Backups behalten (0 = alle)")
    ap.add_argument("--allow-unsigned-deb", action="store_true",
                    help=".deb ohne GPG-Signaturblock zulassen (nur SHA256; unsicherer)")
    ap.add_argument("--require-gpg", action="store_true",
                    help="ohne Wirkung: seit v2.4 ist die Signatur immer Pflicht")
    ap.add_argument("--pkg-dir", default="/var/tmp/cmk_update_pkgs")
    ap.add_argument("--versions-file", help="lokale stable_downloads.json (offline)")
    ap.add_argument("--pubkey-file", help="lokale Check_MK-pubkey.gpg (offline)")
    ap.add_argument("--gpg-fingerprint", default=CHECKMK_GPG_FPR)
    ap.add_argument("--distributed-ok", action="store_true")
    ap.add_argument("--ignore-blockers", action="store_true")
    ap.add_argument("--cleanup", action="store_true",
                    help="danach unbenutzte Versionen entfernen (Rollback-Versionen bleiben)")
    ap.add_argument("--plain", action="store_true", help="einfache Textausgabe ohne rich")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    tty = sys.stdin.isatty()
    if not tty and not (args.non_interactive or args.status or (args.rollback and args.yes)):
        print("Keine TTY: fuer Cron/Automatisierung --non-interactive --yes verwenden "
              "(Rollback: --rollback DATEI --yes).", file=sys.stderr)
        return 2
    if args.rollback_mode is None:
        args.rollback_mode = "auto" if args.non_interactive else "ask"
    if args.rollback_mode == "ask" and not tty and not (args.status or args.rollback):
        print("--rollback-mode ask braucht eine TTY: ohne Terminal kann niemand die Rueckfrage "
              "beantworten und es gaebe keinen Rollback. auto oder none waehlen.",
              file=sys.stderr)
        return 2
    if args.keep_backups < 0 or args.min_age_days < 0:
        print("--keep-backups und --min-age-days duerfen nicht negativ sein.", file=sys.stderr)
        return 2

    if os.geteuid() != 0:
        print("Bitte als root ausfuehren.", file=sys.stderr)
        return 2
    os.umask(0o077)  # alle erzeugten Dateien (Logs, Backups, Pakete) nur fuer root
    BACKUP_DIR_GLOBAL[0] = args.backup_dir
    logfile = setup_logging(args.verbose, args.plain)
    signal.signal(signal.SIGTERM, _sigterm)
    if signal.getsignal(signal.SIGHUP) is not signal.SIG_IGN:  # nohup respektieren
        signal.signal(signal.SIGHUP, _sigterm)  # abgerissene SSH-Sitzung: geordnet abbrechen
    log.info("cmk_safe_update %s - Log: %s", __version__, logfile)
    if not args.status:
        log.warning("ALPHA-Version: ohne Gewaehr. Zuerst auf einer Test-VM pruefen, "
                    "vor jedem echten Lauf VM-Snapshot anlegen.")
    log.info("Python %s (%s), uv-Umgebung: %s, rich: %s", sys.version.split()[0],
             sys.executable, "ja" if sys.prefix != sys.base_prefix else "nein",
             "ja" if CONSOLE is not None else "nein")

    lock = open(LOCKFILE, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.error("Es laeuft bereits ein Update (%s).", LOCKFILE)
        return 3

    results, catalog, rc = [], None, 0
    workdir = tempfile.mkdtemp(prefix="cmkupd_")
    try:
        Ctx.set("Systempruefung")
        for t in ("omd", "gpg", "tar", "su", "du"):
            if not shutil.which(t, path=CHILD_ENV["PATH"]):
                raise UpdateError("Benoetigtes Programm fehlt: %s" % t, phase=Ctx.phase)
        platform = Platform()
        log.info("System: %s -> Katalog-Kennung '%s'", platform.pretty, platform.dist)
        sites = list_sites()
        if not sites:
            raise UpdateError("Keine OMD-Sites gefunden", phase=Ctx.phase)

        if args.rollback:
            if args.site and len(args.site) > 1:
                raise UpdateError("--rollback braucht genau eine Site", phase="Rollback")
            site = args.site[0] if args.site else \
                site_from_backup(os.path.basename(args.rollback), sites)
            if site not in sites:
                raise UpdateError("Site zum Backup nicht eindeutig ermittelbar", phase="Rollback",
                                  hint="--site NAME angeben (vorhanden: %s)" % ", ".join(sites))
            if confirm("Site '%s' aus %s wiederherstellen? (aktueller Stand geht verloren)"
                       % (site, args.rollback), args.yes):
                Ctx.set("Manueller Rollback '%s'" % site)
                restore(site, args.rollback, args.dry_run)
                log.info("Rollback fertig: %s", site_version(site))
                State(site, dry=args.dry_run).event("rollback", backup=args.rollback,
                                                    version=str(site_version(site)),
                                                    status="rolled_back")
                check_interrupt()
            return 0

        Ctx.set("Versionskatalog laden")
        if args.versions_file:
            with open(args.versions_file) as f:
                data = json.load(f)
            log.info("Katalog aus Datei %s", args.versions_file)
        else:
            data = json.loads(http_get(VERSIONS_URL).decode("utf-8"))
            log.info("Katalog von %s geladen", VERSIONS_URL)
        catalog = Catalog(data, platform)

        if args.site:
            bad = [s for s in args.site if s not in sites]
            if bad:
                raise UpdateError("Unbekannte Site(s): %s" % bad, phase=Ctx.phase,
                                  hint="vorhanden: %s" % ", ".join(sites))
            sel = args.site
        elif args.all_sites or len(sites) == 1 or args.status:
            sel = sites
            if len(sel) > 1 and not args.status:
                log.warning("Mehrere Sites, Reihenfolge alphabetisch: %s. Bei verteiltem "
                            "Monitoring Remote-Sites zuerst einzeln per --site!", ", ".join(sel))
        else:
            raise UpdateError("Mehrere Sites: %s" % ", ".join(sites), phase=Ctx.phase,
                              hint="--site NAME oder --all-sites angeben")

        if args.status:
            Ctx.set("Status")
            show_status(catalog, platform, sel)
            catalog = catalog  # Zusammenfassung zeigt "aktuellste Version"
        else:
            os.makedirs(args.pkg_dir, mode=0o700, exist_ok=True)
            st = os.lstat(args.pkg_dir)  # lstat: ein untergeschobener Symlink faellt auf
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
                raise UpdateError("Paketverzeichnis %s ist kein root-exklusives Verzeichnis "
                                  "(oder ein Symlink)" % args.pkg_dir,
                                  phase=Ctx.phase,
                                  hint="Echtes Verzeichnis angeben (kein Symlink); "
                                       "chown root:root; chmod 700")
            Ctx.set("Signaturschluessel")
            verifier = Verifier(workdir, args.gpg_fingerprint, args.pubkey_file,
                                args.allow_unsigned_deb)
            for site in sel:
                for runde in range(1, 4):  # max. 3 Runden, falls waehrenddessen Neues erscheint
                    res = process_site(site, catalog, platform, verifier, args)
                    results.append(res)
                    check_interrupt()
                    if args.dry_run or res["from"] == res["to"]:
                        break
                    if args.versions_file:
                        break
                    Ctx.set("Nachkontrolle '%s': gibt es inzwischen eine neuere Version?" % site)
                    try:
                        catalog = Catalog(json.loads(http_get(VERSIONS_URL).decode("utf-8")),
                                          platform)
                    except UpdateError as e:
                        log.warning("Nachkontrolle nicht moeglich (%s) - Update selbst war "
                                    "erfolgreich.", e.msg)
                        break
                    if not catalog.plan(site_version(site))[0]:
                        log.info("Site %s ist auf der aktuellsten Version.", site)
                        break
                    log.warning("Neuere Version erschienen - starte Runde %d.", runde + 1)
            if args.cleanup:
                cleanup_versions(platform, args)
    except UpdateError as e:
        log.error("\n" + e.report())
        rc = 1
    except KeyboardInterrupt:
        log.error("Abbruch (Strg+C/SIGTERM) in Phase: %s", Ctx.phase)
        rc = 130
    except Exception as e:  # unerwartet: volle Ursache ins Log
        log.error("Unerwarteter Fehler in Phase '%s': %s: %s", Ctx.phase, type(e).__name__, e)
        log.debug(traceback.format_exc())
        log.error("Vollstaendiger Traceback im Log: %s", logfile)
        rc = 4
    finally:
        for h in ("gnupg", "gnupg-import"):  # keine gpg-agent-Prozesse zuruecklassen
            if os.path.isdir(os.path.join(workdir, h)) and shutil.which("gpgconf",
                                                                        path=CHILD_ENV["PATH"]):
                subprocess.call(["gpgconf", "--homedir", os.path.join(workdir, h), "--kill",
                                 "all"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env=CHILD_ENV)
        shutil.rmtree(workdir, ignore_errors=True)
    try:
        final_summary(catalog, results, args.dry_run)
    except Exception as e:  # noqa
        log.debug("Zusammenfassung fehlgeschlagen: %s", e)
    if rc == 0 and DEFERRED:
        rc = RC_DEFERRED
        log.info("Ergebnis: VERSCHOBEN (rc=%d, --min-age-days) fuer %s | Log: %s",
                 rc, ", ".join(DEFERRED), logfile)
    else:
        log.info("Ergebnis: %s | Log: %s", "OK" if rc == 0 else "FEHLER (rc=%d)" % rc, logfile)
    return rc


if __name__ == "__main__":
    sys.exit(main())
