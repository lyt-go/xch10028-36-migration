"""图像换库核验凭据（Image Vault Credential，IVC1）。

凭据把「归档号 / 遗迹编号 / 内容 SHA-256 / 旧 CSV 绝对路径字段 / CSV 指纹」
绑定为一份自描述载荷，并用换库核验台的共享密钥做 HMAC-SHA256 签名。
遗迹案卷取图与摄影整理归档调用同一个签发/验签入口，因此跨工作站、跨流程
都能用同一份凭据核对「拿到的图是不是原遗迹那张」。

令牌格式：``IVC1.<base64url(payload_json)>.<base64url(hmac_sha256)>``
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

CREDENTIAL_PREFIX = "IVC1"
ISSUER = "image-vault-switch-verifier"


class CredentialError(ValueError):
    """凭据缺失、篡改或绑定不一致。"""


def b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def credential_id_for(archive_no: str, content_sha256: str) -> str:
    """凭据 ID 由归档号与内容哈希确定性派生。

    换库失败后续办同一归档号、同一已核副本时，得到的是同一个凭据 ID，
    从标识层面保证不会把已核副本当成另一张图。
    """
    return f"VC-{archive_no}-{content_sha256[:12].upper()}"


def canonical_payload(payload: dict[str, Any]) -> bytes:
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def issue_token(secret: str, payload: dict[str, Any]) -> str:
    payload = dict(payload)
    payload.setdefault("v", 1)
    payload.setdefault("iss", ISSUER)
    payload.setdefault("iat", int(time.time()))
    body = b64url_encode(canonical_payload(payload))
    signature = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return f"{CREDENTIAL_PREFIX}.{body}.{b64url_encode(signature)}"


def verify_token(secret: str, token: str) -> dict[str, Any]:
    """验签并返回载荷；任何异常都包装为 :class:`CredentialError`。"""
    if not isinstance(token, str) or token.count(".") != 2:
        raise CredentialError("凭据格式不正确")
    prefix, body, signature_text = token.split(".")
    if prefix != CREDENTIAL_PREFIX:
        raise CredentialError(f"未知凭据版本：{prefix}")
    try:
        provided = b64url_decode(signature_text)
    except Exception as exc:  # noqa: BLE001
        raise CredentialError("凭据签名编码损坏") from exc
    expected = hmac.new(
        secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256
    ).digest()
    if not hmac.compare_digest(provided, expected):
        raise CredentialError("凭据签名校验失败：凭据可能被篡改或来自其他核验台")
    try:
        payload = json.loads(b64url_decode(body).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise CredentialError("凭据载荷无法解析") from exc
    if payload.get("iss") != ISSUER:
        raise CredentialError("凭据签发方不被信任")
    return payload


def check_binding(
    payload: dict[str, Any],
    *,
    archive_no: str,
    feature_code: str,
    content_sha256: str,
    legacy_path: str | None = None,
) -> list[str]:
    """核对凭据载荷与当前解析到的归档绑定，返回不一致项列表（空=一致）。"""
    mismatches: list[str] = []
    if payload.get("archive_no") != archive_no:
        mismatches.append(
            f"归档号不一致：凭据={payload.get('archive_no')}，当前={archive_no}")
    if payload.get("feature_code") != feature_code:
        mismatches.append(
            f"遗迹绑定不一致：凭据={payload.get('feature_code')}，当前={feature_code}")
    if payload.get("sha256") != content_sha256:
        mismatches.append("内容哈希不一致：取到的字节不是凭据绑定的那张图")
    if legacy_path is not None and payload.get("legacy_path") != legacy_path:
        mismatches.append("旧 CSV 绝对路径字段与凭据绑定不一致")
    return mismatches
