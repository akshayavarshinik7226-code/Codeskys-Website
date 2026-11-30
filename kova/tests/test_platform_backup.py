"""Platform disaster recovery: encrypted backup of the live database + instance files, verify, tamper/key checks,
and a real restore that a fresh website process boots from (sign-in and decrypting a stored secret)."""
import importlib.util
import os
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet

from kova import create_app

from .base import STUDENT
from .test_platform import PlatformCase

ROOT = Path(__file__).resolve().parents[1]


def _tool():
    spec = importlib.util.spec_from_file_location("cs_platform_backup", ROOT / "infra" / "platform" / "backup.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PlatformBackup(PlatformCase):
    def setUp(self):
        super().setUp()
        self.tool = _tool()
        self.out = Path(tempfile.mkdtemp())
        key = self.out / "k.key"
        key.write_bytes(Fernet.generate_key())
        os.environ["CODESKYS_PLATFORM_BACKUP_KEY_FILE"] = str(key)
        os.environ["CODESKYS_PLATFORM_BACKUP_DIR"] = str(self.out / "backups")
        self.addCleanup(os.environ.pop, "CODESKYS_PLATFORM_BACKUP_KEY_FILE", None)
        self.addCleanup(os.environ.pop, "CODESKYS_PLATFORM_BACKUP_DIR", None)
        self.as_student()
        self.create(deploy=False)
        r = self.call("post", "/api/projects/web-app/env", {"key": "API_KEY", "value": "restore-me-42", "secret": True})
        self.assertIn(r.status_code, (200, 201))
        self.db = Path(self.app.config["DATABASE"])
        self.inst = Path(self.app.config["INSTANCE_DIR"])
        (self.inst / "site-cache").mkdir(exist_ok=True)
        (self.inst / "site-cache" / "junk.br").write_bytes(b"x")

    def test_backup_verify_and_restore_into_a_working_site(self):
        f = self.tool.backup(self.db, self.inst, keep=3)
        v = self.tool.verify(f)
        self.assertTrue(v["ok"])
        self.assertGreater(v["rows"], 0)
        dest = self.out / "restored"
        m = self.tool.restore(f, dest)
        self.assertIn("projects", m["rows"])
        self.assertFalse((dest / "site-cache").exists())                     # caches are not backed up
        # a fresh website process on the restored folder
        os.environ["KOVA_INSTANCE_DIR"] = str(dest)
        app = create_app({"TESTING": True, "DATABASE": str(dest / "kova.db"), "COOLIFY_URL": "", "COOLIFY_TOKEN": "",
                          "ONE_ACCOUNT_PER_BROWSER": False})
        c = app.test_client()
        self.login(STUDENT[0], STUDENT[2], client=c)
        env = c.get("/api/projects/web-app/env").get_json()["env"]
        r = c.get(f"/api/projects/web-app/env/{env[0]['id']}/reveal")
        self.assertEqual(r.get_json()["env"]["value"], "restore-me-42")       # encryption key restored too
        with self.assertRaises(self.tool.BackupError):
            self.tool.restore(f, dest)                                        # never into a non-empty folder

    def test_tampering_truncation_and_wrong_key_are_detected(self):
        f = self.tool.backup(self.db, None)
        raw = bytearray(f.read_bytes())
        bad = f.with_name("tampered.cbak")
        raw[len(raw) // 2] ^= 1
        bad.write_bytes(bytes(raw))
        with self.assertRaises(self.tool.BackupError):
            self.tool.verify(bad)
        cut = f.with_name("cut.cbak")
        cut.write_bytes(f.read_bytes()[:-10])
        with self.assertRaises(self.tool.BackupError):
            self.tool.verify(cut)
        Path(os.environ["CODESKYS_PLATFORM_BACKUP_KEY_FILE"]).write_bytes(Fernet.generate_key())
        with self.assertRaises(self.tool.BackupError):
            self.tool.verify(f)

    def test_scheduled_run_retention_and_status(self):
        for _ in range(3):
            s = self.tool.scheduled(self.db, None, keep=2)
            self.assertTrue(s["ok"], s)
        files = sorted((self.out / "backups").glob("*.cbak"))
        self.assertLessEqual(len(files), 2)
        self.assertTrue((self.out / "backups" / "status.json").is_file())
        self.assertEqual(self.tool.main(["verify", "--file", str(files[-1])]), 0)
