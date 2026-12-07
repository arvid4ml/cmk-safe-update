<p align="center">
  <img src="docs/ablauf.en.png" alt="Blueprint drawing: a staircase from Checkmk 2.4.0p15 via 2.4.0p43 to 2.5.0p23, a backup under every step, dashed rollback arrows leading back down, and the six phases of a run" width="100%">
</p>

<h1 align="center">cmk-safe-update</h1>

<p align="center">
  <b>Updates a Checkmk Raw/Community site step by step to the newest version,<br>with a backup before every step and a rollback if a step fails.</b>
</p>

<p align="center">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-C75B9B?style=flat-square">
  <img alt="Script version 2.4-alpha" src="https://img.shields.io/badge/script-v2.4--alpha-3E9BD6?style=flat-square">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-6F9436?style=flat-square">
  <img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-B8860B?style=flat-square&logo=python&logoColor=white">
</p>

<p align="center"><b>English</b> · <a href="README.de.md">Deutsch</a></p>

---

> [!WARNING]
> **Alpha, no warranty.** The script runs as root and changes a production monitoring system. Try it on a test VM first and take a VM snapshot before every real run. The code was reviewed several times and is covered by 52 tests with a simulated `omd`; it was **not** executed against a real Checkmk site.

## Abstract

`cmk_safe_update.py` is a single Python file. It reads Checkmk's official version catalog, works out the update path for your operating system by itself, and walks it one step at a time: newest patch of the current major version first, then each following major version, never skipping one (for example `2.4.0p15 → 2.4.0p43 → 2.5.0p23`). Packages are checked by SHA-256 and GPG signature before installation. Before every step the site is backed up with `omd backup`; after every step it is health-checked; on failure it is restored from the backup.

The script's own messages and `--help` texts are in German.

## Who it is for

| Good fit | Not a fit |
|---|---|
| Admins of a **single Checkmk Raw / Community server** on Debian, Ubuntu, RHEL-compatible systems or SLES | Checkmk Pro / Ultimate / Cloud / MSP editions (the script refuses them) |
| Sites that are several patch or major versions behind | Docker containers and the Checkmk appliance |
| Maintenance windows, also unattended (cron) | Daily builds and beta versions |
| Offline servers, with catalog, key and packages copied over | Distributed setups you want updated in one go (update remote sites first, one by one) |

Use it when you want the manual procedure from the Checkmk documentation (backup, install package, `omd update`, check) done the same way every time, with a log and a way back.

## Quick start

Always run as root. With [uv](https://docs.astral.sh/uv/getting-started/installation/) you get coloured output; without it the script runs on plain `python3` (standard library only).

```bash
# 1. Get the script and verify it (see "Checksums")
curl -LO https://raw.githubusercontent.com/arvid4ml/cmk-safe-update/main/cmk_safe_update.py
curl -LO https://raw.githubusercontent.com/arvid4ml/cmk-safe-update/main/SHA256SUMS
sha256sum -c SHA256SUMS
chmod 700 cmk_safe_update.py

# 2. Show the current state. Changes nothing.
sudo python3 cmk_safe_update.py --status

# 3. Rehearsal: plan, pre-checks, download and verification. The site stays untouched.
sudo python3 cmk_safe_update.py --site mysite --dry-run

# 4. Update, with questions and omd's own conflict dialogs
sudo python3 cmk_safe_update.py --site mysite

# 5. Unattended: a conflict aborts the step and triggers the automatic rollback
sudo python3 cmk_safe_update.py --site mysite --non-interactive --yes
```

With uv, make `uv` available to root (for example `/usr/local/bin/uv`), then call `./cmk_safe_update.py …` directly. Recommended once: `uv lock --script cmk_safe_update.py` and `export UV_PYTHON_PREFERENCE=only-system`.

Offline: `--versions-file stable_downloads.json --pubkey-file Check_MK-pubkey.gpg --pkg-dir DIR`.

## Parameters

| Parameter | Default | Effect |
|---|---|---|
| `--site NAME` | the only site | Site to update; can be given several times |
| `--all-sites` | off | All sites on this host, in alphabetical order |
| `--status` | off | Show versions, sites and update paths; changes nothing |
| `--dry-run` | off | Plan, pre-checks, download and verification only |
| `--non-interactive` | off | No dialogs; a conflict aborts the step |
| `--yes` | off | Answer the script's own confirmation with yes |
| `--rollback BACKUP` | – | Restore a site from a backup file |
| `--rollback-mode ask\|auto\|none` | `ask` (`auto` with `--non-interactive`) | What happens when a step fails |
| `--min-age-days N` | `0` | Only take versions at least N days old; younger steps are postponed (exit code 5) |
| `--backup-once` | off | One backup before the first step only |
| `--backup-dir DIR` | `/var/backups/checkmk` | Where backups go |
| `--keep-backups N` | `5` | Keep the N newest backups per site (`0` = all); backups of the current run are never deleted |
| `--allow-unsigned-deb` | off | Accept a `.deb` without an embedded GPG signature block (SHA-256 only). **Weakens safety.** |
| `--gpg-fingerprint FPR` | Checkmk release key | Expected fingerprint of the signing key |
| `--pkg-dir DIR` | `/var/tmp/cmk_update_pkgs` | Package download directory; must belong to root alone |
| `--versions-file FILE` | – | Local catalog (offline) |
| `--pubkey-file FILE` | – | Local signing key (offline) |
| `--distributed-ok` | off | Confirm that the order in a distributed setup is settled |
| `--ignore-blockers` | off | Continue although a pre-check blocks. **Weakens safety.** |
| `--cleanup` | off | Remove unused Checkmk versions afterwards; versions needed by a backup stay |
| `--plain` | off | Plain text output |
| `-v`, `--verbose` | off | Debug output on the console too |

Exit codes: `0` ok · `1` update or check failed · `2` not root / no terminal · `3` already running · `4` unexpected error · `5` postponed · `130` interrupted.

## How safe is it

What the script does to protect you:

| Safeguard | Detail |
|---|---|
| Verified packages | SHA-256 from the catalog (fetched over TLS with certificate check) **and** a mandatory GPG signature of the pinned Checkmk key. For `.deb` the signed content hashes are compared with the package, and packages with duplicate or extra parts are refused |
| Backup before every step | `omd backup`, then the whole archive is read back and checked before the update starts |
| Pre-checks | Disk space for backups, versions and packages; MKPs and local files; pip modules; unactivated changes; distributed monitoring |
| Health check after every step | `omd status` must report everything running; the login page must answer locally |
| Rollback | Automatic or on request from the backup of the failed step; the archive is read and matched to the site before anything is overwritten |
| Interrupts | Ctrl+C, SIGTERM and a dropped SSH session are held back during package install, backup, update, restore and start, and acted on at the next safe point |
| No major version skipped | The path is cut into single steps |
| One run at a time | Lock file; files are created for root only (umask 077) |
| Audit trail | Complete log and a state file per site |

Results of the code reviews (v2.3 and v2.4):

- No shell invocation: every command is an argument list; site names are quoted for `su`. Commands run as the site user get no access to root's terminal.
- No credentials, no telemetry. Network targets are `download.checkmk.com` (HTTPS only, redirects only within `*.checkmk.com`), `127.0.0.1` for the health check, and PyPI when uv installs `rich`.
- File names from the catalog are validated before they are used in paths or URLs.
- The pinned fingerprint `B1E7 1065 75B7 23F0 0611 C612 434D AC48 C450 3261` matched the key served by `download.checkmk.com` on 2026-12-07. Compare it yourself with the Checkmk documentation.
- Update paths were computed correctly from the live catalog for Ubuntu 22.04/24.04, Debian 12, EL 8/9 and SLES 15 SP6; on Ubuntu 20.04 the script correctly stops and asks for an OS upgrade.

What v2.4-alpha fixed after three review rounds (two critical reviewers, one final review):

- `.deb` signatures are mandatory; crafted packages (duplicate or extra parts, foreign key, signature block taken from another package) are refused.
- RPM packages must carry a valid signature of the pinned Checkmk key, not of just any key in the RPM keyring.
- A Ctrl+C or SIGTERM no longer kills `omd` in the middle of a backup, update or restore, and no longer rolls back an update that had succeeded.
- `--rollback` finds the right site for names such as `prod_2` and checks the archive first.
- The unattended `omd update` options for 2.5 moved behind the `update` command, as the omd source requires.
- A dry run no longer writes state; backup rotation no longer mixes up `prod` and `prod_2`; a failing state file no longer skips the failure handling.

Known limits:

1. **Never run on a real site in these reviews.** The flow is tested with a simulated `omd` only.
2. **RPM path untested on a real RPM system.** The check parses `rpm -Kv` output and refuses anything it does not recognise, so the worst case is a refused package. The Checkmk key is imported into the system RPM keyring permanently, also during `--dry-run`.
3. **`omd update` for 2.5:** the option order follows the omd 2.5.0 source; the Checkmk documentation shows a different order. Neither was executed here.
4. **Real `.deb` check:** the signature block of the real `check-mk-raw-2.4.0p43` package verified against the real Checkmk key. The content hashes were tested with generated packages, not with the 286 MB original.
5. **Health check is shallow:** it does not prove that checks, notifications or the agents work.
6. **Backups hold secrets** (password hashes, automation keys). They are root-only but not encrypted.
7. **Interactive mode:** Ctrl+C goes to `omd` itself, which then aborts the update on its own.

## Tests

```bash
python3 -m unittest discover -s tests
```

52 tests, no root, no network, no Checkmk needed (some need `gpg`). They cover version planning, catalog validation, the package signature check with a generated key, the RPM output parser, rollback site detection, interrupt handling, and the complete update flow against a simulated `omd`: success, conflict, failed health check with rollback, interrupt during an update, dry run.

## Rolling back

Every backup is a complete copy of the site: `/var/backups/checkmk/<site>/<site>_<version>_vor-<target>_<time>.tar.gz`.

```bash
# With the script (stops the site, restores it, starts it, health-checks it)
sudo python3 cmk_safe_update.py --site mysite --rollback /var/backups/checkmk/mysite/<backup>.tar.gz

# By hand, if the script itself is the problem
omd stop mysite
omd restore --reuse --kill /var/backups/checkmk/mysite/<backup>.tar.gz
omd start mysite
```

- The Checkmk version the backup was taken with must still be installed. The script checks this; `--cleanup` never removes such a version.
- A rollback puts the site back to the moment of the backup. Everything changed since then is lost.
- The packages of the newer versions stay installed and do no harm.
- A VM snapshot is the second way back and covers the operating system too.

After a successful update, do by hand: acknowledge incompatible Werks in the GUI, run service discovery, update the agents on the hosts.

## Files

| What | Where |
|---|---|
| Log | `/var/log/cmk_safe_update/update_<date>.log` |
| State | `/var/lib/cmk_safe_update/state_<site>.json` |
| Backups | `/var/backups/checkmk/<site>/` |
| Packages | `/var/tmp/cmk_update_pkgs/` |

## Checksums

`cmk_safe_update.py` v2.4-alpha, as committed in this repository:

```text
SHA-256  40bcbfafbebc913afe93b666c71b10c19d710da3090c1c9f66e0651a0100b32c
SHA-512  0726b4ca8ed9d3e4f3c3b95290c5c107a023f58e33d2206cf72b0007cb8f439bc2cc75ae8771b8e47727a1cafd126a29292224e87c36c017ba008d7aa5793616
```

```bash
sha256sum -c SHA256SUMS      # macOS: shasum -a 256 -c SHA256SUMS
```

A matching checksum shows that your copy is the file that was reviewed here. It does not prove that the code is free of errors; read it before you run it as root.

## License

[MIT](LICENSE). Checkmk is a trademark of Checkmk GmbH. This project is independent and not affiliated with or endorsed by Checkmk GmbH.
