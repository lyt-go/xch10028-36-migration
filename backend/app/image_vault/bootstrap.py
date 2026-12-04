"""换库核验场景的确定性夹具引导。

夹具全部落在 ``backend/data/image_vault/``（随工作区保留、只读语义）：

```text
data/image_vault/
├── legacy_csv/photo_archive_legacy.csv   # 旧归档 CSV，abs_path 是旧工作站绝对路径
├── old_library/<遗迹>/<文件名>            # 从旧工作站导入的旧库扫描字节（哈希与 CSV 一致）
├── new_library/<遗迹>/<文件名>           # 换库目标库已有内容（含另一遗迹的同名图）
├── new_library/new_library_index.csv     # 新库入库索引
└── field_intake/<遗迹>/<文件名>           # 换库期间外业补报的同名补件（待上传核验）
```

运行态（状态、内容寻址对象、收件箱、隔离区、台账）落在
``backend/runtime/image_vault/``，可用 ``IMAGE_VAULT_HOME`` 覆盖。
"""
from __future__ import annotations

import csv
import io
import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.image_vault.pngkit import make_png, sha256_hex, validate_png

BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_FIXTURE_ROOT = BACKEND_DIR / "data" / "image_vault"
DEFAULT_HOME = BACKEND_DIR / "runtime" / "image_vault"

LEGACY_CSV_NAME = "photo_archive_legacy.csv"
NEW_INDEX_NAME = "new_library_index.csv"

# --- 场景主数据 -------------------------------------------------------------

FEATURES: list[dict[str, str]] = [
    {"feature_code": "FEAT-6620", "feature_name": "6620号遗迹·窑址操作面",
     "site": "柘林遗址（换库核验演练）", "case_status": "办理中",
     "brief": "编年表已领用其旧库扫描 IMG-6620；换库期间外业补报同名近景补件。"},
    {"feature_code": "FEAT-6621", "feature_name": "6621号遗迹·灰坑",
     "site": "柘林遗址（换库核验演练）", "case_status": "办理中",
     "brief": "另一工作站的遗迹，新库中存在与 IMG-6620 同名的扫描文件。"},
    {"feature_code": "FEAT-6622", "feature_name": "6622号遗迹·柱洞群",
     "site": "柘林遗址（换库核验演练）", "case_status": "已记录",
     "brief": "常规迁移对象。"},
]

# 旧 CSV 行。abs_path 刻意保留旧工作站（跨机器）绝对路径；
# rel_key 是导入旧库束后对应的相对位置，用于在本机映射字节。
LEGACY_ROW_SPECS: list[dict[str, str]] = [
    {
        "archive_no": "IMG-6620",
        "feature_code": "FEAT-6620",
        "feature_name": "6620号遗迹·窑址操作面",
        "file_name": "IMG-6620.png",
        "workstation": "ws-archaeo-01",
        "library_dir": "old_photo_library",
        "abs_path": "/ws-archaeo-01/old_photo_library/FEAT-6620/IMG-6620.png",
        "seed": "FEAT-6620/IMG-6620|OLD-LIBRARY-ORIGINAL-SCAN",
        "image_kind": "旧库扫描件",
        "case_role": "chronology_primary",
        "archive_state": "在用·编年表已领用",
        "scanned_at": "2026-03-11 10:24:00",
        "operator": "摄影师P",
        "remark": "编年表编排 FEAT-6620 年表领用的主扫描；换库迁移基准原件",
    },
    {
        "archive_no": "IMG-6619",
        "feature_code": "FEAT-6620",
        "feature_name": "6620号遗迹·窑址操作面",
        "file_name": "IMG-6619.png",
        "workstation": "ws-archaeo-01",
        "library_dir": "old_photo_library",
        "abs_path": "/ws-archaeo-01/old_photo_library/FEAT-6620/IMG-6619.png",
        "seed": "FEAT-6620/IMG-6619|OLD-PIECE-PENDING-RESTORATION",
        "image_kind": "旧件扫描",
        "case_role": "repair_pending",
        "archive_state": "待修·表面霉斑",
        "scanned_at": "2026-02-18 15:02:00",
        "operator": "摄影师P",
        "remark": "待修旧件，修复队列编号 FIX-IMG-6619；案卷取图须可回查",
    },
    {
        "archive_no": "IMG-6621",
        "feature_code": "FEAT-6621",
        "feature_name": "6621号遗迹·灰坑",
        "file_name": "IMG-6620.png",  # 注意：文件名与 IMG-6620 相同，但归档号/遗迹/内容都不同
        "workstation": "ws-archaeo-02",
        "library_dir": "old_photo_library",
        "abs_path": "/ws-archaeo-02/old_photo_library/FEAT-6621/IMG-6620.png",
        "seed": "FEAT-6621/IMG-6620|ANOTHER-FEATURE-SAME-NAME",
        "image_kind": "旧库扫描件",
        "case_role": "normal",
        "archive_state": "在用",
        "scanned_at": "2026-03-12 09:40:00",
        "operator": "摄影师Q",
        "remark": "另一遗迹（FEAT-6621）的同名文件；归档号 IMG-6621，禁止按文件名兜底",
    },
    {
        "archive_no": "IMG-6622",
        "feature_code": "FEAT-6622",
        "feature_name": "6622号遗迹·柱洞群",
        "file_name": "IMG-6622.png",
        "workstation": "ws-archaeo-01",
        "library_dir": "old_photo_library",
        "abs_path": "/ws-archaeo-01/old_photo_library/FEAT-6622/IMG-6622.png",
        "seed": "FEAT-6622/IMG-6622|NORMAL-ARCHIVE",
        "image_kind": "旧库扫描件",
        "case_role": "normal",
        "archive_state": "已整理",
        "scanned_at": "2026-03-15 11:10:00",
        "operator": "摄影师R",
        "remark": "常规归档照片",
    },
]

# 换库期间外业补报的同名补件（内容不同于 IMG-6620 原件，是近景补充照）。
SUPPLEMENT_SPEC = {
    "feature_code": "FEAT-6620",
    "reported_archive_no": "IMG-6620",
    "file_name": "IMG-6620.png",
    "rel_path": "field_intake/FEAT-6620/IMG-6620.png",
    "seed": "FEAT-6620/IMG-6620|FIELD-SUPPLEMENT-CLOSEUP-20261204",
    "reporter": "外业队员乙",
    "reported_at": "2026-12-04 11:18:00",
    "note": "文件换库期间补报：6620 遗迹东壁烧土面近景，文件名沿用 IMG-6620",
}

# 新库中预置的同名图（FEAT-6621 那份）与常规件。
NEW_LIBRARY_SPECS = [
    {
        "rel_path": "new_library/FEAT-6621/IMG-6620.png",
        "file_name": "IMG-6620.png",
        "feature_code": "FEAT-6621",
        "archive_no": "IMG-6621",
        "seed": "FEAT-6621/IMG-6620|ANOTHER-FEATURE-SAME-NAME",
        "ingested_at": "2026-11-20 09:12:00",
        "origin_workstation": "ws-archaeo-02",
        "note": "新库已收录的另一遗迹同名图",
    },
    {
        "rel_path": "new_library/FEAT-6622/IMG-6622.png",
        "file_name": "IMG-6622.png",
        "feature_code": "FEAT-6622",
        "archive_no": "IMG-6622",
        "seed": "FEAT-6622/IMG-6622|NORMAL-ARCHIVE",
        "ingested_at": "2026-11-21 14:05:00",
        "origin_workstation": "ws-archaeo-01",
        "note": "新库常规件",
    },
]

CSV_FIELDS = [
    "archive_no", "feature_code", "feature_name", "file_name",
    "abs_path", "sha256", "bytes", "width", "height",
    "image_kind", "case_role", "archive_state",
    "scanned_at", "operator", "remark",
]

NEW_INDEX_FIELDS = [
    "new_rel_path", "file_name", "feature_code", "archive_no",
    "sha256", "bytes", "ingested_at", "origin_workstation", "note",
]


@dataclass
class LegacyRow:
    row: dict[str, str]
    old_bundle_path: Path
    sha256: str

    def as_dict(self) -> dict[str, Any]:
        return dict(self.row)


@dataclass
class FixtureBundle:
    root: Path
    legacy_csv_path: Path
    legacy_csv_text: str
    legacy_csv_sha256: str
    rows: list[LegacyRow] = field(default_factory=list)
    new_index_path: Path | None = None
    new_index_text: str = ""
    supplement_path: Path | None = None
    supplement_sha256: str | None = None


def fixture_root() -> Path:
    return Path(os.environ.get("IMAGE_VAULT_FIXTURES", str(DEFAULT_FIXTURE_ROOT)))


def vault_home() -> Path:
    return Path(os.environ.get("IMAGE_VAULT_HOME", str(DEFAULT_HOME)))


def _write_csv(path: Path, fields: list[str], rows: list[dict[str, Any]]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields, lineterminator="\n",
                            extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    text = buffer.getvalue()
    path.write_text(text, encoding="utf-8")
    return text


def ensure_fixtures(root: Path | str | None = None, *, force: bool = False) -> FixtureBundle:
    """生成（或校验）场景夹具。已存在的旧 CSV 与旧库字节不会被覆盖。

    ``force=True`` 会重建整个夹具目录（仅验收脚本显式要求时使用）。
    """
    root = Path(root) if root else fixture_root()
    if force and root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True, exist_ok=True)

    legacy_csv_path = root / "legacy_csv" / LEGACY_CSV_NAME
    rows_out: list[dict[str, str]] = []
    legacy_rows: list[LegacyRow] = []

    for spec in LEGACY_ROW_SPECS:
        png = make_png(spec["seed"])
        info = validate_png(png)
        digest = sha256_hex(png)
        rel_key = f"{spec['feature_code']}/{spec['file_name']}"
        bundle_path = root / "old_library" / rel_key
        if not bundle_path.exists():
            bundle_path.parent.mkdir(parents=True, exist_ok=True)
            bundle_path.write_bytes(png)
        else:
            # 已存在则以磁盘字节为准，同时要求与确定性生成结果一致
            existing = bundle_path.read_bytes()
            if sha256_hex(existing) != digest:
                raise RuntimeError(
                    f"旧库夹具字节与确定性清单不一致：{bundle_path}；"
                    f"请删除 {root} 后重新引导")
        row = {
            "archive_no": spec["archive_no"],
            "feature_code": spec["feature_code"],
            "feature_name": spec["feature_name"],
            "file_name": spec["file_name"],
            "abs_path": spec["abs_path"],  # 旧 CSV 的绝对路径字段，原样保留
            "sha256": digest,
            "bytes": str(len(png)),
            "width": str(info["width"]),
            "height": str(info["height"]),
            "image_kind": spec["image_kind"],
            "case_role": spec["case_role"],
            "archive_state": spec["archive_state"],
            "scanned_at": spec["scanned_at"],
            "operator": spec["operator"],
            "remark": spec["remark"],
        }
        rows_out.append(row)
        legacy_rows.append(LegacyRow(row=row, old_bundle_path=bundle_path, sha256=digest))

    if legacy_csv_path.exists():
        legacy_csv_text = legacy_csv_path.read_text(encoding="utf-8")
    else:
        legacy_csv_text = _write_csv(legacy_csv_path, CSV_FIELDS, rows_out)
    legacy_csv_sha = sha256_hex(legacy_csv_text.encode("utf-8"))

    # 新库索引与同名碰撞文件
    new_index_path = root / "new_library" / NEW_INDEX_NAME
    new_rows_out: list[dict[str, str]] = []
    for spec in NEW_LIBRARY_SPECS:
        png = make_png(spec["seed"])
        info = validate_png(png)
        digest = sha256_hex(png)
        target = root / spec["rel_path"]
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(png)
        new_rows_out.append({
            "new_rel_path": spec["rel_path"].removeprefix("new_library/"),
            "file_name": spec["file_name"],
            "feature_code": spec["feature_code"],
            "archive_no": spec["archive_no"],
            "sha256": digest,
            "bytes": str(len(png)),
            "ingested_at": spec["ingested_at"],
            "origin_workstation": spec["origin_workstation"],
            "note": spec["note"],
        })
    new_index_text = _write_csv(new_index_path, NEW_INDEX_FIELDS, new_rows_out)

    # 外业补报同名补件
    supplement_png = make_png(SUPPLEMENT_SPEC["seed"])
    supplement_info = validate_png(supplement_png)
    supplement_path = root / SUPPLEMENT_SPEC["rel_path"]
    if not supplement_path.exists():
        supplement_path.parent.mkdir(parents=True, exist_ok=True)
        supplement_path.write_bytes(supplement_png)
    sidecar = supplement_path.parent / "补报说明.json"
    if not sidecar.exists():
        sidecar.write_text(json.dumps({
            **SUPPLEMENT_SPEC,
            "sha256": sha256_hex(supplement_png),
            "bytes": len(supplement_png),
            "width": supplement_info["width"],
            "height": supplement_info["height"],
        }, ensure_ascii=False, indent=2), encoding="utf-8")

    readme = root / "README.md"
    if not readme.exists():
        readme.write_text(
            "# 图像换库核验场景夹具\n\n"
            "本目录由 `app/image_vault/bootstrap.py` 确定性生成，可删除后由服务启动或\n"
            "`python scripts/verify_image_migration.py` 重建。\n\n"
            "- `legacy_csv/photo_archive_legacy.csv`：旧归档 CSV，`abs_path` 保留旧工作站\n"
            "  绝对路径，迁移时只增不改；\n"
            "- `old_library/`：导入的旧库扫描字节，SHA-256 与 CSV 一致；\n"
            "- `new_library/FEAT-6621/IMG-6620.png`：另一遗迹的同名图（哈希 H_C），\n"
            "  用于验证同名文件不能兜底领错图；\n"
            "- `field_intake/FEAT-6620/IMG-6620.png`：换库期间外业补报的同名补件（H_B）。\n",
            encoding="utf-8")

    return FixtureBundle(
        root=root,
        legacy_csv_path=legacy_csv_path,
        legacy_csv_text=legacy_csv_text,
        legacy_csv_sha256=legacy_csv_sha,
        rows=legacy_rows,
        new_index_path=new_index_path,
        new_index_text=new_index_text,
        supplement_path=supplement_path,
        supplement_sha256=sha256_hex(supplement_png),
    )


def read_legacy_csv(root: Path | str | None = None) -> tuple[list[dict[str, str]], str, str]:
    """读取旧 CSV 原始行；返回 (行列表, 原文, 原文 SHA-256)。"""
    root = Path(root) if root else fixture_root()
    path = root / "legacy_csv" / LEGACY_CSV_NAME
    text = path.read_text(encoding="utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    rows = [dict(r) for r in reader]
    return rows, text, sha256_hex(text.encode("utf-8"))


def read_new_index(root: Path | str | None = None) -> list[dict[str, str]]:
    root = Path(root) if root else fixture_root()
    path = root / "new_library" / NEW_INDEX_NAME
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8-sig")
    return [dict(r) for r in csv.DictReader(io.StringIO(text))]
