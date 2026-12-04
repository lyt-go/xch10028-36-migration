"""图像换库核验接口：旧 CSV 回查、旧引用解析/取图、迁移续办、案卷取图、
摄影归档、凭据核验与领用台账。所有业务判断都在 ``app.image_vault.service``。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.image_vault.service import VaultError, vault

router = APIRouter(prefix="/api/image-vault", tags=["图像换库核验"])


class MigrateBody(BaseModel):
    archive_no: str | None = None
    simulate_failure: bool = False
    all: bool = False


class ResumeBody(BaseModel):
    archive_no: str


class CaseRequestBody(BaseModel):
    feature_code: str
    requester: str = "遗迹案卷"


class ArchiveBody(BaseModel):
    ref: str | None = None
    credential: str | None = None
    archive_no: str | None = None
    candidate_id: str | None = None
    new_archive_no: str | None = None
    actor: str = "摄影整理归档"


class CheckoutBody(BaseModel):
    ref: str
    consumer: str = "编年表"
    actor: str | None = None


@router.post("/reset")
def reset_scenario() -> dict[str, Any]:
    return vault.reset()


@router.get("/health")
def vault_health() -> dict[str, Any]:
    return {"ok": True, "service": "image-vault",
            "home": str(vault.home), "fixtures": str(vault.fixtures)}


@router.get("/snapshot")
def snapshot() -> dict[str, Any]:
    return vault.snapshot()


@router.get("/features")
def features() -> dict[str, Any]:
    return {"items": vault.features()}


@router.get("/csv/legacy")
def legacy_csv() -> dict[str, Any]:
    return vault.legacy_csv()


@router.get("/library/new-index")
def new_library_index() -> dict[str, Any]:
    return vault.new_library_index()


@router.get("/archives")
def list_archives() -> dict[str, Any]:
    return {"items": vault.list_archives(), "total": len(vault.list_archives())}


@router.get("/archives/{archive_no}/trace")
def trace_archive(archive_no: str) -> dict[str, Any]:
    return vault.trace(archive_no)


@router.get("/by-name")
def by_file_name(file_name: str = Query(..., description="文件名，如 IMG-6620.png")) -> dict[str, Any]:
    return vault.by_file_name(file_name)


@router.get("/resolve")
def resolve_ref(
    ref: str = Query(..., description="归档号 / 旧绝对路径 / legacy:// 引用 / vault:// 引用 / 凭据"),
    feature_code: str | None = Query(default=None),
    actor: str | None = Query(default=None),
    record_open: bool = Query(default=False),
) -> dict[str, Any]:
    return vault.resolve(ref, feature_code=feature_code, actor=actor,
                          record_open=record_open)


@router.get("/raw")
def raw_image(ref: str = Query(...)) -> Response:
    data, media_type, meta = vault.read_raw(ref)
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "Cache-Control": "no-store",
            "X-Archive-No": meta["archive_no"],
            "X-Feature-Code": meta["feature_code"],
            "X-Content-SHA256": meta["sha256"],
            "X-Verified": "true" if meta.get("content_verified") else "false",
        },
    )


@router.get("/candidates/{candidate_id}/raw")
def candidate_raw(candidate_id: str) -> Response:
    data, media_type, meta = vault.read_candidate_raw(candidate_id)
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "Cache-Control": "no-store",
            "X-Candidate-Id": candidate_id,
            "X-Content-SHA256": meta["sha256"],
            "X-Verified": "true",
        },
    )


@router.get("/verify")
def verify_reference(
    ref: str | None = Query(default=None),
    credential: str | None = Query(default=None),
) -> dict[str, Any]:
    return vault.verify_reference(ref=ref, credential=credential)


@router.get("/ledger")
def ledger(archive_no: str | None = Query(default=None), limit: int = Query(default=200, ge=1, le=1000)) -> dict[str, Any]:
    return vault.ledger(archive_no=archive_no, limit=limit)


@router.get("/usage-summary")
def usage_summary() -> dict[str, Any]:
    return vault.usage_summary()


@router.post("/checkouts")
def record_checkout(payload: CheckoutBody) -> dict[str, Any]:
    view = vault.resolve(payload.ref, actor=payload.actor or payload.consumer, record_open=True)
    return {"ok": True, "message": f"{payload.consumer} 领用记录已写入台账", "resolve": view}


@router.post("/intake")
async def intake_upload(
    request: Request,
    file_name: str = Query(...),
    feature_code: str = Query(...),
    archive_no: str | None = Query(default=None),
    source: str = Query(default="field_intake"),
    actor: str = Query(default="外业补报"),
) -> dict[str, Any]:
    data = await request.body()
    candidate = vault.receive_candidate(
        file_name=file_name,
        feature_code=feature_code,
        data=data,
        archive_no=archive_no,
        source=source,
        actor=actor,
    )
    return {"ok": candidate["status"] != "rejected_corrupt" and not candidate["status"].startswith("rejected"),
            "candidate": candidate}


@router.post("/migration/run")
def migration_run(payload: MigrateBody) -> dict[str, Any]:
    if payload.all or not payload.archive_no:
        return vault.migrate_all(
            simulate_failure_archive=payload.archive_no if payload.simulate_failure else None)
    return vault.migrate(payload.archive_no, simulate_failure=payload.simulate_failure)


@router.post("/migration/resume")
def migration_resume(payload: ResumeBody) -> dict[str, Any]:
    return vault.resume(payload.archive_no)


@router.post("/case-requests")
def case_request(payload: CaseRequestBody) -> dict[str, Any]:
    return vault.case_retrieval(payload.feature_code, requester=payload.requester)


@router.post("/photography/archive")
def photography_archive(payload: ArchiveBody) -> dict[str, Any]:
    return vault.photography_archive(
        ref=payload.ref,
        credential=payload.credential,
        archive_no=payload.archive_no,
        candidate_id=payload.candidate_id,
        new_archive_no=payload.new_archive_no,
        actor=payload.actor,
    )


@router.post("/scenario/report-supplement")
def scenario_report_supplement() -> dict[str, Any]:
    candidate = vault.scenario_report_supplement()
    return {"ok": True, "candidate": candidate}


@router.post("/scenario/inject-corrupt")
def scenario_inject_corrupt() -> dict[str, Any]:
    candidate = vault.scenario_inject_corrupt()
    return {"ok": False, "candidate": candidate,
            "message": "损坏文件已被核验拦截并隔离（这是演练预期结果）"}


@router.post("/scenario/walkthrough")
def scenario_walkthrough() -> dict[str, Any]:
    return vault.run_walkthrough()
