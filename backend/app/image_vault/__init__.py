"""图像换库核验子系统。

把过去只存绝对路径的归档照片迁移为「归档号 + 遗迹绑定 + 内容哈希 + 换库核验凭据」
的跨工作站可核验引用。旧 CSV 的路径字段原样保留，旧引用在新库迁移后仍可回查
实际领用情况；案卷取图与摄影整理归档共用同一套核验凭据与解析规则。

模块划分：
- ``pngkit``       纯标准库 PNG 样件生成与解码校验；
- ``credentials``  图像换库核验凭据（IVC1 令牌）签发与验签；
- ``bootstrap``    旧 CSV / 旧库 / 新库同名图 / 外业补件等确定性夹具；
- ``service``      迁移、解析、取图、案卷回查、归档、台账等领域逻辑。
"""

from app.image_vault.service import ImageVaultService, VaultError, vault

__all__ = ["ImageVaultService", "VaultError", "vault"]
