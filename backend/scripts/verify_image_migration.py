#!/usr/bin/env python3
"""图像换库核验 · FEAT-6620 / IMG-6620 场景端到端验收脚本。

完整重演任务要求的办理过程：

  1. 旧归档号与旧 CSV（含绝对路径字段）原样查回；
  2. 用旧引用打开编年表已领用的 IMG-6620，核验内容确实属于 FEAT-6620；
  3. 识别换库期间外业补报的同名补件、另一遗迹 FEAT-6621 的同名图；
  4. 模拟一个损坏同名文件，确认被拦截隔离、不能归档；
  5. 模拟换库失败：已核副本与凭据保留，已用图计数不增加；
  6. 用同一归档号续办：复用同一凭据/对象，旧引用迁移后仍取到原件；
  7. 旧编号回查实际领用台账；
  8. 遗迹案卷取图回查实际照片/待修旧件/待归档补件，输出可用性矩阵；
  9. 摄影整理归档共用同一核验凭据；损坏件归档被拒；
 10. 恢复后原件、旧件、凭据全部仍可核对。

用法：

    # 进程内直接驱动领域服务（默认使用 backend/runtime/image_vault 运行态）
    python3 scripts/verify_image_migration.py

    # 针对已启动的后端（uvicorn app.main:app --port 8000）走真实 HTTP
    python3 scripts/verify_image_migration.py --http http://127.0.0.1:8000

    # 进程内模式使用隔离运行态目录
    python3 scripts/verify_image_migration.py --home /tmp/vault-verify-home

退出码：0 全部断言通过；1 存在失败项。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
FIXTURE_DIR = BACKEND_DIR / "data" / "image_vault"

# 让脚本在任意工作目录下都能导入 app 包（进程内模式）。
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.image_vault.credentials import credential_id_for  # noqa: E402
from app.image_vault.pngkit import sha256_hex, validate_png  # noqa: E402


# ---------------------------------------------------------------------------
# 报告与断言
# ---------------------------------------------------------------------------

class Report:
    def __init__(self) -> None:
        self.passed = 0
        self.failures: list[tuple[str, str]] = []

    def step(self, index: int, title: str) -> None:
        print(f"\n{'=' * 78}\n[{index:02d}] {title}\n{'=' * 78}")

    def check(self, condition: bool, label: str, detail: str = "") -> bool:
        if condition:
            self.passed += 1
            print(f"  [PASS] {label}")
        else:
            self.failures.append((label, detail))
            print(f"  [FAIL] {label}  -- {detail}")
        return bool(condition)

    def expect_error(self, fn, label: str, *, code: str | None = None) -> Any:
        try:
            result = fn()
        except Exception as exc:  # noqa: BLE001
            got_code = getattr(exc, "code", None)
            ok = True
            if code is not None:
                ok = got_code == code
            self.check(ok, label, f"抛出 {type(exc).__name__}: {exc} (code={got_code})")
            return exc
        self.check(False, label, f"预期失败但成功返回：{str(result)[:200]}")
        return None

    def summary(self) -> int:
        print(f"\n{'#' * 78}\n验收断言：通过 {self.passed} 项，失败 {len(self.failures)} 项")
        if self.failures:
            print("失败项：")
            for label, detail in self.failures:
                print(f"  - {label} :: {detail}")
            print("VERIFICATION_RESULT: FAILED")
            return 1
        print("VERIFICATION_RESULT: ALL_CHECKS_PASSED")
        return 0


def short(sha: str | None, n: int = 16) -> str:
    return (sha or "?")[:n]


# ---------------------------------------------------------------------------
# 客户端抽象：进程内服务 与 HTTP 两种驱动
# ---------------------------------------------------------------------------

class LocalClient:
    mode = "local"

    def __init__(self, home: str | None) -> None:
        from app.image_vault.service import ImageVaultService  # noqa: E402
        self._tmp = None
        if home is None:
            self.vault = ImageVaultService()
        else:
            self.vault = ImageVaultService(home=home)

    def reset(self) -> dict[str, Any]:
        return self.vault.reset()

    def legacy_csv(self) -> dict[str, Any]:
        return self.vault.legacy_csv()

    def by_name(self, name: str) -> dict[str, Any]:
        return self.vault.by_file_name(name)

    def resolve(self, ref: str, *, feature_code: str | None = None,
                actor: str | None = None, record_open: bool = False) -> dict[str, Any]:
        return self.vault.resolve(ref, feature_code=feature_code, actor=actor,
                                  record_open=record_open)

    def raw(self, ref: str) -> bytes:
        return self.vault.read_raw(ref)[0]

    def candidate_raw(self, cid: str) -> bytes:
        return self.vault.read_candidate_raw(cid)[0]

    def upload_raw(self, *, file_name: str, feature_code: str, data: bytes,
                   archive_no: str | None = None, source: str = "field_intake",
                   actor: str = "外业补报") -> dict[str, Any]:
        return self.vault.receive_candidate(
            file_name=file_name, feature_code=feature_code, data=data,
            archive_no=archive_no, source=source, actor=actor)

    def migrate(self, archive_no: str, *, simulate_failure: bool = False) -> dict[str, Any]:
        return self.vault.migrate(archive_no, simulate_failure=simulate_failure)

    def resume(self, archive_no: str) -> dict[str, Any]:
        return self.vault.resume(archive_no)

    def case(self, feature_code: str, requester: str) -> dict[str, Any]:
        return self.vault.case_retrieval(feature_code, requester=requester)

    def archive(self, **kwargs: Any) -> dict[str, Any]:
        return self.vault.photography_archive(**kwargs)

    def trace(self, archive_no: str) -> dict[str, Any]:
        return self.vault.trace(archive_no)

    def verify(self, ref: str | None = None, credential: str | None = None) -> dict[str, Any]:
        return self.vault.verify_reference(ref=ref, credential=credential)

    def usage(self) -> dict[str, Any]:
        return self.vault.usage_summary()

    def ledger(self) -> dict[str, Any]:
        return self.vault.ledger(limit=500)


class HttpError(Exception):
    def __init__(self, status: int, payload: Any):
        super().__init__(f"HTTP {status}: {payload}")
        self.status = status
        self.payload = payload
        detail = payload.get("detail") if isinstance(payload, dict) else None
        if isinstance(detail, dict):
            self.code = detail.get("code")
            self.message = detail.get("message")
        elif isinstance(payload, dict) and payload.get("code"):
            # 领域异常处理器把 code/message 放在响应顶层
            self.code = payload.get("code")
            self.message = payload.get("message")
        else:
            self.code = None
            self.message = str(detail or payload)


class HttpClient:
    mode = "http"

    def __init__(self, base_url: str) -> None:
        self.base = base_url.rstrip("/")

    def _request(self, method: str, path: str, *, json_body: Any = None,
                 raw_body: bytes | None = None, query: dict[str, str] | None = None) -> Any:
        url = self.base + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {"Accept": "application/json"}
        data: bytes | None = None
        if json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif raw_body is not None:
            data = raw_body
            headers["Content-Type"] = "application/octet-stream"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read()
                if resp.headers.get("Content-Type", "").startswith("application/json"):
                    return json.loads(body.decode("utf-8"))
                return body
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            try:
                payload = json.loads(body)
            except json.JSONDecodeError:
                payload = {"detail": body}
            raise HttpError(exc.code, payload) from exc

    def reset(self) -> dict[str, Any]:
        return self._request("POST", "/api/image-vault/reset")

    def legacy_csv(self) -> dict[str, Any]:
        return self._request("GET", "/api/image-vault/csv/legacy")

    def by_name(self, name: str) -> dict[str, Any]:
        return self._request("GET", "/api/image-vault/by-name", query={"file_name": name})

    def resolve(self, ref: str, *, feature_code: str | None = None,
                actor: str | None = None, record_open: bool = False) -> dict[str, Any]:
        query: dict[str, str] = {"ref": ref}
        if feature_code:
            query["feature_code"] = feature_code
        if actor:
            query["actor"] = actor
        if record_open:
            query["record_open"] = "true"
        return self._request("GET", "/api/image-vault/resolve", query=query)

    def raw(self, ref: str) -> bytes:
        return self._request("GET", "/api/image-vault/raw", query={"ref": ref})

    def candidate_raw(self, cid: str) -> bytes:
        return self._request("GET", f"/api/image-vault/candidates/{cid}/raw")

    def upload_raw(self, *, file_name: str, feature_code: str, data: bytes,
                   archive_no: str | None = None, source: str = "field_intake",
                   actor: str = "外业补报") -> dict[str, Any]:
        query = {"file_name": file_name, "feature_code": feature_code,
                 "source": source, "actor": actor}
        if archive_no:
            query["archive_no"] = archive_no
        payload = self._request("POST", "/api/image-vault/intake", raw_body=data, query=query)
        return payload["candidate"]

    def migrate(self, archive_no: str, *, simulate_failure: bool = False) -> dict[str, Any]:
        return self._request("POST", "/api/image-vault/migration/run",
                             json_body={"archive_no": archive_no,
                                        "simulate_failure": simulate_failure})

    def resume(self, archive_no: str) -> dict[str, Any]:
        return self._request("POST", "/api/image-vault/migration/resume",
                             json_body={"archive_no": archive_no})

    def case(self, feature_code: str, requester: str) -> dict[str, Any]:
        return self._request("POST", "/api/image-vault/case-requests",
                             json_body={"feature_code": feature_code, "requester": requester})

    def archive(self, **kwargs: Any) -> dict[str, Any]:
        return self._request("POST", "/api/image-vault/photography/archive", json_body=kwargs)

    def trace(self, archive_no: str) -> dict[str, Any]:
        return self._request("GET", f"/api/image-vault/archives/{archive_no}/trace")

    def verify(self, ref: str | None = None, credential: str | None = None) -> dict[str, Any]:
        query: dict[str, str] = {}
        if ref:
            query["ref"] = ref
        if credential:
            query["credential"] = credential
        return self._request("GET", "/api/image-vault/verify", query=query)

    def usage(self) -> dict[str, Any]:
        return self._request("GET", "/api/image-vault/usage-summary")

    def ledger(self) -> dict[str, Any]:
        return self._request("GET", "/api/image-vault/ledger", query={"limit": "500"})


# ---------------------------------------------------------------------------
# 场景驱动
# ---------------------------------------------------------------------------

def load_fixture_bytes() -> dict[str, bytes]:
    paths = {
        "ha": FIXTURE_DIR / "old_library" / "FEAT-6620" / "IMG-6620.png",
        "hd": FIXTURE_DIR / "old_library" / "FEAT-6620" / "IMG-6619.png",
        "hc": FIXTURE_DIR / "new_library" / "FEAT-6621" / "IMG-6620.png",
        "hb": FIXTURE_DIR / "field_intake" / "FEAT-6620" / "IMG-6620.png",
    }
    missing = [str(p) for p in paths.values() if not p.exists()]
    if missing:
        raise SystemExit(
            "夹具缺失，服务首次启动会自动生成；也可先运行后端或执行 "
            "`python -c \"import sys; sys.path.insert(0,'backend'); "
            "from app.image_vault.bootstrap import ensure_fixtures; ensure_fixtures()\"`。\n"
            + "\n".join(missing))
    return {key: path.read_bytes() for key, path in paths.items()}


def run_scenario(client: LocalClient | HttpClient, report: Report) -> int:
    fx = load_fixture_bytes()
    ha, hd, hc, hb = (sha256_hex(fx[k]) for k in ("ha", "hd", "hc", "hb"))
    corrupt = fx["hb"][: int(len(fx["hb"]) * 0.37)]
    hx = sha256_hex(corrupt)
    expected_cid = credential_id_for("IMG-6620", ha)
    print(f"运行模式：{client.mode}")
    print(f"基准哈希  H_A IMG-6620/FEAT-6620 原件 = {ha}")
    print(f"          H_D IMG-6619/FEAT-6620 待修  = {hd}")
    print(f"          H_C IMG-6621 同名异源         = {hc}")
    print(f"          H_B 外业补报同名补件          = {hb}")
    print(f"          H_X 模拟损坏文件              = {hx}")

    client.reset()

    # 1. 旧 CSV 原样查回 ---------------------------------------------------
    report.step(1, "旧归档号与旧 CSV 路径字段按原样查回")
    csv_info = client.legacy_csv()
    rows = {r["archive_no"]: r for r in csv_info["rows"]}
    r6620 = rows["IMG-6620"]
    report.check(r6620["abs_path"] == "/ws-archaeo-01/old_photo_library/FEAT-6620/IMG-6620.png",
                  "CSV 保留旧工作站绝对路径字段 abs_path", r6620.get("abs_path", ""))
    report.check(r6620["sha256"] == ha, "CSV 中 IMG-6620 哈希与旧库字节一致",
                 f"csv={short(r6620['sha256'])} disk={short(ha)}")
    csv_hash_ok = all(
        rows[no]["sha256"] == sha256_hex(
            (FIXTURE_DIR / "old_library" / r["feature_code"] / r["file_name"]).read_bytes())
        for no, r in rows.items() if (FIXTURE_DIR / "old_library" / r["feature_code"] / r["file_name"]).exists()
    )
    report.check(csv_hash_ok, "CSV 全部旧行哈希均可在导入旧库束中复核")
    report.check(csv_info["path"].endswith("photo_archive_legacy.csv"),
                  "旧 CSV 文件路径可查", csv_info["path"])

    # 2. 旧引用打开编年表照片（迁移前） ------------------------------------
    report.step(2, "用旧引用打开编年表已领用的 IMG-6620（换库前）")
    view = client.resolve("IMG-6620", actor="编年表", record_open=True)
    report.check(view["content_verified"] and view["sha256"] == ha,
                  "归档号引用解析到 FEAT-6620 原件且哈希一致",
                  f"got={short(view.get('sha256'))}")
    report.check(view["feature_code"] == "FEAT-6620", "内容绑定原遗迹 FEAT-6620")
    report.check(view["migration_status"] == "legacy_only"
                 and view["reference_kind"] == "legacy_absolute_path",
                  "迁移前仍走旧绝对路径引用")
    raw_a = client.raw("IMG-6620")
    report.check(sha256_hex(raw_a) == ha and validate_png(raw_a)["ok"],
                  "GET 原始字节即为旧库原件且为合法 PNG", f"{len(raw_a)} bytes")
    view_path = client.resolve(r6620["abs_path"])
    report.check(view_path["sha256"] == ha, "用 CSV 中的完整旧绝对路径也能打开同一原件")
    view_suffix = client.resolve("FEAT-6620/IMG-6620.png")
    report.check(view_suffix["sha256"] == ha, "跨工作站路径后缀映射同样核验到原件")
    report.check(sha256_hex(raw_a) != hc,
                  "取到的内容不是 FEAT-6621 的同名图 H_C",
                  f"A={short(ha)} C={short(hc)}")
    report.expect_error(
        lambda: client.resolve("IMG-6620", feature_code="FEAT-6621"),
        "遗迹参数不符时拒绝出图（防跨遗迹错领）", code="feature_binding_mismatch")
    report.expect_error(
        lambda: client.resolve("IMG-6620.png"),
        "直接用同名文件名兜底被拒绝并返回碰撞证据", code="filename_fallback_refused")

    # 3. 同名碰撞全景 ------------------------------------------------------
    report.step(3, "换库前的同名文件格局：一个文件名，三个身份")
    name_info = client.by_name("IMG-6620.png")
    matches = name_info["matches"]
    report.check(len(matches) >= 3, f"同名命中 {len(matches)} 处（旧 CSV 两行 + 新库索引一行）",
                  json.dumps([(m.get("source"), m.get("archive_no"), m.get("feature_code"))
                              for m in matches], ensure_ascii=False))
    foreign = [m for m in matches if m.get("feature_code") == "FEAT-6621"]
    report.check(bool(foreign) and all(m["sha256"] == hc for m in foreign),
                  "另一遗迹 FEAT-6621 的同名图内容为 H_C", f"hits={len(foreign)}")
    report.check(all(m["sha256"] != ha for m in matches if m.get("archive_no") == "IMG-6621"
                     or (m.get("feature_code") == "FEAT-6621")),
                  "同名异源：FEAT-6621 文件哈希不等于 IMG-6620 原件")

    # 4. 换库中补传同名补件 + 损坏文件 -------------------------------------
    report.step(4, "换库过程中外业补报同名补件，并模拟一个损坏文件")
    supp = client.upload_raw(
        file_name="IMG-6620.png", feature_code="FEAT-6620", data=fx["hb"],
        archive_no="IMG-6620", source="field_report_during_switch", actor="外业队员乙")
    report.check(supp["status"] == "verified_candidate" and supp["archivable"] is True
                 and supp["sha256"] == hb,
                  "同名补件内容核验通过，状态=待归档（不自动顶替主照片）",
                  f"status={supp['status']} cid={supp['candidate_id']}")
    primary_after_upload = client.resolve("IMG-6620")
    report.check(primary_after_upload["sha256"] == ha,
                  "补传同名文件后，IMG-6620 主引用仍指向原遗迹原件 H_A")

    bad = client.upload_raw(
        file_name="IMG-6620.png", feature_code="FEAT-6620", data=corrupt,
        archive_no="IMG-6620", source="fault_injection", actor="演练脚本")
    report.check(bad["status"] == "rejected_corrupt" and bad["archivable"] is False,
                  "截断/损坏的同名文件被判定损坏并隔离，不能作为可归档照片",
                  f"reason={bad.get('reason')}")
    report.check(bad["sha256"] == hx and not validate_png(corrupt)["ok"],
                  "损坏件哈希与解码校验证据留痕", f"H_X={short(hx)}")
    report.expect_error(lambda: client.candidate_raw(bad["candidate_id"]),
                        "损坏候选不允许取图", code=None)
    if client.mode == "local":
        quarantine = client.vault.home / bad["storage_rel"]
        report.check(quarantine.exists(), f"损坏字节已写入隔离区 {quarantine.relative_to(client.vault.home)}")

    # 5. 模拟换库失败 ------------------------------------------------------
    report.step(5, "模拟换库失败：已核副本保留，已用图计数不增加")
    failed = client.migrate("IMG-6620", simulate_failure=True)
    report.check(failed.get("ok") is False and failed.get("status") == "failed",
                  "首次迁移在切换阶段失败（演练注入）", failed.get("message", ""))
    cid = failed["credential"]["credential_id"]
    report.check(cid == expected_cid, f"失败时已签发确定性凭据 {cid}", f"expected={expected_cid}")
    failed_view = client.resolve("IMG-6620")
    report.check(failed_view["sha256"] == ha, "失败后旧引用仍能取到原件（失败不破坏旧链）")
    usage_fail = client.usage()
    report.check(usage_fail["distinct_used_image_count"] == 1,
                  "换库失败/已核副本未被计成另一张已用图（不同已用图=1，仅编年表领用）",
                  f"keys={usage_fail['used_image_keys']}")
    ledger_before = client.ledger()
    report.check(any(e["type"] == "checkout" and e.get("actor", "").startswith("编年表")
                     and e.get("sha256") == ha for e in ledger_before["items"]),
                  "台账中编年表对 IMG-6620 的原始领用记录仍在")

    # 6. 同一归档号续办 ----------------------------------------------------
    report.step(6, "用同一归档号 IMG-6620 续办，复用同一凭据与已核副本")
    resumed = client.resume("IMG-6620")
    report.check(resumed.get("ok") is True and resumed.get("status") == "completed",
                  "续办成功完成迁移", resumed.get("message", ""))
    report.check(resumed["credential"]["credential_id"] == cid,
                  "续办复用同一核验凭据 ID（不是新凭据/新图）", f"{cid}")
    trace1 = client.trace("IMG-6620")
    attempts = trace1["migration"]["attempts"]
    report.check(len(attempts) == 2 and attempts[0]["outcome"] == "failed"
                 and attempts[1]["outcome"] == "completed",
                  "迁移尝试留痕：第 1 次失败、第 2 次续办成功",
                  json.dumps([(a["run"], a["outcome"]) for a in attempts], ensure_ascii=False))
    old_ref_after = client.resolve("legacy:///ws-archaeo-01/old_photo_library/FEAT-6620/IMG-6620.png")
    report.check(old_ref_after["reference_kind"] == "vault_content_reference"
                 and old_ref_after["sha256"] == ha,
                  "旧引用在新库迁移后解析到内容核验引用，内容仍是原件 H_A")
    raw_after = client.raw("vault://img/IMG-6620@1")
    report.check(sha256_hex(raw_after) == ha, "新引用原始字节哈希=H_A，可跨工作站核验")
    replay = client.migrate("IMG-6620")
    report.check(replay.get("idempotent") is True, "重复提交迁移按同一归档号幂等返回")
    trace2 = client.trace("IMG-6620")
    report.check(len(trace2["migration"]["attempts"]) == 2,
                  "幂等重放没有新增迁移尝试")
    usage_resume = client.usage()
    report.check(usage_resume["distinct_used_image_count"] == 1,
                  "续办后不同已用图数仍为 1", f"keys={usage_resume['used_image_keys']}")

    # 7. 旧编号回查 --------------------------------------------------------
    report.step(7, "旧归档号如何回查：CSV 路径字段 → 引用版本 → 凭据 → 领用台账")
    t = client.trace("IMG-6620")
    report.check(t["old_csv"]["preserved"] is True
                 and t["old_csv"]["preserved_absolute_path"] == r6620["abs_path"],
                  "trace 中原样回显旧 CSV 的 abs_path 字段")
    versions = [c["version"] for c in t["reference_chain"]]
    report.check("v0-legacy-absolute-path" in versions
                 and "v1-verified-content-reference" in versions,
                  "引用版本链保留 v0 旧绝对路径与 v1 内容引用")
    checkout_events = [e for e in t["usage_events"] if e["type"] == "checkout"]
    report.check(bool(checkout_events) and checkout_events[0]["sha256"] == ha
                 and "编年表" in checkout_events[0]["actor"],
                  "旧引用仍能查出编年表的实际领用记录",
                  json.dumps(checkout_events[-1] if checkout_events else {}, ensure_ascii=False)[:300])
    cred_check = client.verify(credential=t["credential"]["token"])
    report.check(cred_check["overall"] is True, "回查到的凭据验签与绑定一致",
                 json.dumps(cred_check.get("failures", []), ensure_ascii=False))

    # 8. 遗迹案卷取图 ------------------------------------------------------
    report.step(8, "遗迹案卷取图请求：实际照片 / 待修旧件 / 待归档补件 一次回查")
    bundle = client.case("FEAT-6620", "遗迹案卷")
    g = bundle["groups"]
    actual = g["actual_photos"]
    repair = g["repair_pending_old"]
    supp_items = g["supplements"]
    rejected = g["rejected"]
    report.check(len(actual) == 1 and actual[0]["archive_no"] == "IMG-6620"
                 and actual[0]["direct_use"] is True and actual[0]["sha256"] == ha,
                  "实际照片 IMG-6620 可直接用于遗迹办理")
    report.check(len(repair) == 1 and repair[0]["archive_no"] == "IMG-6619"
                 and repair[0]["direct_use"] is False and repair[0]["sha256"] == hd,
                  "待修旧件 IMG-6619 可回查但标记为待修、不可直接作主图",
                  repair[0].get("use_reason", ""))
    raw_repair = client.raw("IMG-6619")
    report.check(sha256_hex(raw_repair) == hd, "待修旧件字节仍可取出并核对 H_D")
    supp_item = next((i for i in supp_items if i.get("candidate_id") == supp["candidate_id"]), None)
    report.check(supp_item is not None and supp_item["category"] == "supplement_pending_archive"
                 and supp_item["direct_use"] is False and supp_item["sha256"] == hb,
                  "正准备纳入归档的补件 CAND 可回查、内容已核验，但归档前不能直接使用")
    report.check(len(rejected) == 1 and rejected[0]["candidate_id"] == bad["candidate_id"]
                 and rejected[0]["direct_use"] is False,
                  "损坏件在取图回查中以 rejected_corrupt 留痕且不可用")
    report.check(bundle["guard"]["filename_fallback_used"] is False
                 and len(bundle["foreign_same_name_files"]) >= 1,
                  "取图未走同名兜底；FEAT-6621 同名图作为碰撞证据排除",
                  f"foreign={[m['archive_no'] for m in bundle['foreign_same_name_files']]}")
    token = bundle["shared_credential"]["token"]
    case_verify = client.verify(credential=token)
    report.check(case_verify["overall"] is True,
                  "案卷取图返回的共享核验凭据可独立验真")
    actual_bytes = client.raw(actual[0]["reference"])
    report.check(sha256_hex(actual_bytes) == ha,
                  "案卷取图给出的图片 URL 实际字节=FEAT-6620 原件（HTTP 层同样核验）")
    matrix = {m["ref"]: m for m in bundle["usability_matrix"]}
    report.check(matrix["IMG-6620"]["direct_use"] is True
                 and matrix["IMG-6619"]["direct_use"] is False
                 and matrix[supp["candidate_id"]]["direct_use"] is False
                 and matrix[bad["candidate_id"]]["direct_use"] is False,
                  "可用性矩阵结论正确：仅 IMG-6620 可直接使用")

    # 9. 摄影整理归档（共用凭据） ------------------------------------------
    report.step(9, "摄影整理归档与案卷取图共用同一核验凭据")
    arch_primary = client.archive(archive_no="IMG-6620", credential=token,
                                  actor="摄影整理归档")
    report.check(arch_primary["ok"] and arch_primary["action"] == "archive_confirmed"
                 and arch_primary["credential"]["credential_id"] == cid,
                  "IMG-6620 凭案卷取图的同一凭据完成摄影归档")
    arch_supp = client.archive(candidate_id=supp["candidate_id"], actor="摄影整理归档")
    new_no = arch_supp.get("archive", {}).get("archive_no")
    report.check(arch_supp["ok"] and arch_supp["action"] == "supplement_archived"
                 and new_no == "IMG-6623"
                 and arch_supp["archive"]["supplement_of"] == "IMG-6620"
                 and arch_supp["archive"]["expected_sha256"] == hb,
                  f"已核验补件正式归档为新归档号 {new_no}，关联 IMG-6620（不同内容=新图）")
    report.expect_error(lambda: client.archive(candidate_id=bad["candidate_id"]),
                        "损坏文件不能通过摄影归档成为可归档照片",
                        code="candidate_not_verifiable")
    report.expect_error(
        lambda: client.archive(archive_no="IMG-6620", credential="IVC1.tampered.signature"),
        "伪造/篡改凭据被拒", code="bad_credential")
    arch_replay = client.archive(archive_no="IMG-6620", credential=token)
    report.check(arch_replay.get("idempotent") is True, "同一归档号重复归档幂等")

    # 10. 恢复后原件仍能核对 -----------------------------------------------
    report.step(10, "恢复后复核：原件、待修旧件、凭据、台账全部可核对")
    final_check = client.verify(ref="IMG-6620")
    report.check(final_check["overall"] is True
                 and final_check["csv_hash_match"]
                 and final_check["credential_signature_valid"]
                 and final_check["credential_binding_match"],
                  "IMG-6620 全项核验通过（CSV 哈希/图像/凭据签名/遗迹绑定）",
                  json.dumps(final_check.get("failures", []), ensure_ascii=False))
    final_cred = client.verify(credential=arch_primary["credential"]["token"])
    report.check(final_cred["overall"] is True, "归档凭据令牌独立复核通过")
    final_raw = client.raw("IMG-6620")
    report.check(sha256_hex(final_raw) == ha, "恢复后实际取图仍为原遗迹原件 H_A")
    # 待修旧件同样纳入换库核验（保留“待修”业务状态），随后可凭凭据全项核对
    repair_mig = client.migrate("IMG-6619")
    report.check(repair_mig.get("ok") is True and repair_mig["archive"]["migration_status"] == "completed",
                  "待修旧件 IMG-6619 完成内容核验迁移（业务状态仍为待修）")
    repair_check = client.verify(ref="IMG-6619")
    report.check(repair_check["overall"] is True
                 and repair_check["csv_hash_match"]
                 and repair_check["credential_binding_match"],
                  "待修旧件 IMG-6619 仍可核对（哈希/凭据一致，修复队列状态不变）",
                  json.dumps(repair_check.get("failures", []), ensure_ascii=False))
    repair_trace = client.trace("IMG-6619")
    report.check("待修" in (repair_trace["old_csv"]["row"].get("archive_state") or ""),
                  "旧件的待修状态在旧 CSV 行中原样保留")
    report.check(len({ha, hb, hc, hd}) == 4, "四张关键图像内容哈希两两不同，无同名混图")

    # 11. 领用台账终态 -----------------------------------------------------
    report.step(11, "旧引用迁移后的实际领用台账与去重计数")
    usage = client.usage()
    keys = {(k["archive_no"], k["sha256"]) for k in usage["used_image_keys"]}
    report.check(("IMG-6620", ha) in keys and ("IMG-6623", hb) in keys,
                  "已用图去重键包含 IMG-6620 原件与归档补件 IMG-6623",
                  json.dumps(usage["used_image_keys"], ensure_ascii=False))
    report.check(usage["distinct_used_image_count"] == 2,
                  "不同已用图=2（IMG-6620 原件 + IMG-6623 补件）；失败副本/损坏件未计数")
    report.check("IMG-6620" in usage["checkout_archive_numbers"],
                  "旧归档号 IMG-6620 的领用/取图记录可查")
    report.check(set(usage["archived_archive_numbers"]) >= {"IMG-6620", "IMG-6623"},
                  "归档号清单包含 IMG-6620 与补件新号 IMG-6623",
                  str(usage["archived_archive_numbers"]))
    events = client.ledger()["items"]
    event_types = {e["type"] for e in events}
    required_types = {"checkout", "reference_open", "upload_received", "upload_rejected",
                      "migration_failed", "migration_completed", "case_retrieval",
                      "archive_confirmed", "supplement_archived"}
    report.check(required_types.issubset(event_types),
                  "台账覆盖领用/打开/收件/拒收/失败/完成/案卷取图/归档全链路事件",
                  f"missing={sorted(required_types - event_types)}")
    chrono_events = [e for e in events if "编年表" in str(e.get("actor", ""))]
    report.check(bool(chrono_events), "编年表通过旧引用的领用/打开行为在台账中留痕")

    print("\n关键结论：")
    print(f"  - 可直接用于 FEAT-6620 办理的图：IMG-6620（{short(ha)}…，凭据 {cid}）")
    print("  - 待修旧件：IMG-6619（可回查、可核对，不作主图）")
    print("  - 待归档补件：CAND-001 → 已归档 IMG-6623（H_B）")
    print(f"  - 同名异源拦截：FEAT-6621/IMG-6620.png（{short(hc)}…）")
    print(f"  - 损坏文件隔离：{bad['candidate_id']}（{short(hx)}…）")
    print("  - 换库失败→同号续办：凭据与对象复用，已用图计数不重复")
    return report.summary()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="图像换库核验场景端到端验收")
    parser.add_argument("--http", metavar="BASE_URL",
                        help="对运行中的后端走 HTTP 验收，如 http://127.0.0.1:8000")
    parser.add_argument("--home", help="进程内模式使用的运行态目录（默认 backend/runtime/image_vault）")
    args = parser.parse_args(argv)

    report = Report()
    if args.http:
        client: LocalClient | HttpClient = HttpClient(args.http)
    else:
        home = args.home
        if home is None:
            # 默认使用隔离临时目录，避免验收脚本改写正在使用的运行态；
            # 如需查看落盘台账，可显式传 --home backend/runtime/image_vault。
            home = tempfile.mkdtemp(prefix="image-vault-verify-")
            print(f"进程内验收使用隔离运行态：{home}")
        client = LocalClient(home)
    try:
        return run_scenario(client, report)
    except Exception as exc:  # noqa: BLE001
        print(f"\nVERIFICATION_RESULT: ERROR 脚本异常：{type(exc).__name__}: {exc}")
        import traceback
        traceback.print_exc()
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
