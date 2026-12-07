"""Tests fuer die Teile, die sich ohne Checkmk-Server pruefen lassen.

    python3 -m unittest discover -s tests -v

Kein Test ruft omd, apt, dnf oder das Netz auf. Der eigentliche Update-Ablauf
laesst sich nur auf einem echten Checkmk-Server pruefen (siehe README).
"""
import hashlib
import argparse
import importlib.util
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "cmk", os.path.join(HERE, "..", "cmk_safe_update.py"))
cmk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cmk)

SHA = "a" * 64


class FakePlatform(object):
    kind, dist = "deb", "noble"


def catalog(dist_for_25=True):
    def ed(name, ver):
        return {"community": {"noble": ["check-mk-%s-%s_0.noble_amd64.deb" % (name, ver), SHA]}}
    return {"version": 1, "checkmk": {
        "2.3.0": {"version": "2.3.0p52", "class": "oldstable", "release_date": 1700000000,
                  "editions": ed("raw", "2.3.0p52")},
        "2.4.0": {"version": "2.4.0p43", "class": "stable", "release_date": 1700000000,
                  "editions": ed("raw", "2.4.0p43")},
        "2.5.0": {"version": "2.5.0p23", "class": "stable", "release_date": 1700000000,
                  "editions": ed("community", "2.5.0p23") if dist_for_25 else {}},
    }}


class VersionTest(unittest.TestCase):
    def test_parse_and_order(self):
        v = cmk.Version("2.4.0p15.cre")
        self.assertEqual((v.major, v.patch, v.suffix), ((2, 4, 0), 15, "cre"))
        self.assertEqual(str(v), "2.4.0p15.cre")
        self.assertLess(v.key(), cmk.Version("2.4.0p43").key())
        self.assertLess(cmk.Version("2.4.0").key(), cmk.Version("2.4.0p1").key())

    def test_rejects_unknown_formats(self):
        for bad in ("2.4.0b1", "2.4.0-2026.01.01.cre", "../etc", ""):
            with self.assertRaises(cmk.UpdateError):
                cmk.Version(bad)

    def test_suffix_changes_with_2_5(self):
        self.assertEqual(cmk.omd_suffix((2, 4, 0)), "cre")
        self.assertEqual(cmk.omd_suffix((2, 5, 0)), "community")


class CatalogTest(unittest.TestCase):
    def plan(self, current, **kw):
        steps, why = cmk.Catalog(catalog(**kw), FakePlatform()).plan(cmk.Version(current))
        return [str(s) for s in steps], why

    def test_patch_then_major(self):
        self.assertEqual(self.plan("2.4.0p15.cre"),
                         (["2.4.0p43.cre", "2.5.0p23.community"], None))

    def test_no_major_is_skipped(self):
        steps, _ = self.plan("2.3.0p10.cre")
        self.assertEqual(steps, ["2.3.0p52.cre", "2.4.0p43.cre", "2.5.0p23.community"])

    def test_up_to_date(self):
        self.assertEqual(self.plan("2.5.0p23.community"), ([], None))

    def test_stops_when_os_is_not_served(self):
        steps, why = self.plan("2.4.0p15.cre", dist_for_25=False)
        self.assertEqual(steps, ["2.4.0p43.cre"])
        self.assertIn("OS-Upgrade", why)

    def test_unknown_major_is_an_error(self):
        with self.assertRaises(cmk.UpdateError):
            self.plan("1.9.0p1.cre")

    def test_rejects_path_traversal_and_bad_hash(self):
        for fn, sha in (("../../etc/cron.d/x.deb", SHA),
                        ("check-mk-raw-2.4.0p43_0.noble_amd64.deb/../x.deb", SHA),
                        ("check-mk-raw-9.9.9_0.noble_amd64.deb", SHA),
                        ("check-mk-raw-2.4.0p43_0.noble_amd64.deb", "zz")):
            data = catalog()
            data["checkmk"]["2.4.0"]["editions"]["community"]["noble"] = [fn, sha]
            with self.assertRaises(cmk.UpdateError):
                cmk.Catalog(data, FakePlatform())

    def test_rejects_unexpected_format(self):
        with self.assertRaises(cmk.UpdateError):
            cmk.Catalog({"version": 2, "checkmk": {}}, FakePlatform())


class RollbackSiteTest(unittest.TestCase):
    def test_site_with_underscore_digit(self):
        sites = ["prod", "prod_2", "my_site"]
        f = cmk.site_from_backup
        self.assertEqual(f("prod_2.4.0p15.cre_vor-2.4.0p43_20261207-220000.tar.gz", sites), "prod")
        self.assertEqual(f("prod_2_2.4.0p15.cre_vor-2.4.0p43_20261207-220000.tar.gz", sites), "prod_2")
        self.assertEqual(f("my_site_2.5.0p1.community_vor-2.5.0p23_x.tar.gz", sites), "my_site")

    def test_unknown_or_foreign_name(self):
        self.assertIsNone(cmk.site_from_backup("other_2.4.0p15.cre_vor-x.tar.gz", ["prod"]))
        self.assertIsNone(cmk.site_from_backup("backup.tar.gz", ["prod"]))


class CommandTest(unittest.TestCase):
    def test_quoting_for_su(self):
        self.assertEqual(cmk.qjoin(["omd", "status", "a b;id"]), "omd status 'a b;id'")
        self.assertEqual(cmk.qjoin(["echo", "it's"]), "echo 'it'\\''s'")

    def test_interactive_update_command(self):
        self.assertEqual(cmk.update_cmd("s", cmk.Version("2.4.0p43.cre"), False),
                         ["omd", "-V", "2.4.0p43.cre", "update", "s"])

    def test_unattended_update_commands(self):
        """Nur -V/-f sind globale omd-Optionen; alles andere steht hinter 'update'."""
        old = cmk.update_cmd("s", cmk.Version("2.4.0p43.cre"), True)
        self.assertEqual(old, ["omd", "-f", "-V", "2.4.0p43.cre", "update", "--conflict=abort", "s"])
        new = cmk.update_cmd("s", cmk.Version("2.5.0p23.community"), True)
        self.assertEqual(new[:4], ["omd", "-V", "2.5.0p23.community", "update"])
        self.assertEqual(new[-1], "s")
        self.assertEqual(set(new[4:-1]),
                         {"--skeleton=abort", "--pre-flight=abort", "--confirm-version"})
        self.assertNotIn("--conflict=abort", new)  # nicht mit --skeleton kombinierbar

    def test_child_env_has_no_venv(self):
        env = cmk.child_env()
        self.assertNotIn("VIRTUAL_ENV", env)
        self.assertFalse([k for k in env if k.startswith("UV_")])
        self.assertEqual(env["DEBIAN_FRONTEND"], "noninteractive")


class NetworkTest(unittest.TestCase):
    def test_only_https(self):
        for url in ("http://download.checkmk.com/x", "file:///etc/hostname", "ftp://x/y"):
            with self.assertRaises(cmk.UpdateError):
                cmk.http_get(url)

    def test_redirect_downgrade_is_refused(self):
        h = cmk._HttpsOnlyRedirect()
        with self.assertRaises(urllib.error.URLError):
            h.redirect_request(None, None, 302, "Found", {}, "http://download.checkmk.com/x")

    def test_redirect_to_foreign_host_is_refused(self):
        h = cmk._HttpsOnlyRedirect()
        for url in ("https://other.example/x", "https://checkmk.com.other.example/x",
                    "https://evilcheckmk.com/x"):
            with self.assertRaises(urllib.error.URLError):
                h.redirect_request(None, None, 302, "Found", {}, url)


class CriticalTest(unittest.TestCase):
    def test_depth_is_balanced(self):
        self.assertEqual(cmk.Critical.depth, 0)
        with cmk.Critical("a"):
            self.assertEqual(cmk.Critical.depth, 1)
            with cmk.Critical("b"):
                self.assertEqual(cmk.Critical.depth, 2)
        self.assertEqual(cmk.Critical.depth, 0)

    def test_child_gets_its_own_session(self):
        """Strg+C im Terminal trifft die Prozessgruppe - das Kind darf nicht darin sein."""
        with cmk.Critical("test"):
            _, out = cmk.run(["sh", "-c", "ps -o pgid= -p $$; ps -o pgid= -p %d" % os.getpid()])
        child, parent = out.split()
        self.assertNotEqual(child, parent)
        _, out = cmk.run(["sh", "-c", "ps -o pgid= -p $$; ps -o pgid= -p %d" % os.getpid()])
        child, parent = out.split()
        self.assertEqual(child, parent)


class ArchiveTest(unittest.TestCase):
    def _ar(self, members):
        fd, path = tempfile.mkstemp()
        with os.fdopen(fd, "wb") as f:
            f.write(b"!<arch>\n")
            for name, data in members:
                f.write(("%-16s%-12s%-6s%-6s%-8s%-10d`\n" % (name, "0", "0", "0", "100644",
                                                            len(data))).encode())
                f.write(data + (b"\n" if len(data) % 2 else b""))
        self.addCleanup(os.unlink, path)
        return path

    def test_ar_members(self):
        path = self._ar([("debian-binary", b"2.0\n"), ("control.tar.gz", b"abc"),
                         ("data.tar.gz", b"defg")])
        m = cmk.ar_members(path)
        self.assertEqual(sorted(m), ["control.tar.gz", "data.tar.gz", "debian-binary"])
        with open(path, "rb") as f:
            f.seek(m["data.tar.gz"][0])
            self.assertEqual(f.read(m["data.tar.gz"][1]), b"defg")

    def test_not_an_archive(self):
        fd, path = tempfile.mkstemp()
        os.close(fd)
        self.addCleanup(os.unlink, path)
        self.assertEqual(cmk.ar_members(path), {})

    def test_tar_check_wants_the_right_site(self):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "prod"))
        os.symlink("../../versions/2.4.0p15.cre", os.path.join(d, "prod", "version"))
        arc = os.path.join(d, "b.tar.gz")
        with tarfile.open(arc, "w:gz") as t:
            t.add(os.path.join(d, "prod"), arcname="prod")
        self.assertEqual(cmk.tar_check(arc, "prod")[0], 0)
        self.assertNotEqual(cmk.tar_check(arc, "prod_2")[0], 0)
        with open(arc, "r+b") as f:  # abgeschnittenes Archiv
            f.truncate(20)
        self.assertNotEqual(cmk.tar_check(arc, "prod")[0], 0)


class RpmSignatureTest(unittest.TestCase):
    FPRS = ["B1E7106575B723F00611C612434DAC48C4503261",
            "8EE1CD01ED23E37996EF0AF616CAB123DFAC48ED"]
    GOOD = """pkg.rpm:
    Header V4 RSA/SHA256 Signature, key ID c4503261: OK
    Header SHA256 digest: OK
    Payload SHA256 digest: OK
    V4 RSA/SHA256 Signature, key ID c4503261: OK
    MD5 digest: OK
"""

    def test_pinned_key(self):
        self.assertTrue(cmk.rpm_signed_by(self.GOOD, self.FPRS))
        self.assertTrue(cmk.rpm_signed_by(self.GOOD.replace("c4503261", "dfac48ed"), self.FPRS))
        self.assertTrue(cmk.rpm_signed_by(
            self.GOOD.replace("c4503261", "434dac48c4503261"), self.FPRS))

    def test_foreign_key_is_refused(self):
        self.assertFalse(cmk.rpm_signed_by(self.GOOD.replace("c4503261", "8483c65d"), self.FPRS))
        mixed = self.GOOD.replace("    V4 RSA/SHA256 Signature, key ID c4503261",
                                  "    V4 RSA/SHA256 Signature, key ID 8483c65d")
        self.assertFalse(cmk.rpm_signed_by(mixed, self.FPRS))

    def test_unsigned_is_refused(self):
        unsigned = "pkg.rpm:\n    Header SHA256 digest: OK\n    MD5 digest: OK\n"
        self.assertFalse(cmk.rpm_signed_by(unsigned, self.FPRS))
        self.assertFalse(cmk.rpm_signed_by("pkg.rpm: digests OK\n", self.FPRS))

    def test_failed_checks_are_refused(self):
        for bad in ("NOKEY", "BAD", "NOTTRUSTED"):
            out = self.GOOD.replace("key ID c4503261: OK", "key ID c4503261: " + bad, 1)
            self.assertFalse(cmk.rpm_signed_by(out, self.FPRS))
        self.assertFalse(cmk.rpm_signed_by(self.GOOD + "pkg.rpm: DIGESTS SIGNATURES NOT OK\n",
                                           self.FPRS))


def make_ar(members):
    fd, path = tempfile.mkstemp(suffix=".deb")
    with os.fdopen(fd, "wb") as f:
        f.write(b"!<arch>\n")
        for name, data in members:
            f.write(("%-16s%-12s%-6s%-6s%-8s%-10d`\n" % (name, "0", "0", "0", "100644",
                                                        len(data))).encode())
            f.write(data + (b"\n" if len(data) % 2 else b""))
    return path


class StrictArchiveTest(unittest.TestCase):
    def _bad(self, members=None, raw=None):
        path = make_ar(members or [])
        if raw is not None:
            with open(path, "wb") as f:
                f.write(raw)
        self.addCleanup(os.unlink, path)
        with self.assertRaises(ValueError):
            cmk.ar_members(path)

    def test_duplicate_member_is_an_error(self):
        self._bad([("control.tar.gz", b"evil"), ("control.tar.gz", b"good")])

    def test_bad_sizes_are_errors(self):
        head = b"!<arch>\n" + b"%-16s%-12s%-6s%-6s%-8s" % (b"x", b"0", b"0", b"0", b"100644")
        for size in (b"-60", b"1_0", b"abc", b"999999"):
            self._bad(raw=head + b"%-10s`\n" % size + b"data")

    def test_trailing_garbage_is_an_error(self):
        path = make_ar([("debian-binary", b"2.0\n")])
        with open(path, "ab") as f:
            f.write(b"garbage")
        self.addCleanup(os.unlink, path)
        with self.assertRaises(ValueError):
            cmk.ar_members(path)


@unittest.skipUnless(shutil.which("gpg"), "gpg nicht installiert")
class DebSignatureTest(unittest.TestCase):
    """Kompletter .deb-Pruefweg mit einem eigens erzeugten Testschluessel."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(dir="/tmp")  # kurzer Pfad: gpg-agent-Socket
        cls.signer = os.path.join(cls.dir, "s")
        os.makedirs(cls.signer, mode=0o700)
        cls.gpg = ["gpg", "--batch", "--homedir", cls.signer, "--pinentry-mode", "loopback",
                   "--passphrase", ""]
        for uid in ("pinned@test.invalid", "foreign@test.invalid"):
            subprocess.check_call(cls.gpg + ["--quick-generate-key", uid, "rsa2048", "sign",
                                             "never"], stderr=subprocess.DEVNULL)
        out = subprocess.check_output(cls.gpg + ["--with-colons", "--fingerprint"]).decode()
        cls.fprs = [l.split(":")[9] for l in out.splitlines() if l.startswith("fpr:")]
        cls.pub = os.path.join(cls.dir, "pub.gpg")  # enthaelt BEIDE Schluessel
        subprocess.check_call(cls.gpg + ["--yes", "--output", cls.pub, "--export"])
        cls.verifier = cmk.Verifier(os.path.join(cls.dir, "w"), cls.fprs[0], pubkey_file=cls.pub)

    @classmethod
    def tearDownClass(cls):
        subprocess.call(["gpgconf", "--homedir", cls.signer, "--kill", "all"],
                        stderr=subprocess.DEVNULL)
        shutil.rmtree(cls.dir, ignore_errors=True)

    def builder(self, files, key=0, extra=""):
        lines = "".join("\t%s %s %d %s\n" % (hashlib.md5(d).hexdigest(),
                                              hashlib.sha1(d).hexdigest(), len(d), n)
                        for n, d in files)
        text = "Version: 4\nRole: builder\nFiles: \n" + lines
        p = subprocess.run(self.gpg + ["--local-user", self.fprs[key], "--clearsign"],
                           input=text.encode(), stdout=subprocess.PIPE, check=True,
                           stderr=subprocess.DEVNULL)
        return extra.encode() + p.stdout

    FILES = [("debian-binary", b"2.0\n"), ("control.tar.zst", b"control-data"),
             ("data.tar.zst", b"payload" * 1000)]

    def check(self, members):
        path = make_ar(members)
        self.addCleanup(os.unlink, path)
        return self.verifier._verify_dpkg_sig(path)

    def test_keyring_holds_only_the_pinned_key(self):
        self.assertEqual(self.verifier.key_fprs[0], self.fprs[0])
        self.assertNotIn(self.fprs[1], self.verifier.key_fprs)

    def test_genuine_package(self):
        self.assertIs(self.check(self.FILES + [("_gpgbuilder", self.builder(self.FILES))]), True)

    def test_unsigned_package(self):
        self.assertIsNone(self.check(self.FILES))

    def test_unsigned_package_is_refused_by_default(self):
        path = make_ar(self.FILES)
        self.addCleanup(os.unlink, path)
        with self.assertRaises(cmk.UpdateError):
            self.verifier.verify(path, "deb", cmk.Verifier.sha256_of(path))

    def test_modified_content(self):
        evil = [self.FILES[0], ("control.tar.zst", b"control-EVIL"), self.FILES[2]]
        self.assertIs(self.check(evil + [("_gpgbuilder", self.builder(self.FILES))]), False)

    def test_signed_by_foreign_key(self):
        sig = self.builder(self.FILES, key=1)
        self.assertIs(self.check(self.FILES + [("_gpgbuilder", sig)]), False)

    def test_extra_unsigned_member(self):
        m = self.FILES + [("evil.tar", b"x"), ("_gpgbuilder", self.builder(self.FILES))]
        self.assertIs(self.check(m), False)

    def test_extra_member_listed_outside_the_signed_text(self):
        d = b"x"
        line = "\t%s %s 1 evil.tar\n" % (hashlib.md5(d).hexdigest(), hashlib.sha1(d).hexdigest())
        m = self.FILES + [("evil.tar", d),
                          ("_gpgbuilder", self.builder(self.FILES, extra=line))]
        self.assertIs(self.check(m), False)

    def test_duplicate_member_before_the_genuine_one(self):
        m = [self.FILES[0], ("control.tar.zst", b"control-EVIL")] + self.FILES[1:] + \
            [("_gpgbuilder", self.builder(self.FILES))]
        self.assertIs(self.check(m), False)

    def test_signature_block_from_another_package(self):
        other = [self.FILES[0], ("control.tar.zst", b"other"), ("data.tar.zst", b"other")]
        self.assertIs(self.check(self.FILES + [("_gpgbuilder", self.builder(other))]), False)


class HousekeepingTest(unittest.TestCase):
    def test_dry_run_writes_no_state(self):
        d = tempfile.mkdtemp()
        old, cmk.STATEDIR = cmk.STATEDIR, d
        try:
            cmk.State("prod", dry=True).event("done", status="ok")
            self.assertEqual(os.listdir(d), [])
            cmk.State("prod").event("done", status="ok")
            self.assertEqual(os.listdir(d), ["state_prod.json"])
            with open(os.path.join(d, "state_prod.json"), "w") as f:
                f.write("[]")  # gueltiges JSON, aber kein Status
            cmk.State("prod").event("done", status="ok")
        finally:
            cmk.STATEDIR = old
            shutil.rmtree(d)

    def test_rotation_keeps_other_sites_backups(self):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "prod"))
        names = ["prod_2.4.0p%d.cre_vor-x_t.tar.gz" % i for i in range(3)] + \
                ["prod_2_2.4.0p1.cre_vor-x_t.tar.gz"]
        for i, n in enumerate(names):
            f = os.path.join(d, "prod", n)
            open(f, "w").close()
            os.utime(f, (1000 + i, 1000 + i))
        old, cmk.BACKUP_DIR_GLOBAL[0] = cmk.BACKUP_DIR_GLOBAL[0], d
        try:
            cmk.rotate_backups("prod", 1, False)
        finally:
            cmk.BACKUP_DIR_GLOBAL[0] = old
        left = sorted(os.listdir(os.path.join(d, "prod")))
        shutil.rmtree(d)
        self.assertEqual(left, ["prod_2.4.0p2.cre_vor-x_t.tar.gz",
                                "prod_2_2.4.0p1.cre_vor-x_t.tar.gz"])


class FlowTest(unittest.TestCase):
    """Der Ablauf eines Laufs mit nachgestelltem omd: Reihenfolge, Fehlerpfade, Abbruch."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.calls, self.version, self.running = [], "2.4.0p15.cre", True
        self.fail_update = self.break_health = self.signal_during = None
        self.saved = {n: getattr(cmk, n) for n in (
            "run", "site_version", "site_state", "installed_versions", "tar_check",
            "prechecks", "gui_check", "STATEDIR")}
        cmk.STATEDIR = os.path.join(self.tmp, "state")
        cmk.BACKUP_DIR_GLOBAL[0] = os.path.join(self.tmp, "bak")
        cmk.run = self.fake_run
        cmk.site_version = lambda site: cmk.Version(self.version)
        cmk.site_state = lambda site: (
            (2 if self.break_health == self.version else 0) if self.running else 1, "")
        cmk.installed_versions = lambda: {"2.4.0p15.cre", "2.4.0p43.cre", "2.5.0p23.community"}
        cmk.tar_check = lambda f, site: (0, "")
        cmk.prechecks = lambda *a: ([], [])
        cmk.gui_check = lambda site: "http://127.0.0.1/x"
        self._sleep, cmk.time.sleep = cmk.time.sleep, lambda s: None
        cmk.Critical.pending = False
        self.args = argparse.Namespace(
            dry_run=False, yes=True, non_interactive=True, rollback_mode="auto",
            backup_once=False, backup_dir=cmk.BACKUP_DIR_GLOBAL[0], keep_backups=5,
            min_age_days=0, ignore_blockers=False, pkg_dir=self.tmp, distributed_ok=False)

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(cmk, n, v)
        cmk.time.sleep = self._sleep
        cmk.Critical.pending = False
        shutil.rmtree(self.tmp)

    def fake_run(self, cmd, check=True, dry=False, **kw):
        self.calls.append(" ".join(cmd))
        rc = 0
        if cmd[:2] == ["omd", "stop"]:
            self.running = False
        elif cmd[:2] == ["omd", "start"]:
            self.running = True
        elif cmd[:2] == ["omd", "backup"]:
            open(cmd[3], "w").close()
        elif cmd[:2] == ["omd", "restore"]:
            self.version = os.path.basename(cmd[-1]).split("_")[1]
        elif "update" in cmd:
            target = cmd[cmd.index("-V") + 1]
            if self.signal_during == target:
                cmk.Critical.pending = True  # wie ein SIGTERM mitten im Update
            if self.fail_update == target:
                rc = 1
            else:
                self.version = target
        if check and rc:
            raise cmk.UpdateError("Kommando fehlgeschlagen", rc=rc)
        return rc, ""

    def go(self):
        cat = cmk.Catalog(catalog(), FakePlatform())
        return cmk.process_site("prod", cat, FakePlatform(), None, self.args)

    def omd(self, verb):
        return [c for c in self.calls if c.startswith("omd") and (" %s " % verb) in c + " "]

    def test_two_steps_each_with_backup_first(self):
        res = self.go()
        self.assertEqual((res["from"], res["to"]), ("2.4.0p15.cre", "2.5.0p23.community"))
        seq = [c.split()[1] if c.split()[1] != "-f" and c.split()[1] != "-V" else "update"
               for c in self.calls if c.startswith("omd") and "apache" not in c]
        self.assertEqual(seq, ["stop", "backup", "update", "start"] * 2)
        self.assertTrue(self.running)
        self.assertEqual(len(os.listdir(os.path.join(self.args.backup_dir, "prod"))), 2)

    def test_conflict_keeps_old_version_and_restarts(self):
        self.fail_update = "2.5.0p23.community"
        with self.assertRaises(cmk.UpdateError):
            self.go()
        self.assertEqual(self.version, "2.4.0p43.cre")
        self.assertTrue(self.running)
        self.assertEqual(self.omd("restore"), [])

    def test_failed_health_check_rolls_back_one_step(self):
        self.break_health = "2.5.0p23.community"
        with self.assertRaises(cmk.UpdateError):
            self.go()
        self.assertEqual(len(self.omd("restore")), 1)
        self.assertIn("prod_2.4.0p43.cre_vor-2.5.0p23", self.omd("restore")[0])
        self.assertEqual(self.version, "2.4.0p43.cre")
        self.assertTrue(self.running)

    def test_no_rollback_when_mode_is_none(self):
        self.break_health, self.args.rollback_mode = "2.5.0p23.community", "none"
        with self.assertRaises(cmk.UpdateError):
            self.go()
        self.assertEqual(self.omd("restore"), [])

    def test_signal_during_update_finishes_the_step_then_stops(self):
        self.signal_during = "2.4.0p43.cre"
        with self.assertRaises(KeyboardInterrupt):
            self.go()
        self.assertEqual(self.version, "2.4.0p43.cre")  # Schritt 1 fertig, kein Schritt 2
        self.assertTrue(self.running)
        self.assertEqual(self.omd("restore"), [])       # ein gutes Update wird nicht zurueckgerollt

    def test_backup_once_rollback_goes_to_the_start(self):
        self.args.backup_once, self.break_health = True, "2.5.0p23.community"
        with self.assertRaises(cmk.UpdateError):
            self.go()
        self.assertEqual(self.version, "2.4.0p15.cre")
        self.assertTrue(self.running)

    def test_dry_run_changes_nothing(self):
        self.args.dry_run = True
        cmk.run = lambda cmd, check=True, dry=False, **kw: (
            self.fake_run(cmd, check=check) if not dry else (0, ""))
        self.go()
        self.assertEqual(self.version, "2.4.0p15.cre")
        self.assertEqual(self.calls, [])
        self.assertFalse(os.path.exists(os.path.join(cmk.STATEDIR, "state_prod.json")))


class InterruptTest(unittest.TestCase):
    def test_signal_in_critical_is_deferred_not_raised(self):
        import signal
        cmk.Critical.pending = False
        with cmk.Critical("x"):
            os.kill(os.getpid(), signal.SIGTERM)
        self.assertTrue(cmk.Critical.pending)       # kein Abbruch beim Verlassen
        with self.assertRaises(KeyboardInterrupt):
            cmk.check_interrupt()
        cmk.check_interrupt()                        # danach wieder frei

    def test_ignored_sighup_stays_ignored(self):
        import signal
        old = signal.signal(signal.SIGHUP, signal.SIG_IGN)   # wie unter nohup
        try:
            with cmk.Critical("x"):
                os.kill(os.getpid(), signal.SIGHUP)
            self.assertFalse(cmk.Critical.pending)
        finally:
            signal.signal(signal.SIGHUP, old)


if __name__ == "__main__":
    unittest.main()
