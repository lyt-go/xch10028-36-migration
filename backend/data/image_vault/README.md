# 图像换库核验场景夹具

本目录由 `app/image_vault/bootstrap.py` 确定性生成，可删除后由服务启动或
`python scripts/verify_image_migration.py` 重建。

- `legacy_csv/photo_archive_legacy.csv`：旧归档 CSV，`abs_path` 保留旧工作站
  绝对路径，迁移时只增不改；
- `old_library/`：导入的旧库扫描字节，SHA-256 与 CSV 一致；
- `new_library/FEAT-6621/IMG-6620.png`：另一遗迹的同名图（哈希 H_C），
  用于验证同名文件不能兜底领错图；
- `field_intake/FEAT-6620/IMG-6620.png`：换库期间外业补报的同名补件（H_B）。
