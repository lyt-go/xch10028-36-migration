"""图像换库核验领域服务。

核心不变量（对应演练要求）：

1. 旧 CSV 与其中的绝对路径字段只读保留；迁移记录通过 ``legacy_abs_path``
   继续引用它，绝不改写旧 CSV。
2. 任何取图都以「归档号 + 遗迹绑定 + 内容 SHA-256 + 核验凭据」定位，
   文件名只作为碰撞线索；同名文件永远不会被兜底成目标图。
3. 未通过图像/哈希核验的文件进入隔离区，不能成为可归档照片。
4. 换库失败后用同一归档号续办：内容寻址对象与确定性凭据 ID 复用，
   已核副本、未核新件都不会被计成另一张已用图。
5. 遗迹案卷取图与摄影整理归档走同一个 :class:`ImageVaultService`
   的凭据签发/验签与解析规则。
"""
from __future__ import annotations

import json
import shutil
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from app.image_vault import bootstrap as bs
from app.image_vault.credentials import (
    CredentialError,
    check_binding,
    credential_id_for,
    issue_token,
    verify_token,
)
from app.image_vault.pngkit import sha256_hex, validate_png

SCHEMA = "image-vault-state/1"


class VaultError(Exception):
    """领域可预期错误；``status`` 同时作为 HTTP 状态码。"""

    def __init__(self, code: str, message: str, status: int = 409, **extra: Any):
        super().__init__(message)
        self.code = code
        self.status = status
        self.extra = extra


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _feature_name(feature_code: str) -> str:
    for feat in bs.FEATURES:
        if feat["feature_code"] == feature_code:
            return feat["feature_name"]
    return feature_code


class ImageVaultService:
    def __init__(
        self,
        home: Path | str | None = None,
        fixtures: Path | str | None = None,
        secret: str | None = None,
    ):
        self.fixtures = Path(fixtures) if fixtures else bs.fixture_root()
        self.home = Path(home) if home else bs.vault_home()
        self.secret = secret or "image-vault-switch-demo-secret-6620"
        self._lock = threading.RLock()
        bs.ensure_fixtures(self.fixtures)
        self.home.mkdir(parents=True, exist_ok=True)
        for dirname in ("objects", "inbox", "quarantine"):
            (self.home / dirname).mkdir(parents=True, exist_ok=True)
        self.state_path = self.home / "state.json"
        if self.state_path.exists():
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        else:
            self.state = self._fresh_state()
            self._save()

    # ------------------------------------------------------------------ 状态

    def _fresh_state(self) -> dict[str, Any]:
        rows, _csv_text, csv_sha = bs.read_legacy_csv(self.fixtures)
        archives: dict[str, dict[str, Any]] = {}
        for row in rows:
            archives[row["archive_no"]] = {
                "archive_no": row["archive_no"],
                "feature_code": row["feature_code"],
                "feature_name": row.get("feature_name", _feature_name(row["feature_code"])),
                "file_name": row["file_name"],
                "legacy_abs_path": row.get("abs_path"),
                "legacy_csv": dict(row),
                "expected_sha256": row["sha256"],
                "migration_status": "legacy_only",  # legacy_only | failed | completed
                "active_ref": None,
                "credential_id": None,
                "migrated_sha256": None,
                "object_rel": None,
                "attempts": [],
                "archived": False,
                "archived_at": None,
                "supplement_of": None,
                "candidate_ids": [],
                "created_via": "legacy_csv",
            }
        primary_sha = archives["IMG-6620"]["expected_sha256"]
        return {
            "schema": SCHEMA,
            "created_at": _now_iso(),
            "legacy_csv_sha256": csv_sha,
            "archives": archives,
            "candidates": [],
            "credentials": {},
            "ledger": [
                {
                    "seq": 1,
                    "ts": "2026-12-04T08:30:00+08:00",
                    "type": "checkout",
                    "archive_no": "IMG-6620",
                    "feature_code": "FEAT-6620",
                    "ref": "legacy:///ws-archaeo-01/old_photo_library/FEAT-6620/IMG-6620.png",
                    "credential_id": None,
                    "sha256": primary_sha,
                    "actor": "编年表（年表编制台）",
                    "channel": "chronology_table",
                    "detail": "编年表编排 FEAT-6620 年表，已领用旧库扫描 IMG-6620（旧绝对路径引用）",
                    "idempotency_key": "checkout:chronology:IMG-6620:legacy",
                }
            ],
            "seq": 1,
            "candidate_seq": 0,
            "next_archive_num": 6623,
        }

    def _save(self) -> None:
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    def reset(self) -> dict[str, Any]:
        """清空运行态并重建初始台账（夹具与旧 CSV 不动）。"""
        with self._lock:
            if self.home.exists():
                shutil.rmtree(self.home)
            self.home.mkdir(parents=True, exist_ok=True)
            for dirname in ("objects", "inbox", "quarantine"):
                (self.home / dirname).mkdir(parents=True, exist_ok=True)
            self.state = self._fresh_state()
            self._save()
            return self.snapshot()

    def _event(self, event_type: str, **fields: Any) -> dict[str, Any]:
        self.state["seq"] += 1
        event: dict[str, Any] = {
            "seq": self.state["seq"],
            "ts": _now_iso(),
            "type": event_type,
        }
        event.update({k: v for k, v in fields.items() if v is not None})
        self.state["ledger"].append(event)
        return event

    # ------------------------------------------------------------- 只读数据

    def legacy_csv(self) -> dict[str, Any]:
        rows, text, digest = bs.read_legacy_csv(self.fixtures)
        return {
            "path": str(self.fixtures / "legacy_csv" / bs.LEGACY_CSV_NAME),
            "sha256": digest,
            "fields": list(rows[0].keys()) if rows else [],
            "rows": rows,
            "raw_text": text,
            "note": "旧 CSV 原样保留；abs_path 为旧工作站绝对路径字段，迁移只增引用不改写",
        }

    def new_library_index(self) -> dict[str, Any]:
        rows = bs.read_new_index(self.fixtures)
        path = self.fixtures / "new_library" / bs.NEW_INDEX_NAME
        return {"path": str(path), "rows": rows}

    def features(self) -> list[dict[str, str]]:
        return list(bs.FEATURES)

    def list_archives(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._archive_view(ar) for ar in self.state["archives"].values()]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            usage = self.usage_summary_locked()
            status_counts = Counter(ar["migration_status"] for ar in self.state["archives"].values())
            candidate_counts = Counter(c["status"] for c in self.state["candidates"])
            return {
                "ok": True,
                "home": str(self.home),
                "fixtures": str(self.fixtures),
                "legacy_csv_sha256": self.state["legacy_csv_sha256"],
                "features": bs.FEATURES,
                "archives": [self._archive_view(ar) for ar in self.state["archives"].values()],
                "candidates": list(self.state["candidates"]),
                "ledger_tail": list(self.state["ledger"][-12:]),
                "migration_status_counts": dict(status_counts),
                "candidate_status_counts": dict(candidate_counts),
                "usage": usage,
            }

    def ledger(self, archive_no: str | None = None, limit: int = 200) -> dict[str, Any]:
        with self._lock:
            events = self.state["ledger"]
            if archive_no:
                events = [e for e in events if e.get("archive_no") == archive_no]
            return {"items": list(events[-limit:]), "total": len(events)}

    # ------------------------------------------------------------- 引用解析

    @staticmethod
    def parse_ref(ref: str) -> dict[str, str]:
        """把各种旧/新引用形式归一成定位描述。"""
        s = (ref or "").strip()
        if s.startswith("IVC1."):
            return {"kind": "credential_token", "token": s}
        if s.startswith("credential:"):
            return {"kind": "credential_id", "credential_id": s[len("credential:"):]}
        if s.startswith("vault://"):
            rest = s[len("vault://"):]
            head = rest.split("?", 1)[0]
            token_part = head.split("/")[-1]
            archive_no = token_part.split("@", 1)[0]
            return {"kind": "vault_ref", "archive_no": archive_no, "raw": s}
        if s.startswith("archive:"):
            return {"kind": "archive", "archive_no": s[len("archive:"):]}
        if s.startswith("csv:"):
            return {"kind": "csv_row", "archive_no": s[len("csv:"):]}
        if s.startswith("legacy-path:"):
            return {"kind": "legacy_path", "path": s[len("legacy-path:"):]}
        if s.startswith("legacy://"):
            return {"kind": "legacy_path", "path": s[len("legacy://"):]}
        if s.startswith("/") or "/" in s:
            return {"kind": "legacy_path", "path": s}
        return {"kind": "bare", "archive_no": s}

    def _stored_token(self, credential_id: str | None) -> str | None:
        if not credential_id:
            return None
        cred = self.state["credentials"].get(credential_id)
        return cred["token"] if cred else None

    def _locate(
        self, parsed: dict[str, str]
    ) -> tuple[dict[str, Any], dict[str, Any] | None, str | None]:
        """返回 (归档记录, 凭据载荷, 凭据令牌)。绝不按文件名猜测。"""
        kind = parsed["kind"]
        archives = self.state["archives"]

        if kind == "credential_token":
            try:
                payload = verify_token(self.secret, parsed["token"])
            except CredentialError as exc:
                raise VaultError("bad_credential", str(exc), 401) from exc
            ar = archives.get(payload.get("archive_no", ""))
            if ar is None:
                raise VaultError("archive_not_found",
                                 f"凭据绑定的归档号不存在：{payload.get('archive_no')}", 404)
            cred = self.state["credentials"].get(payload.get("cid", ""))
            return ar, payload, cred["token"] if cred else parsed["token"]

        if kind == "credential_id":
            cid = parsed["credential_id"]
            cred = self.state["credentials"].get(cid)
            if cred is None:
                raise VaultError("credential_not_found", f"核验凭据不存在：{cid}", 404)
            ar = archives.get(cred["payload"]["archive_no"])
            if ar is None:
                raise VaultError("archive_not_found", "凭据绑定的归档号不存在", 404)
            return ar, cred["payload"], cred["token"]

        if kind == "legacy_path":
            path = parsed["path"]
            for ar in archives.values():
                if ar.get("legacy_abs_path") == path:
                    return ar, None, self._stored_token(ar.get("credential_id"))
            norm = path.lstrip("/")
            key_parts = [p for p in norm.split("/") if p]
            # 用末两段（遗迹目录/文件名）做跨工作站后缀匹配；
            # 只给文件名时会命中多个同名归档 -> 歧义报错，而不是兜底。
            suffix_keys: list[str] = []
            if len(key_parts) >= 2:
                suffix_keys.append("/".join(key_parts[-2:]))
            suffix_keys.append(norm)
            matches: list[dict[str, Any]] = []
            for ar in archives.values():
                legacy = (ar.get("legacy_abs_path") or "").lstrip("/")
                if legacy and any(legacy.endswith(key) for key in suffix_keys):
                    matches.append(ar)
            if len(matches) == 1:
                return matches[0], None, self._stored_token(matches[0].get("credential_id"))
            if len(matches) > 1:
                raise VaultError(
                    "ambiguous_reference",
                    f"引用路径 {path} 命中 {len(matches)} 个归档（存在同名文件），"
                    "必须使用归档号或核验凭据定位，禁止按文件名兜底",
                    409,
                    candidates=[
                        {"archive_no": m["archive_no"], "feature_code": m["feature_code"],
                         "legacy_abs_path": m["legacy_abs_path"], "sha256": m["expected_sha256"]}
                        for m in matches
                    ],
                )
            raise VaultError("reference_not_found", f"旧路径在归档 CSV 中查无记录：{path}", 404)

        archive_no = parsed.get("archive_no", "")
        ar = archives.get(archive_no)
        if ar is None:
            if "." in archive_no:
                # 把文件名当归档号：绝不做同名兜底，直接给出碰撞证据
                hits = self.same_name_matches(archive_no)
                raise VaultError(
                    "filename_fallback_refused",
                    f"不能按文件名「{archive_no}」兜底领图；请使用归档号（如 IMG-6620）、"
                    "旧 CSV 绝对路径或图像换库核验凭据定位",
                    409, same_name_matches=hits)
            raise VaultError("archive_not_found", f"归档号不存在：{archive_no}", 404)
        return ar, None, self._stored_token(ar.get("credential_id"))

    def _legacy_bundle_path(self, ar: dict[str, Any]) -> Path:
        """把旧工作站绝对路径映射到导入的旧库束字节（按库目录标记/末两段）。"""
        legacy = ar.get("legacy_abs_path") or ""
        parts = [p for p in Path(legacy).parts if p not in ("/",)]
        markers = {"old_photo_library", "old_library", "photo_library", "archive_library"}
        for marker in markers:
            if marker in parts:
                idx = parts.index(marker)
                rel = Path(*parts[idx + 1:])
                candidate = self.fixtures / "old_library" / rel
                if candidate.exists():
                    return candidate
        if len(parts) >= 2:
            return self.fixtures / "old_library" / Path(*parts[-2:])
        return self.fixtures / "old_library" / ar["file_name"]

    def _load_verified_bytes(
        self, ar: dict[str, Any]
    ) -> tuple[bytes, dict[str, Any]]:
        """取归档当前应得的字节并做哈希+图像解码核验。"""
        if ar.get("migration_status") == "completed" and ar.get("object_rel"):
            obj = self.home / ar["object_rel"]
            if not obj.exists():
                raise VaultError("object_missing",
                                 f"内容寻址对象丢失：{ar['object_rel']}", 409)
            data = obj.read_bytes()
            digest = sha256_hex(data)
            if digest != ar["expected_sha256"]:
                raise VaultError(
                    "content_verification_failed",
                    f"新库对象 {ar['archive_no']} 哈希与旧 CSV 基准不一致，拒绝出图",
                    409, expected=ar["expected_sha256"], actual=digest)
            info = validate_png(data)
            if not info["ok"]:
                raise VaultError("image_corrupt",
                                 f"新库对象 {ar['archive_no']} 图像解码失败：{info['error']}", 409)
            return data, {"source": "vault_object", "path": str(obj),
                           "sha256": digest, "image": info, "content_verified": True}

        src = self._legacy_bundle_path(ar)
        if not src.exists():
            raise VaultError("legacy_source_missing",
                             f"旧库字节束中找不到 {ar['archive_no']}：{src}", 409)
        data = src.read_bytes()
        digest = sha256_hex(data)
        if digest != ar["expected_sha256"]:
            raise VaultError(
                "content_verification_failed",
                f"旧库字节 {ar['archive_no']} 哈希与旧 CSV 记录不一致（原件可能损坏）",
                409, expected=ar["expected_sha256"], actual=digest)
        info = validate_png(data)
        if not info["ok"]:
            raise VaultError("image_corrupt",
                             f"旧库扫描 {ar['archive_no']} 无法解码：{info['error']}", 409)
        return data, {"source": "legacy_bundle", "path": str(src),
                      "sha256": digest, "image": info, "content_verified": True}

    def _credential_for(
        self, ar: dict[str, Any], *, create: bool = True
    ) -> dict[str, Any] | None:
        cid = credential_id_for(ar["archive_no"], ar["expected_sha256"])
        existing = self.state["credentials"].get(cid)
        if existing is not None:
            ar["credential_id"] = cid
            return existing
        if not create:
            return None
        payload = {
            "v": 1,
            "iss": "image-vault-switch-verifier",
            "cid": cid,
            "archive_no": ar["archive_no"],
            "feature_code": ar["feature_code"],
            "sha256": ar["expected_sha256"],
            "legacy_path": ar.get("legacy_abs_path"),
            "csv_sha256": self.state.get("legacy_csv_sha256"),
            "ref": ar.get("active_ref")
            or (f"legacy://{ar['legacy_abs_path']}" if ar.get("legacy_abs_path")
                else f"vault://img/{ar['archive_no']}@1"),
            "iat": int(time.time()),
        }
        token = issue_token(self.secret, payload)
        cred = {"credential_id": cid, "token": token, "payload": payload,
                "created_at": _now_iso()}
        self.state["credentials"][cid] = cred
        ar["credential_id"] = cid
        return cred

    def _resolved_view(
        self,
        ar: dict[str, Any],
        meta: dict[str, Any],
        credential_token: str | None = None,
    ) -> dict[str, Any]:
        if ar.get("active_ref"):
            reference = ar["active_ref"]
            kind = "vault_content_reference"
        elif ar.get("legacy_abs_path"):
            reference = f"legacy://{ar['legacy_abs_path']}"
            kind = "legacy_absolute_path"
        else:
            reference = f"vault://img/{ar['archive_no']}@1"
            kind = "vault_content_reference"
        cid = ar.get("credential_id") or credential_id_for(
            ar["archive_no"], ar["expected_sha256"])
        return {
            "ok": True,
            "archive_no": ar["archive_no"],
            "feature_code": ar["feature_code"],
            "feature_name": ar.get("feature_name"),
            "file_name": ar["file_name"],
            "reference": reference,
            "reference_kind": kind,
            "legacy_abs_path": ar.get("legacy_abs_path"),
            "csv_row": ar.get("legacy_csv"),
            "migration_status": ar["migration_status"],
            "credential_id": cid if cid in self.state["credentials"] else ar.get("credential_id"),
            "credential_token": credential_token or self._stored_token(ar.get("credential_id")),
            "sha256": meta["sha256"],
            "bytes": None,  # 由 read_raw 路径补充；resolve 时调用方知道长度
            "image": {
                "kind": meta["image"]["kind"],
                "width": meta["image"]["width"],
                "height": meta["image"]["height"],
            },
            "content_verified": True,
            "verification": {
                "hash_match": meta["sha256"] == ar["expected_sha256"],
                "image_decodable": True,
                "source": meta["source"],
            },
            "image_url": f"/api/image-vault/raw?ref={quote(reference, safe='')}",
            "usable": True,
        }

    def resolve(
        self,
        ref: str,
        *,
        feature_code: str | None = None,
        actor: str | None = None,
        record_open: bool = False,
    ) -> dict[str, Any]:
        """用旧引用/归档号/凭据解析当前可核验照片。"""
        with self._lock:
            parsed = self.parse_ref(ref)
            ar, _payload, token = self._locate(parsed)
            if feature_code and ar["feature_code"] != feature_code:
                raise VaultError(
                    "feature_binding_mismatch",
                    f"引用属于遗迹 {ar['feature_code']}（{ar['archive_no']}），"
                    f"不能当作 {feature_code} 的照片领取",
                    422,
                    expected_feature=feature_code,
                    actual_feature=ar["feature_code"],
                    archive_no=ar["archive_no"],
                )
            data, meta = self._load_verified_bytes(ar)
            view = self._resolved_view(ar, meta, token)
            view["bytes"] = len(data)
            view["queried_ref"] = ref
            if actor:
                self._event(
                    "reference_open",
                    archive_no=ar["archive_no"],
                    feature_code=ar["feature_code"],
                    ref=view["reference"],
                    credential_id=ar.get("credential_id"),
                    sha256=meta["sha256"],
                    actor=actor,
                    channel="reference_resolve",
                    detail=f"使用引用「{ref}」打开照片，内容哈希核验通过",
                )
                self._save()
            return view

    def read_raw(self, ref: str) -> tuple[bytes, str, dict[str, Any]]:
        with self._lock:
            parsed = self.parse_ref(ref)
            ar, _payload, _token = self._locate(parsed)
            data, meta = self._load_verified_bytes(ar)
            return data, "image/png", {
                "archive_no": ar["archive_no"],
                "feature_code": ar["feature_code"],
                "sha256": meta["sha256"],
                "content_verified": True,
                "media_type": "image/png",
            }

    def read_candidate_raw(self, candidate_id: str) -> tuple[bytes, str, dict[str, Any]]:
        with self._lock:
            cand = self._get_candidate(candidate_id)
            if not cand.get("content_verified") or cand["status"].startswith("rejected"):
                raise VaultError("candidate_not_verifiable",
                                 f"候选文件 {candidate_id} 未通过核验，不能取图", 409)
            path = self.home / cand["storage_rel"]
            if not path.exists():
                raise VaultError("candidate_missing", "候选文件字节不存在", 404)
            data = path.read_bytes()
            if sha256_hex(data) != cand["sha256"]:
                raise VaultError("content_verification_failed", "候选文件哈希变化", 409)
            return data, "image/png", {
                "candidate_id": candidate_id,
                "archive_no": cand.get("claimed_archive_no"),
                "feature_code": cand["feature_code"],
                "sha256": cand["sha256"],
                "content_verified": True,
            }

    # ------------------------------------------------------------- 同名线索

    def same_name_matches(self, file_name: str) -> list[dict[str, Any]]:
        hits: list[dict[str, Any]] = []
        for ar in self.state["archives"].values():
            if ar["file_name"] == file_name:
                hits.append({
                    "source": "legacy_csv",
                    "archive_no": ar["archive_no"],
                    "feature_code": ar["feature_code"],
                    "file_name": ar["file_name"],
                    "sha256": ar["expected_sha256"],
                    "location": ar.get("legacy_abs_path"),
                    "migration_status": ar["migration_status"],
                })
        for idx in bs.read_new_index(self.fixtures):
            if idx["file_name"] == file_name:
                hits.append({
                    "source": "new_library_index",
                    "archive_no": idx["archive_no"],
                    "feature_code": idx["feature_code"],
                    "file_name": idx["file_name"],
                    "sha256": idx["sha256"],
                    "location": f"new_library/{idx['new_rel_path']}",
                })
        for cand in self.state["candidates"]:
            if cand["file_name"] == file_name:
                hits.append({
                    "source": "intake",
                    "candidate_id": cand["candidate_id"],
                    "archive_no": cand.get("claimed_archive_no"),
                    "feature_code": cand["feature_code"],
                    "file_name": cand["file_name"],
                    "sha256": cand.get("sha256"),
                    "status": cand["status"],
                    "location": cand.get("storage_rel"),
                })
        return hits

    def by_file_name(self, file_name: str) -> dict[str, Any]:
        return {
            "file_name": file_name,
            "matches": self.same_name_matches(file_name),
            "resolution_rule": (
                "文件名仅用于碰撞提示；取图必须按归档号/凭据定位并核对遗迹绑定与 SHA-256，"
                "同名多命中时拒绝兜底"
            ),
        }

    # ------------------------------------------------------------- 收件核验

    def _get_candidate(self, candidate_id: str) -> dict[str, Any]:
        for cand in self.state["candidates"]:
            if cand["candidate_id"] == candidate_id:
                return cand
        raise VaultError("candidate_not_found", f"补件候选不存在：{candidate_id}", 404)

    def receive_candidate(
        self,
        *,
        file_name: str,
        feature_code: str,
        data: bytes | bytearray,
        archive_no: str | None = None,
        source: str = "field_intake",
        actor: str = "外业补报",
        kind: str = "supplement",
    ) -> dict[str, Any]:
        safe_name = Path(file_name or "").name
        if not safe_name or safe_name in (".", "..") or "\x00" in safe_name:
            raise VaultError("bad_file_name", f"非法文件名：{file_name!r}", 400)
        if feature_code not in {f["feature_code"] for f in bs.FEATURES}:
            raise VaultError("unknown_feature", f"未知遗迹编号：{feature_code}", 400)
        data = bytes(data)
        if not data:
            raise VaultError("empty_file", "上传文件为空", 400)

        with self._lock:
            self.state["candidate_seq"] += 1
            cid = f"CAND-{self.state['candidate_seq']:03d}"
            digest = sha256_hex(data)
            info = validate_png(data)
            claimed_ar = self.state["archives"].get(archive_no) if archive_no else None

            candidate: dict[str, Any] = {
                "candidate_id": cid,
                "file_name": safe_name,
                "feature_code": feature_code,
                "feature_name": _feature_name(feature_code),
                "claimed_archive_no": archive_no,
                "source": source,
                "kind": kind,
                "actor": actor,
                "received_at": _now_iso(),
                "sha256": digest,
                "bytes": len(data),
                "image": {k: info[k] for k in ("kind", "width", "height", "error")},
                "content_verified": info["ok"],
                "status": "received",
                "archivable": False,
                "reason": None,
                "storage_rel": None,
                "name_collisions": [],
                "archived_archive_no": None,
            }

            collisions = [
                m for m in self.same_name_matches(safe_name)
                if not (m.get("source") == "intake" and m.get("candidate_id") == cid)
            ]
            candidate["name_collisions"] = collisions

            if not info["ok"]:
                target = self.home / "quarantine" / f"{cid}__{safe_name}"
                target.write_bytes(data)
                candidate["storage_rel"] = str(target.relative_to(self.home))
                candidate["status"] = "rejected_corrupt"
                candidate["reason"] = info["error"]
                self.state["candidates"].append(candidate)
                self._event(
                    "upload_rejected",
                    archive_no=archive_no, feature_code=feature_code,
                    sha256=digest, actor=actor, channel=source,
                    detail=f"同名文件 {safe_name} 未通过图像核验（{info['error']}），已隔离，不得归档",
                    candidate_id=cid,
                )
                self._save()
                return candidate

            target = self.home / "inbox" / f"{cid}__{safe_name}"
            target.write_bytes(data)
            candidate["storage_rel"] = str(target.relative_to(self.home))
            candidate["image_url"] = f"/api/image-vault/candidates/{cid}/raw"

            # 与已核对象/归档基准比对：同一内容的重复副本不算新图。
            duplicate_archive = next(
                (ar for ar in self.state["archives"].values()
                 if ar["expected_sha256"] == digest
                 or ar.get("migrated_sha256") == digest),
                None,
            )
            if claimed_ar is not None and claimed_ar["feature_code"] != feature_code:
                candidate["status"] = "rejected_feature_mismatch"
                candidate["reason"] = (
                    f"申报归属 {feature_code} 与归档号 {archive_no} 绑定的 "
                    f"{claimed_ar['feature_code']} 不一致")
            elif duplicate_archive is not None:
                candidate["status"] = "duplicate_verified_copy"
                candidate["reason"] = (
                    f"内容与已核归档 {duplicate_archive['archive_no']} 完全相同"
                    "（同一已核副本的重复补传，不另计一张图）")
            else:
                candidate["status"] = "verified_candidate"
                candidate["archivable"] = True
                candidate["reason"] = "内容哈希与图像解码通过，等待归档决定；不会自动顶替主照片"

            if claimed_ar is not None:
                claimed_ar["candidate_ids"].append(cid)
            self.state["candidates"].append(candidate)
            self._event(
                "upload_received",
                archive_no=archive_no, feature_code=feature_code,
                sha256=digest, actor=actor, channel=source,
                detail=(f"收到补件 {safe_name}（{len(data)} 字节），核验状态={candidate['status']}"),
                candidate_id=cid,
            )
            self._save()
            return candidate

    def scenario_report_supplement(self) -> dict[str, Any]:
        """演练动作：把夹具里的外业补报同名图作为上传收件。"""
        bundle = bs.ensure_fixtures(self.fixtures)
        assert bundle.supplement_path is not None
        return self.receive_candidate(
            file_name=bs.SUPPLEMENT_SPEC["file_name"],
            feature_code=bs.SUPPLEMENT_SPEC["feature_code"],
            data=bundle.supplement_path.read_bytes(),
            archive_no=bs.SUPPLEMENT_SPEC["reported_archive_no"],
            source="field_report_during_switch",
            actor=bs.SUPPLEMENT_SPEC["reporter"],
            kind="field_supplement",
        )

    def scenario_inject_corrupt(self) -> dict[str, Any]:
        """演练动作：用截断的 PNG 字节模拟一个损坏的同名文件。"""
        bundle = bs.ensure_fixtures(self.fixtures)
        assert bundle.supplement_path is not None
        original = bundle.supplement_path.read_bytes()
        corrupt = original[: int(len(original) * 0.37)]  # 截断 IDAT/IEND
        return self.receive_candidate(
            file_name="IMG-6620.png",
            feature_code="FEAT-6620",
            data=corrupt,
            archive_no="IMG-6620",
            source="fault_injection",
            actor="演练脚本（损坏文件模拟）",
            kind="corrupt_simulation",
        )

    # ------------------------------------------------------------- 迁移

    def _get_archive(self, archive_no: str) -> dict[str, Any]:
        ar = self.state["archives"].get(archive_no)
        if ar is None:
            raise VaultError("archive_not_found", f"归档号不存在：{archive_no}", 404)
        return ar

    def migrate(
        self,
        archive_no: str,
        *,
        simulate_failure: bool = False,
        actor: str = "迁移操作员",
    ) -> dict[str, Any]:
        """迁移单个归档号。失败可注入；重复/续办天然幂等。"""
        with self._lock:
            ar = self._get_archive(archive_no)
            if ar["migration_status"] == "completed" and ar.get("object_rel"):
                cred = self._credential_for(ar, create=True)
                self._event(
                    "migration_replay",
                    archive_no=archive_no, feature_code=ar["feature_code"],
                    ref=ar["active_ref"], credential_id=ar.get("credential_id"),
                    sha256=ar["expected_sha256"], actor=actor, channel="migration",
                    detail="同一归档号已完成迁移：复用同一内容对象与核验凭据，不新增已用图",
                )
                self._save()
                return {
                    "ok": True, "idempotent": True, "status": "completed",
                    "archive": self._archive_view(ar),
                    "credential": cred,
                    "message": "该归档号已完成换库核验，引用与凭据按同一归档号复用",
                }

            run_no = len(ar["attempts"]) + 1
            run: dict[str, Any] = {"run": run_no, "started_at": _now_iso(),
                                   "stages": [], "outcome": "running"}

            def stage(name: str, ok: bool, **extra: Any) -> None:
                record = {"stage": name, "ok": ok, "ts": _now_iso()}
                record.update(extra)
                run["stages"].append(record)

            # 阶段 1：定位旧库字节并核对 CSV 哈希
            src = self._legacy_bundle_path(ar)
            if not src.exists():
                run["outcome"] = "failed"
                run["error"] = "legacy_source_missing"
                stage("locate_legacy_bytes", False, error=f"缺少 {src}")
                ar["attempts"].append(run)
                ar["migration_status"] = "failed"
                self._event("migration_failed", archive_no=archive_no,
                            feature_code=ar["feature_code"], actor=actor,
                            detail=f"第 {run_no} 次迁移失败：旧库字节缺失")
                self._save()
                raise VaultError("legacy_source_missing", f"旧库字节缺失：{src}", 409)

            data = src.read_bytes()
            digest = sha256_hex(data)
            stage("hash_csv_manifest", digest=digest, expected=ar["expected_sha256"],
                  ok=digest == ar["expected_sha256"])
            if digest != ar["expected_sha256"]:
                run["outcome"] = "failed"
                run["error"] = "hash_mismatch"
                ar["attempts"].append(run)
                ar["migration_status"] = "failed"
                self._save()
                raise VaultError("content_verification_failed",
                                 f"{archive_no} 旧库哈希与 CSV 不符，迁移中止", 409)
            info = validate_png(data)
            stage("decode_image", ok=info["ok"], image=info)
            if not info["ok"]:
                run["outcome"] = "failed"
                run["error"] = "image_corrupt"
                ar["attempts"].append(run)
                ar["migration_status"] = "failed"
                self._save()
                raise VaultError("image_corrupt",
                                 f"{archive_no} 旧扫描无法解码：{info['error']}", 409)

            # 阶段 2：写入内容寻址对象库（同一哈希天然去重，已核副本不重复）
            suffix = Path(ar["file_name"]).suffix.lower() or ".png"
            if suffix not in (".png", ".jpg", ".jpeg"):
                suffix = ".png"
            obj_rel = Path("objects") / digest[:2] / f"{digest}{suffix}"
            obj = self.home / obj_rel
            if not obj.exists():
                obj.parent.mkdir(parents=True, exist_ok=True)
                obj.write_bytes(data)
            if sha256_hex(obj.read_bytes()) != digest:
                run["outcome"] = "failed"
                run["error"] = "object_write_failed"
                stage("content_addressed_store", False, error="对象写后哈希不一致")
                ar["attempts"].append(run)
                ar["migration_status"] = "failed"
                self._save()
                raise VaultError("object_write_failed", "内容对象写入校验失败", 500)
            ar["migrated_sha256"] = digest
            ar["object_rel"] = str(obj_rel)
            stage("content_addressed_store", True, object_rel=str(obj_rel), reused=obj.exists())

            # 阶段 3：签发/复用确定性核验凭据（失败也保留，代表已核副本凭据）
            cred = self._credential_for(ar, create=True)
            stage("issue_credential", True, credential_id=ar["credential_id"])

            # 阶段 4：切换激活新引用
            if simulate_failure:
                stage("activate_switch", False,
                      error="simulated_switch_failure",
                      detail="演练注入：新库引用切换门禁中断（换库失败）")
                run["outcome"] = "failed"
                run["error"] = "simulated_switch_failure"
                run["finished_at"] = _now_iso()
                ar["attempts"].append(run)
                ar["migration_status"] = "failed"
                self._event(
                    "migration_failed", archive_no=archive_no,
                    feature_code=ar["feature_code"], ref=None,
                    credential_id=ar.get("credential_id"), sha256=digest,
                    actor=actor, channel="migration",
                    detail=(f"第 {run_no} 次换库在激活阶段失败；已核对象 {digest[:12]} "
                            f"与凭据 {ar.get('credential_id')} 保留，可用同一归档号续办"),
                )
                self._save()
                return {
                    "ok": False, "status": "failed", "run": run_no,
                    "attempt": run, "archive": self._archive_view(ar),
                    "credential": cred,
                    "message": "换库失败（演练注入）：已核副本与凭据已保留，同一归档号可续办",
                }

            ar["active_ref"] = f"vault://img/{archive_no}@1"
            run["outcome"] = "completed"
            run["finished_at"] = _now_iso()
            stage("activate_switch", True, active_ref=ar["active_ref"])
            ar["attempts"].append(run)
            ar["migration_status"] = "completed"
            self._event(
                "migration_completed", archive_no=archive_no,
                feature_code=ar["feature_code"], ref=ar["active_ref"],
                credential_id=ar.get("credential_id"), sha256=digest,
                actor=actor, channel="migration",
                detail=f"第 {run_no} 次迁移完成：旧绝对路径引用升级为内容核验引用 {ar['active_ref']}",
            )
            self._save()
            return {
                "ok": True, "idempotent": False, "status": "completed", "run": run_no,
                "attempt": run, "archive": self._archive_view(ar),
                "credential": cred,
                "message": f"{archive_no} 换库核验完成，旧 CSV 路径字段继续保留",
            }

    def resume(self, archive_no: str, *, actor: str = "迁移操作员") -> dict[str, Any]:
        """换库失败后用同一归档号续办（不带故障注入）。"""
        return self.migrate(archive_no, simulate_failure=False, actor=actor)

    def migrate_all(self, *, simulate_failure_archive: str | None = None) -> dict[str, Any]:
        results = []
        with self._lock:
            archive_nos = list(self.state["archives"].keys())
        for no in archive_nos:
            try:
                results.append(self.migrate(
                    no, simulate_failure=(no == simulate_failure_archive)))
            except VaultError as exc:
                results.append({"ok": False, "status": "error", "archive_no": no,
                                "code": exc.code, "message": str(exc)})
        return {"ok": all(r.get("ok") for r in results), "results": results}

    # ------------------------------------------------------------- 案卷取图

    def _archive_item(
        self, ar: dict[str, Any], *, category: str, label: str,
        direct_use: bool, use_reason: str | None = None,
    ) -> dict[str, Any]:
        item: dict[str, Any] = {
            "category": category,
            "label": label,
            "archive_no": ar["archive_no"],
            "feature_code": ar["feature_code"],
            "file_name": ar["file_name"],
            "legacy_abs_path": ar.get("legacy_abs_path"),
            "migration_status": ar["migration_status"],
            "credential_id": ar.get("credential_id"),
            "archived": ar["archived"],
            "supplement_of": ar.get("supplement_of"),
            "direct_use": direct_use,
            "use_reason": use_reason,
        }
        try:
            data, meta = self._load_verified_bytes(ar)
            view = self._resolved_view(ar, meta)
            item.update({
                "content_verified": True,
                "sha256": meta["sha256"],
                "bytes": len(data),
                "image": view["image"],
                "reference": view["reference"],
                "image_url": view["image_url"],
                "verification_source": meta["source"],
            })
        except VaultError as exc:
            item.update({"content_verified": False, "verification_error": str(exc),
                         "direct_use": False, "use_reason": f"核验未通过：{exc}"})
        return item

    def case_retrieval(
        self, feature_code: str, *, requester: str = "遗迹案卷",
    ) -> dict[str, Any]:
        """遗迹案卷取图请求：一次回查实际照片、待修旧件、待归档补件与异常件。"""
        with self._lock:
            if feature_code not in {f["feature_code"] for f in bs.FEATURES}:
                raise VaultError("unknown_feature", f"未知遗迹编号：{feature_code}", 404)
            feature = next(f for f in bs.FEATURES if f["feature_code"] == feature_code)

            actual_photos: list[dict[str, Any]] = []
            repair_pending: list[dict[str, Any]] = []
            other_case_photos: list[dict[str, Any]] = []
            primary_ar: dict[str, Any] | None = None

            for ar in sorted(
                (a for a in self.state["archives"].values()
                 if a["feature_code"] == feature_code),
                key=lambda a: a["archive_no"],
            ):
                role = (ar.get("legacy_csv") or {}).get("case_role", "normal")
                state_hint = (ar.get("legacy_csv") or {}).get("archive_state", "")
                if role == "chronology_primary":
                    primary_ar = ar
                    item = self._archive_item(
                        ar, category="actual_photo",
                        label="案卷实际照片（编年表基准扫描）",
                        direct_use=True,
                        use_reason="归档号、遗迹绑定与内容哈希全部核验通过，可直接用于遗迹办理")
                    actual_photos.append(item)
                elif role == "repair_pending" or "待修" in state_hint:
                    item = self._archive_item(
                        ar, category="repair_pending_old",
                        label="待修旧件（修复队列可回查）",
                        direct_use=False,
                        use_reason=state_hint or "旧件待修复，仅供案卷比对，不作当前办理主图")
                    repair_pending.append(item)
                else:
                    other_case_photos.append(self._archive_item(
                        ar, category="case_photo", label="遗迹关联照片",
                        direct_use=True,
                        use_reason="内容核验通过"))

            supplements: list[dict[str, Any]] = []
            rejected: list[dict[str, Any]] = []
            excluded_collisions: list[dict[str, Any]] = []
            for cand in self.state["candidates"]:
                if cand["feature_code"] != feature_code:
                    continue
                base = {
                    "candidate_id": cand["candidate_id"],
                    "file_name": cand["file_name"],
                    "feature_code": cand["feature_code"],
                    "claimed_archive_no": cand.get("claimed_archive_no"),
                    "sha256": cand.get("sha256"),
                    "bytes": cand.get("bytes"),
                    "status": cand["status"],
                    "reason": cand.get("reason"),
                    "actor": cand.get("actor"),
                    "received_at": cand.get("received_at"),
                    "name_collisions": cand.get("name_collisions", []),
                    "image_url": cand.get("image_url"),
                    "archived_archive_no": cand.get("archived_archive_no"),
                }
                if cand["status"] == "rejected_corrupt":
                    rejected.append({**base, "category": "rejected_corrupt",
                                     "direct_use": False,
                                     "use_reason": "损坏文件，已隔离，不能作为可归档照片"})
                elif cand["status"] == "rejected_feature_mismatch":
                    excluded_collisions.append({**base, "category": "feature_mismatch",
                                                "direct_use": False})
                elif cand["status"] == "same_name_foreign_content":
                    excluded_collisions.append({**base, "category": "name_collision",
                                                "direct_use": False})
                elif cand["status"] == "duplicate_verified_copy":
                    supplements.append({**base, "category": "duplicate_copy",
                                        "direct_use": False,
                                        "use_reason": "已核副本的重复件，不另计已用图"})
                elif cand["status"] == "archived":
                    supplements.append({**base, "category": "supplement_archived",
                                        "direct_use": True,
                                        "use_reason": f"已通过摄影整理归档为 {cand.get('archived_archive_no')}"})
                else:  # verified_candidate
                    supplements.append({**base, "category": "supplement_pending_archive",
                                        "content_verified": True,
                                        "direct_use": False,
                                        "use_reason": "补件内容已核验，正准备纳入归档；归档前不能顶替主照片"})

            primary_name = primary_ar["file_name"] if primary_ar else "IMG-6620.png"
            collision_evidence = self.same_name_matches(primary_name)
            foreign = [m for m in collision_evidence
                       if m["feature_code"] != feature_code]

            shared_credential = None
            if primary_ar is not None:
                cred = self._credential_for(primary_ar, create=True)
                shared_credential = {
                    "credential_id": cred["credential_id"],
                    "token": cred["token"],
                    "payload": cred["payload"],
                    "shared_by": ["遗迹案卷取图", "摄影整理归档"],
                }
                self._event(
                    "case_retrieval", archive_no=primary_ar["archive_no"],
                    feature_code=feature_code, ref=primary_ar.get("active_ref")
                    or f"legacy://{primary_ar['legacy_abs_path']}",
                    credential_id=cred["credential_id"],
                    sha256=primary_ar["expected_sha256"], actor=requester,
                    channel="feature_case_file",
                    detail=(f"遗迹案卷取图：实际照片 {len(actual_photos)}、待修旧件 "
                            f"{len(repair_pending)}、补件候选 {len(supplements)}、"
                            f"拦截/排除 {len(rejected) + len(excluded_collisions)}"),
                )

            def _matrix_ref(i: dict[str, Any]) -> str:
                return i.get("archive_no") or i.get("candidate_id") or i.get("file_name") or "?"

            def _matrix_label(i: dict[str, Any]) -> str:
                if i.get("label"):
                    return i["label"]
                category_labels = {
                    "supplement_pending_archive": "待归档补件",
                    "supplement_archived": "已归档补件",
                    "duplicate_copy": "重复已核副本",
                    "rejected_corrupt": "损坏文件（已隔离）",
                    "feature_mismatch": "遗迹绑定不符件",
                    "name_collision": "同名碰撞件",
                }
                return f"{category_labels.get(i.get('category'), i.get('category', '材料'))} {i.get('file_name', '')}".strip()

            usability = [
                {"ref": _matrix_ref(i),
                 "label": _matrix_label(i), "category": i["category"],
                 "direct_use": i["direct_use"], "reason": i.get("use_reason")}
                for group in (actual_photos, repair_pending, other_case_photos,
                              supplements, rejected, excluded_collisions)
                for i in group
            ]
            self._save()
            return {
                "ok": True,
                "feature": feature,
                "requester": requester,
                "generated_at": _now_iso(),
                "resolution_basis": "归档号 + 遗迹绑定 + SHA-256 + 图像换库核验凭据（不按文件名兜底）",
                "shared_credential": shared_credential,
                "groups": {
                    "actual_photos": actual_photos,
                    "repair_pending_old": repair_pending,
                    "case_photos": other_case_photos,
                    "supplements": supplements,
                    "rejected": rejected,
                    "excluded_collisions": excluded_collisions,
                },
                "name_collision_evidence": collision_evidence,
                "foreign_same_name_files": foreign,
                "guard": {"filename_fallback_used": False,
                          "same_name_hits": len(collision_evidence),
                          "foreign_hits_excluded": len(foreign)},
                "usability_matrix": usability,
            }

    # ------------------------------------------------------------- 摄影归档

    def photography_archive(
        self,
        *,
        ref: str | None = None,
        credential: str | None = None,
        archive_no: str | None = None,
        candidate_id: str | None = None,
        new_archive_no: str | None = None,
        actor: str = "摄影整理归档",
    ) -> dict[str, Any]:
        with self._lock:
            # 路径 B：把已核验的外业补件正式归档为新归档号（一张新的、不同内容的图）
            if candidate_id is not None:
                return self._archive_candidate(
                    candidate_id, new_archive_no=new_archive_no, actor=actor)

            # 路径 A：用共享凭据确认/归档既有归档号的迁移引用
            if credential and not ref and not archive_no:
                parsed = {"kind": "credential_token", "token": credential}
            elif ref:
                parsed = self.parse_ref(ref)
                if credential and parsed["kind"] != "credential_token":
                    # 保留 ref 定位，凭据另行验签
                    pass
            elif archive_no:
                parsed = {"kind": "archive", "archive_no": archive_no}
            elif credential:
                parsed = {"kind": "credential_token", "token": credential}
            else:
                raise VaultError("missing_locator",
                                 "归档请求必须提供 ref、archive_no、credential 或 candidate_id", 400)

            ar, payload, _token = self._locate(parsed)

            if credential and parsed["kind"] != "credential_token":
                try:
                    cred_payload = verify_token(self.secret, credential)
                except CredentialError as exc:
                    raise VaultError("bad_credential", str(exc), 401) from exc
                mismatches = check_binding(
                    cred_payload,
                    archive_no=ar["archive_no"],
                    feature_code=ar["feature_code"],
                    content_sha256=ar["expected_sha256"],
                    legacy_path=ar.get("legacy_abs_path"),
                )
                if mismatches:
                    raise VaultError("credential_binding_mismatch",
                                     "共享凭据与目标归档绑定不一致：" + "；".join(mismatches),
                                     422, mismatches=mismatches)

            # 归档动作前确保迁移引用已激活（失败续办/未迁移都会在此幂等完成）
            mig = self.migrate(ar["archive_no"], actor=actor)
            ar = self._get_archive(ar["archive_no"])
            checks = self._verify_locked(ar, credential=credential or None)

            if not checks["overall"]:
                raise VaultError("credential_verification_failed",
                                 "归档前核验未通过：" + "；".join(checks["failures"]), 422,
                                 checks=checks)

            already = ar["archived"]
            if not already:
                ar["archived"] = True
                ar["archived_at"] = _now_iso()
                self._event(
                    "archive_confirmed", archive_no=ar["archive_no"],
                    feature_code=ar["feature_code"], ref=ar.get("active_ref"),
                    credential_id=ar.get("credential_id"), sha256=ar["expected_sha256"],
                    actor=actor, channel="photography_archive",
                    detail="摄影整理归档凭图像换库核验凭据确认：内容与遗迹绑定一致，准予归档",
                )
            else:
                self._event(
                    "archive_replay", archive_no=ar["archive_no"],
                    feature_code=ar["feature_code"], credential_id=ar.get("credential_id"),
                    sha256=ar["expected_sha256"], actor=actor,
                    channel="photography_archive",
                    detail="该归档号已归档，重复提交按同一凭据幂等处理",
                )
            self._save()
            cred = self._credential_for(ar, create=True)
            return {
                "ok": True,
                "action": "archive_confirmed",
                "idempotent": already or mig.get("idempotent", False),
                "archive": self._archive_view(ar),
                "credential": cred,
                "verification": checks,
                "message": (f"{ar['archive_no']} 已凭共享核验凭据完成摄影整理归档"
                            if not already else f"{ar['archive_no']} 此前已归档，凭据复用"),
            }

    def _archive_candidate(
        self, candidate_id: str, *, new_archive_no: str | None, actor: str
    ) -> dict[str, Any]:
        cand = self._get_candidate(candidate_id)
        if cand["status"] == "archived" and cand.get("archived_archive_no"):
            ar = self._get_archive(cand["archived_archive_no"])
            return {"ok": True, "action": "supplement_archived", "idempotent": True,
                    "archive": self._archive_view(ar),
                    "credential": self._credential_for(ar),
                    "message": "该补件已归档，重复请求幂等返回"}
        if not cand.get("content_verified") or cand["status"].startswith("rejected"):
            raise VaultError(
                "candidate_not_verifiable",
                f"候选 {candidate_id} 未通过内容核验（{cand.get('reason')}），"
                "没有核实的目标文件不能作为可归档照片", 422)
        if cand["status"] == "duplicate_verified_copy":
            raise VaultError(
                "duplicate_copy_not_new",
                "该文件与已核归档内容相同，应沿用原归档号，不能作为新的已用图归档", 409)

        archive_no = new_archive_no or f"IMG-{self.state['next_archive_num']}"
        if archive_no in self.state["archives"]:
            raise VaultError("archive_exists", f"归档号已存在：{archive_no}", 409)
        self.state["next_archive_num"] = int(archive_no.split("-")[-1]) + 1 \
            if archive_no.split("-")[-1].isdigit() else self.state["next_archive_num"] + 1

        src_path = self.home / cand["storage_rel"]
        data = src_path.read_bytes()
        digest = sha256_hex(data)
        if digest != cand["sha256"]:
            raise VaultError("content_verification_failed", "补件字节哈希变化", 409)
        obj_rel = Path("objects") / digest[:2] / f"{digest}.png"
        obj = self.home / obj_rel
        if not obj.exists():
            obj.parent.mkdir(parents=True, exist_ok=True)
            obj.write_bytes(data)

        parent = cand.get("claimed_archive_no") if cand.get("claimed_archive_no") in self.state["archives"] else None
        ar = {
            "archive_no": archive_no,
            "feature_code": cand["feature_code"],
            "feature_name": cand.get("feature_name") or _feature_name(cand["feature_code"]),
            "file_name": cand["file_name"],
            "legacy_abs_path": None,
            "legacy_csv": {
                "archive_no": archive_no,
                "feature_code": cand["feature_code"],
                "file_name": cand["file_name"],
                "abs_path": "",
                "origin": "field_supplement",
                "source_candidate_id": candidate_id,
                "reported_by": cand.get("actor"),
                "reported_at": cand.get("received_at"),
                "note": "换库期间外业补报、经核验后纳入归档的补件",
            },
            "expected_sha256": digest,
            "migration_status": "completed",
            "active_ref": f"vault://img/{archive_no}@1",
            "credential_id": None,
            "migrated_sha256": digest,
            "object_rel": str(obj_rel),
            "attempts": [{
                "run": 1, "started_at": cand.get("received_at"), "finished_at": _now_iso(),
                "outcome": "completed",
                "stages": [{"stage": "candidate_verify", "ok": True, "ts": _now_iso()},
                           {"stage": "content_addressed_store", "ok": True,
                            "object_rel": str(obj_rel)},
                           {"stage": "supplement_archive", "ok": True}],
            }],
            "archived": True,
            "archived_at": _now_iso(),
            "supplement_of": parent,
            "candidate_ids": [candidate_id],
            "created_via": "field_supplement_archive",
        }
        self.state["archives"][archive_no] = ar
        cand["status"] = "archived"
        cand["archived_archive_no"] = archive_no
        cred = self._credential_for(ar, create=True)
        self._event(
            "supplement_archived", archive_no=archive_no,
            feature_code=cand["feature_code"], ref=ar["active_ref"],
            credential_id=cred["credential_id"], sha256=digest,
            actor=actor, channel="photography_archive",
            detail=f"补件 {candidate_id} 核验通过并归档为 {archive_no}"
                   + (f"，作为 {parent} 的补充件" if parent else ""),
            candidate_id=candidate_id,
        )
        self._save()
        return {"ok": True, "action": "supplement_archived", "idempotent": False,
                "archive": self._archive_view(ar), "credential": cred,
                "message": f"补件已核验并归档为新归档号 {archive_no}"}

    # ------------------------------------------------------------- 核验/回查

    def _verify_locked(
        self, ar: dict[str, Any], *, credential: str | None = None
    ) -> dict[str, Any]:
        failures: list[str] = []
        checks: dict[str, Any] = {
            "archive_no": ar["archive_no"],
            "feature_code": ar["feature_code"],
            "expected_sha256": ar["expected_sha256"],
        }
        try:
            data, meta = self._load_verified_bytes(ar)
            checks["actual_sha256"] = meta["sha256"]
            checks["csv_hash_match"] = meta["sha256"] == ar["expected_sha256"]
            checks["image_decodable"] = bool(meta["image"]["ok"])
            checks["bytes"] = len(data)
            checks["source"] = meta["source"]
            if not checks["csv_hash_match"]:
                failures.append("内容哈希与旧 CSV 基准不符")
            if not checks["image_decodable"]:
                failures.append("图像无法解码")
        except VaultError as exc:
            checks["actual_sha256"] = None
            checks["csv_hash_match"] = False
            checks["image_decodable"] = False
            failures.append(str(exc))

        checks["feature_binding_known"] = ar["feature_code"] in {
            f["feature_code"] for f in bs.FEATURES}
        if not checks["feature_binding_known"]:
            failures.append(f"遗迹编号 {ar['feature_code']} 不在案卷登记中")

        token = credential or self._stored_token(ar.get("credential_id"))
        checks["credential_present"] = bool(token)
        checks["credential_signature_valid"] = False
        checks["credential_binding_match"] = False
        if token:
            try:
                payload = verify_token(self.secret, token)
                checks["credential_id"] = payload.get("cid")
                checks["credential_signature_valid"] = True
                mismatches = check_binding(
                    payload, archive_no=ar["archive_no"],
                    feature_code=ar["feature_code"],
                    content_sha256=ar["expected_sha256"],
                    legacy_path=ar.get("legacy_abs_path"),
                )
                checks["credential_binding_match"] = not mismatches
                checks["credential_mismatches"] = mismatches
                failures.extend(mismatches)
            except CredentialError as exc:
                failures.append(f"凭据验签失败：{exc}")
        else:
            failures.append("缺少核验凭据")

        checks["failures"] = failures
        checks["overall"] = not failures
        return checks

    def verify_reference(
        self,
        ref: str | None = None,
        credential: str | None = None,
        *,
        record: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            if credential and not ref:
                parsed = {"kind": "credential_token", "token": credential}
            elif ref:
                parsed = self.parse_ref(ref)
            elif credential:
                parsed = {"kind": "credential_token", "token": credential}
            else:
                raise VaultError("missing_locator", "核验需要 ref 或 credential", 400)
            ar, _payload, _token = self._locate(parsed)
            checks = self._verify_locked(ar, credential=credential)
            checks["queried_ref"] = ref
            if record:
                self._event(
                    "reference_verified", archive_no=ar["archive_no"],
                    feature_code=ar["feature_code"],
                    credential_id=ar.get("credential_id"),
                    sha256=checks.get("actual_sha256"), actor="核验台",
                    channel="verify",
                    detail=("原件复核通过：哈希/图像/凭据绑定全部一致"
                            if checks["overall"] else "复核发现问题：" + "；".join(checks["failures"])),
                )
                self._save()
            return checks

    def trace(self, archive_no: str) -> dict[str, Any]:
        with self._lock:
            ar = self._get_archive(archive_no)
            cred = self.state["credentials"].get(ar.get("credential_id") or "") \
                if ar.get("credential_id") else None
            events = [e for e in self.state["ledger"] if e.get("archive_no") == archive_no]
            candidates = [c for c in self.state["candidates"]
                          if c["candidate_id"] in ar.get("candidate_ids", [])
                          or c.get("claimed_archive_no") == archive_no]
            return {
                "ok": True,
                "archive_no": archive_no,
                "feature_code": ar["feature_code"],
                "feature_name": ar.get("feature_name"),
                "old_csv": {
                    "path": str(self.fixtures / "legacy_csv" / bs.LEGACY_CSV_NAME),
                    "csv_sha256": self.state.get("legacy_csv_sha256"),
                    "row": ar.get("legacy_csv"),
                    "path_field": "abs_path",
                    "preserved_absolute_path": ar.get("legacy_abs_path"),
                    "preserved": True,
                },
                "reference_chain": [
                    {"version": "v0-legacy-absolute-path",
                     "ref": f"legacy://{ar['legacy_abs_path']}" if ar.get("legacy_abs_path") else None,
                     "field": "CSV.abs_path",
                     "note": "旧工作站绝对路径引用，旧 CSV 字段按原样查回"},
                    {"version": "v1-verified-content-reference",
                     "ref": ar.get("active_ref"),
                     "status": ar["migration_status"],
                     "credential_id": ar.get("credential_id"),
                     "note": "归档号+遗迹+SHA-256+凭据的跨工作站可核验引用"},
                ],
                "migration": {
                    "status": ar["migration_status"],
                    "attempts": ar["attempts"],
                    "object_rel": ar.get("object_rel"),
                    "migrated_sha256": ar.get("migrated_sha256"),
                },
                "credential": cred,
                "usage_events": events,
                "candidates": candidates,
                "same_name_evidence": self.same_name_matches(ar["file_name"]),
                "archived": ar["archived"],
                "archived_at": ar.get("archived_at"),
                "supplement_of": ar.get("supplement_of"),
            }

    # ------------------------------------------------------------- 台账统计

    def usage_summary_locked(self) -> dict[str, Any]:
        ledger = self.state["ledger"]
        usage_types = {"checkout", "reference_open", "case_retrieval",
                       "archive_confirmed", "supplement_archived"}
        keys: set[tuple[str, str]] = set()
        usage_events = 0
        checkout_nos: set[str] = set()
        for event in ledger:
            if event.get("type") in usage_types:
                usage_events += 1
                if event.get("archive_no"):
                    checkout_nos.add(event["archive_no"])
                if event.get("sha256") and event["type"] in {
                        "checkout", "case_retrieval", "archive_confirmed",
                        "supplement_archived", "reference_open"}:
                    keys.add((event["archive_no"], event["sha256"]))
        for ar in self.state["archives"].values():
            if ar.get("archived"):
                keys.add((ar["archive_no"], ar.get("migrated_sha256") or ar["expected_sha256"]))
        status_counts = Counter(ar["migration_status"] for ar in self.state["archives"].values())
        candidate_counts = Counter(c["status"] for c in self.state["candidates"])
        return {
            "ledger_event_count": len(ledger),
            "usage_event_count": usage_events,
            "checkout_archive_numbers": sorted(checkout_nos),
            "distinct_used_image_count": len(keys),
            "used_image_keys": [{"archive_no": no, "sha256": sha}
                               for no, sha in sorted(keys)],
            "migration_status_counts": dict(status_counts),
            "migration_attempt_total": sum(len(a["attempts"])
                                           for a in self.state["archives"].values()),
            "candidate_status_counts": dict(candidate_counts),
            "archived_archive_numbers": sorted(
                a["archive_no"] for a in self.state["archives"].values() if a.get("archived")),
            "rule": "已用图按 (归档号, 内容SHA-256) 去重；迁移副本/失败尝试/未核新件均不计入",
        }

    def usage_summary(self) -> dict[str, Any]:
        with self._lock:
            return self.usage_summary_locked()

    def _archive_view(self, ar: dict[str, Any]) -> dict[str, Any]:
        cred = self.state["credentials"].get(ar.get("credential_id") or "")
        return {
            "archive_no": ar["archive_no"],
            "feature_code": ar["feature_code"],
            "feature_name": ar.get("feature_name"),
            "file_name": ar["file_name"],
            "legacy_abs_path": ar.get("legacy_abs_path"),
            "migration_status": ar["migration_status"],
            "active_ref": ar.get("active_ref"),
            "credential_id": ar.get("credential_id"),
            "credential_token": cred["token"] if cred else None,
            "expected_sha256": ar["expected_sha256"],
            "migrated_sha256": ar.get("migrated_sha256"),
            "object_rel": ar.get("object_rel"),
            "attempt_count": len(ar["attempts"]),
            "last_attempt_outcome": ar["attempts"][-1]["outcome"] if ar["attempts"] else None,
            "archived": ar["archived"],
            "archived_at": ar.get("archived_at"),
            "supplement_of": ar.get("supplement_of"),
            "candidate_count": len(ar.get("candidate_ids", [])),
            "created_via": ar.get("created_via"),
        }

    # ------------------------------------------------------------- 一键演练

    def run_walkthrough(self) -> dict[str, Any]:
        """服务端编排的完整场景重演（供 UI 一键按钮与 HTTP 核验使用）。"""
        self.reset()
        steps: list[dict[str, Any]] = []

        def record(step_id: str, title: str, ok: bool, detail: str,
                   evidence: dict[str, Any] | None = None) -> bool:
            steps.append({"id": step_id, "title": title, "ok": bool(ok),
                          "detail": detail, "evidence": evidence or {}})
            return bool(ok)

        csv_info = self.legacy_csv()
        row6620 = next(r for r in csv_info["rows"] if r["archive_no"] == "IMG-6620")
        ha = row6620["sha256"]
        record("s1_csv", "旧 CSV 与绝对路径字段原样查回",
               row6620["abs_path"] == "/ws-archaeo-01/old_photo_library/FEAT-6620/IMG-6620.png",
               f"CSV {len(csv_info['rows'])} 行；IMG-6620.abs_path={row6620['abs_path']}",
               {"csv_sha256": csv_info["sha256"]})

        opened = self.resolve("IMG-6620", actor="编年表", record_open=True)
        raw, _media, raw_meta = self.read_raw("IMG-6620")
        record("s2_open_legacy", "用旧引用打开编年表照片（迁移前）",
               opened["content_verified"] and opened["sha256"] == ha
               and sha256_hex(raw) == ha,
               f"旧引用解析到旧库字节，SHA-256={ha[:16]}…，与 CSV 一致",
               {"sha256": ha, "bytes": len(raw), "source": opened["verification"]["source"]})

        name_hits = self.by_file_name("IMG-6620.png")
        foreign = next(m for m in name_hits["matches"] if m["feature_code"] == "FEAT-6621")
        record("s3_collision", "识别另一遗迹的同名图，禁止文件名兜底",
               foreign["sha256"] != ha and len(name_hits["matches"]) >= 3,
               f"同名命中 {len(name_hits['matches'])} 个；FEAT-6621 同名图哈希 "
               f"{foreign['sha256'][:16]}… 与 IMG-6620 原件不同",
               {"matches": name_hits["matches"]})

        supp = self.scenario_report_supplement()
        corrupt = self.scenario_inject_corrupt()
        primary_still = self.resolve("IMG-6620")
        record("s4_intake", "换库中补传同名补件并模拟损坏文件",
               supp["status"] == "verified_candidate"
               and corrupt["status"] == "rejected_corrupt"
               and primary_still["sha256"] == ha,
               f"补件 {supp['candidate_id']} 核验通过（{supp['sha256'][:16]}…）待归档；"
               f"损坏件 {corrupt['candidate_id']} 被隔离（{corrupt['reason']}）；主照片仍为原件",
               {"supplement": supp["candidate_id"], "corrupt": corrupt["candidate_id"]})

        failed = self.migrate("IMG-6620", simulate_failure=True)
        usage_after_fail = self.usage_summary()
        cid = failed["credential"]["credential_id"]
        record("s5_fail", "模拟换库失败，已核副本与凭据保留且不增已用图",
               failed["ok"] is False and failed["status"] == "failed"
               and usage_after_fail["distinct_used_image_count"] == 1
               and (self.home / failed["archive"]["object_rel"]).exists(),
               f"第 1 次尝试在切换阶段失败；凭据 {cid} 与内容对象保留；"
               f"不同已用图数={usage_after_fail['distinct_used_image_count']}（仅编年表领用）",
               {"credential_id": cid, "used_count": usage_after_fail["distinct_used_image_count"]})

        resumed = self.resume("IMG-6620")
        usage_after_resume = self.usage_summary()
        old_ref_view = self.resolve(
            "legacy:///ws-archaeo-01/old_photo_library/FEAT-6620/IMG-6620.png")
        record("s6_resume", "同一归档号续办，复用同一凭据，旧引用迁移后仍可取原件",
               resumed["ok"] and resumed["credential"]["credential_id"] == cid
               and len(self._get_archive("IMG-6620")["attempts"]) == 2
               and old_ref_view["sha256"] == ha
               and usage_after_resume["distinct_used_image_count"] == 1,
               f"第 2 次尝试完成；凭据仍为 {cid}；旧绝对路径引用现解析到内容对象且哈希不变；"
               f"不同已用图数仍为 1",
               {"credential_id": cid, "active_ref": resumed["archive"]["active_ref"]})

        trace = self.trace("IMG-6620")
        seed_event = next(e for e in trace["usage_events"] if e["type"] == "checkout")
        record("s7_trace", "旧归档号与旧 CSV 如何回查实际领用",
               trace["old_csv"]["preserved"]
               and seed_event["actor"].startswith("编年表")
               and seed_event["sha256"] == ha
               and len(trace["reference_chain"]) == 2,
               "回查链：旧 CSV abs_path → v0 旧绝对引用 → v1 内容引用/凭据 → "
               "编年表领用台账事件可查",
               {"seed_checkout_seq": seed_event["seq"], "events": len(trace["usage_events"])})

        bundle = self.case_retrieval("FEAT-6620", requester="遗迹案卷")
        matrix = {m["ref"]: m for m in bundle["usability_matrix"]}
        primary_item = bundle["groups"]["actual_photos"][0]
        repair_item = bundle["groups"]["repair_pending_old"][0]
        supp_item = next(i for i in bundle["groups"]["supplements"]
                         if i["candidate_id"] == supp["candidate_id"])
        corrupt_item = bundle["groups"]["rejected"][0]
        record("s8_case", "遗迹案卷取图：三类材料可回查，同名不兜底",
               primary_item["direct_use"] is True
               and repair_item["direct_use"] is False
               and supp_item["direct_use"] is False
               and corrupt_item["direct_use"] is False
               and bundle["guard"]["filename_fallback_used"] is False
               and bundle["foreign_same_name_files"],
               "可直接使用：IMG-6620 原件；待修 IMG-6619、待归档补件、损坏件均按状态分流；"
               "FEAT-6621 同名图被排除",
               {"matrix": bundle["usability_matrix"], "credential_id":
                bundle["shared_credential"]["credential_id"]})

        arch_primary = self.photography_archive(
            archive_no="IMG-6620", credential=bundle["shared_credential"]["token"],
            actor="摄影整理归档")
        arch_supp = self.photography_archive(
            candidate_id=supp["candidate_id"], actor="摄影整理归档")
        corrupt_refused = False
        try:
            self.photography_archive(candidate_id=corrupt["candidate_id"])
        except VaultError:
            corrupt_refused = True
        final_verify = self.verify_reference("IMG-6620")
        final_raw, _, final_meta = self.read_raw("IMG-6620")
        record("s9_archive_verify", "共用凭据完成摄影归档，损坏件被拒，恢复后原件仍可核对",
               arch_primary["ok"] and arch_supp["ok"] and corrupt_refused
               and final_verify["overall"] and sha256_hex(final_raw) == ha
               and arch_supp["archive"]["supplement_of"] == "IMG-6620",
               f"IMG-6620 凭 {arch_primary['credential']['credential_id']} 归档；"
               f"补件归档为 {arch_supp['archive']['archive_no']}；损坏件归档被拒；"
               "原件哈希复核一致",
               {"primary_credential": arch_primary["credential"]["credential_id"],
                "supplement_archive": arch_supp["archive"]["archive_no"],
                "final_checks": final_verify})

        usage_final = self.usage_summary()
        all_ok = all(s["ok"] for s in steps)
        return {"ok": all_ok, "steps": steps, "summary": usage_final,
                "ids": {"original": "IMG-6620", "original_sha256": ha,
                        "repair": "IMG-6619", "foreign_same_name": "IMG-6621",
                        "supplement_candidate": supp["candidate_id"],
                        "corrupt_candidate": corrupt["candidate_id"],
                        "supplement_archive": arch_supp["archive"]["archive_no"],
                        "credential_id": cid}}


# 进程级单例：路由层共享同一份台账与状态。
vault = ImageVaultService()
