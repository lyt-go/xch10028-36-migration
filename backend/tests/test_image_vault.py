"""图像换库核验子系统的单元/场景测试（仅用标准库 unittest）。

运行：
    cd backend
    .venv/bin/python -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.image_vault.credentials import credential_id_for  # noqa: E402
from app.image_vault.pngkit import sha256_hex, validate_png  # noqa: E402
from app.image_vault.service import ImageVaultService, VaultError  # noqa: E402

FIX = BACKEND_DIR / "data" / "image_vault"
HA = sha256_hex((FIX / "old_library" / "FEAT-6620" / "IMG-6620.png").read_bytes())
HB = sha256_hex((FIX / "field_intake" / "FEAT-6620" / "IMG-6620.png").read_bytes())
HC = sha256_hex((FIX / "new_library" / "FEAT-6621" / "IMG-6620.png").read_bytes())
SUPP_BYTES = (FIX / "field_intake" / "FEAT-6620" / "IMG-6620.png").read_bytes()
CORRUPT_BYTES = SUPP_BYTES[: int(len(SUPP_BYTES) * 0.37)]


class ImageVaultScenarioTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="vault-unittest-")
        self.vault = ImageVaultService(home=Path(self._tmp.name) / "runtime")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_legacy_csv_preserves_absolute_path_and_hashes(self) -> None:
        csv_info = self.vault.legacy_csv()
        row = next(r for r in csv_info["rows"] if r["archive_no"] == "IMG-6620")
        self.assertEqual(
            row["abs_path"],
            "/ws-archaeo-01/old_photo_library/FEAT-6620/IMG-6620.png")
        self.assertEqual(row["sha256"], HA)
        # 旧 CSV 文件本身不被服务改写：再次读取哈希稳定
        again = self.vault.legacy_csv()
        self.assertEqual(again["sha256"], csv_info["sha256"])

    def test_02_legacy_reference_resolves_original_not_same_name(self) -> None:
        view = self.vault.resolve("IMG-6620")
        self.assertTrue(view["content_verified"])
        self.assertEqual(view["sha256"], HA)
        self.assertEqual(view["feature_code"], "FEAT-6620")
        data, _media, meta = self.vault.read_raw("IMG-6620")
        self.assertEqual(sha256_hex(data), HA)
        self.assertTrue(validate_png(data)["ok"])
        self.assertNotEqual(HA, HC)
        # 完整旧绝对路径与后缀映射
        self.assertEqual(
            self.vault.resolve(
                "/ws-archaeo-01/old_photo_library/FEAT-6620/IMG-6620.png")["sha256"], HA)
        self.assertEqual(self.vault.resolve("FEAT-6620/IMG-6620.png")["sha256"], HA)

    def test_03_feature_mismatch_and_filename_fallback_refused(self) -> None:
        with self.assertRaises(VaultError) as ctx:
            self.vault.resolve("IMG-6620", feature_code="FEAT-6621")
        self.assertEqual(ctx.exception.code, "feature_binding_mismatch")
        with self.assertRaises(VaultError) as ctx2:
            self.vault.resolve("IMG-6620.png")
        self.assertEqual(ctx2.exception.code, "filename_fallback_refused")
        # 同名线索中 FEAT-6621 的图确实是另一份内容
        hits = self.vault.by_file_name("IMG-6620.png")["matches"]
        foreign = [m for m in hits if m["feature_code"] == "FEAT-6621"]
        self.assertTrue(foreign)
        self.assertTrue(all(m["sha256"] == HC for m in foreign))

    def test_04_supplement_and_corrupt_intake(self) -> None:
        supp = self.vault.receive_candidate(
            file_name="IMG-6620.png", feature_code="FEAT-6620", data=SUPP_BYTES,
            archive_no="IMG-6620")
        self.assertEqual(supp["status"], "verified_candidate")
        self.assertTrue(supp["archivable"])
        self.assertEqual(supp["sha256"], HB)
        # 主引用不被同名补件顶替
        self.assertEqual(self.vault.resolve("IMG-6620")["sha256"], HA)

        bad = self.vault.receive_candidate(
            file_name="IMG-6620.png", feature_code="FEAT-6620", data=CORRUPT_BYTES,
            archive_no="IMG-6620")
        self.assertEqual(bad["status"], "rejected_corrupt")
        self.assertFalse(bad["archivable"])
        with self.assertRaises(VaultError):
            self.vault.read_candidate_raw(bad["candidate_id"])
        self.assertTrue((self.vault.home / bad["storage_rel"]).exists())

    def test_05_failed_migration_resume_same_credential_no_double_count(self) -> None:
        failed = self.vault.migrate("IMG-6620", simulate_failure=True)
        self.assertFalse(failed["ok"])
        cid = failed["credential"]["credential_id"]
        self.assertEqual(cid, credential_id_for("IMG-6620", HA))
        # 已核副本对象保留
        ar = self.vault._get_archive("IMG-6620")
        self.assertTrue((self.vault.home / ar["object_rel"]).exists())
        self.assertEqual(self.vault.usage_summary()["distinct_used_image_count"], 1)

        resumed = self.vault.resume("IMG-6620")
        self.assertTrue(resumed["ok"])
        self.assertEqual(resumed["credential"]["credential_id"], cid)
        self.assertEqual(
            len(self.vault.trace("IMG-6620")["migration"]["attempts"]), 2)
        # 旧引用迁移后仍取原件
        view = self.vault.resolve(
            "legacy:///ws-archaeo-01/old_photo_library/FEAT-6620/IMG-6620.png")
        self.assertEqual(view["sha256"], HA)
        self.assertEqual(self.vault.usage_summary()["distinct_used_image_count"], 1)
        # 幂等重放
        replay = self.vault.migrate("IMG-6620")
        self.assertTrue(replay["idempotent"])

    def test_06_case_retrieval_categories_and_usability(self) -> None:
        self.vault.migrate("IMG-6620")
        self.vault.receive_candidate(
            file_name="IMG-6620.png", feature_code="FEAT-6620", data=SUPP_BYTES,
            archive_no="IMG-6620")
        bad = self.vault.receive_candidate(
            file_name="IMG-6620.png", feature_code="FEAT-6620", data=CORRUPT_BYTES,
            archive_no="IMG-6620")
        bundle = self.vault.case_retrieval("FEAT-6620", requester="遗迹案卷")
        g = bundle["groups"]
        self.assertEqual(g["actual_photos"][0]["archive_no"], "IMG-6620")
        self.assertTrue(g["actual_photos"][0]["direct_use"])
        repair = g["repair_pending_old"][0]
        self.assertEqual(repair["archive_no"], "IMG-6619")
        self.assertFalse(repair["direct_use"])
        self.assertTrue(any(i["candidate_id"] == bad["candidate_id"] for i in g["rejected"]))
        self.assertFalse(bundle["guard"]["filename_fallback_used"])
        self.assertTrue(bundle["foreign_same_name_files"])
        check = self.vault.verify_reference(credential=bundle["shared_credential"]["token"])
        self.assertTrue(check["overall"])

    def test_07_shared_credential_archive_and_corrupt_rejection(self) -> None:
        self.vault.migrate("IMG-6620")
        supp = self.vault.receive_candidate(
            file_name="IMG-6620.png", feature_code="FEAT-6620", data=SUPP_BYTES,
            archive_no="IMG-6620")
        bad = self.vault.receive_candidate(
            file_name="IMG-6620.png", feature_code="FEAT-6620", data=CORRUPT_BYTES,
            archive_no="IMG-6620")
        bundle = self.vault.case_retrieval("FEAT-6620")
        primary_arch = self.vault.photography_archive(
            archive_no="IMG-6620", credential=bundle["shared_credential"]["token"])
        self.assertTrue(primary_arch["ok"])
        supp_arch = self.vault.photography_archive(candidate_id=supp["candidate_id"])
        self.assertEqual(supp_arch["archive"]["archive_no"], "IMG-6623")
        self.assertEqual(supp_arch["archive"]["supplement_of"], "IMG-6620")
        with self.assertRaises(VaultError) as ctx:
            self.vault.photography_archive(candidate_id=bad["candidate_id"])
        self.assertEqual(ctx.exception.code, "candidate_not_verifiable")
        with self.assertRaises(VaultError):
            self.vault.photography_archive(
                archive_no="IMG-6620", credential="IVC1.bad.sig")
        # 终态原件可核对
        final = self.vault.verify_reference("IMG-6620")
        self.assertTrue(final["overall"])
        self.assertEqual(self.vault.usage_summary()["distinct_used_image_count"], 2)

    def test_08_walkthrough_all_steps_pass(self) -> None:
        report = self.vault.run_walkthrough()
        failed = [s for s in report["steps"] if not s["ok"]]
        self.assertEqual([], failed, msg=str(failed))
        self.assertTrue(report["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
