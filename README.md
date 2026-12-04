# 考古发掘资料管理系统

考古学家、发掘技师和文物修复师共同管理考古发掘探方，记录出土遗物遗存，鉴定修复后按发掘规程编制报告归档。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/views/ImageVaultView.vue     影像换库核验台（路由 /image-vault）
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装（含 image-vault.ts）
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/image_vault.py  图像换库核验专用接口
│   ├── app/image_vault/       换库核验领域层（夹具引导/PNG校验/凭据/迁移服务）
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   ├── app/store.py          内存数据仓库与示例数据
│   ├── data/image_vault/     FEAT-6620/IMG-6620 场景确定性夹具（旧 CSV、旧库、新库同名图、外业补件）
│   ├── scripts/verify_image_migration.py  端到端验收剧本（进程内 / --http 两种模式）
│   └── tests/test_image_vault.py        换库核验 unittest 场景
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 遗址登记 | `site_register` | 遗址档案 | 遗址编号、遗址名称、所属年代 |
| 探方布设 | `trench_layout` | 探方档案 | 探方编号、所属遗址、边长尺寸 |
| 地层记录 | `stratum_record` | 地层档案 | 所属探方、层位编号、土层描述 |
| 遗物登记 | `artifact_register` | 遗物档案 | 遗物编号、出土地点、出土层位 |
| 遗迹记录 | `feature_record` | 遗迹档案 | 遗迹编号、所属探方、遗迹类型 |
| 摄影记录 | `photography_log` | 照片档案 | 拍摄对象、拍摄类型、拍摄角度 |
| 绘图档案 | `drawing_archive` | 绘图记录 | 绘图编号、绘图对象、绘图类型 |
| 土样采集 | `soil_sample_tag` | 土样档案 | 样品编号、取样探方、取样层位 |
| 测年鉴定 | `dating_test` | 测年记录 | 送检样品、测年方法、测年结果 |
| 文物修复 | `restoration_record` | 修复档案 | 修复对象、病害类型、修复方法 |
| 保存环境 | `conservation_env` | 环境记录 | 保存空间、温度读数、湿度读数 |
| 陶器类型学 | `ceramic_typology` | 类型记录 | 器物编号、器型类型、纹饰描述 |
| 发掘日志 | `daily_journal` | 日志档案 | 发掘日期、所属探方、工作内容 |
| 测绘记录 | `survey_mapping` | 测绘数据 | 测绘对象、测绘方法、控制点数量 |
| 田野报告 | `field_report` | 报告档案 | 报告编号、所属遗址、报告章节 |
| 学术论文 | `academic_paper` | 论文档案 | 论文标题、研究遗址、作者团队 |
| 合作团队 | `cooperation_team` | 团队档案 | 团队名称、所属机构、参与人员 |
| 公众传播 | `public_outreach` | 传播资料 | 资料名称、传播主题、目标受众 |

## 图像换库核验（FEAT-6620 / IMG-6620 专项）

归档照片过去只在旧 CSV 里存着跨工作站绝对路径（如
`/ws-archaeo-01/old_photo_library/FEAT-6620/IMG-6620.png`）。本子系统把这类引用
迁移为「**归档号 + 遗迹绑定 + 内容 SHA-256 + 图像换库核验凭据（IVC1 HMAC 令牌）**」
的跨工作站可核验引用，并完整保留旧 CSV 的 `abs_path` 路径字段与旧引用版本。

演练数据（由 `app/image_vault/bootstrap.py` 确定性生成，位于
`backend/data/image_vault/`）：

| 材料 | 归档号 | 遗迹 | 内容哈希（前缀） | 角色 |
| --- | --- | --- | --- | --- |
| 旧库扫描 IMG-6620 | `IMG-6620` | `FEAT-6620` | `0a84fa06…`（H_A） | 编年表已领用的基准原件，迁移主照片 |
| 待修旧件 IMG-6619 | `IMG-6619` | `FEAT-6620` | `c8ed898e…`（H_D） | 霉斑待修，案卷取图须可回查 |
| 另一遗迹同名图 | `IMG-6621`（文件名同为 `IMG-6620.png`） | `FEAT-6621` | `32eb8202…`（H_C） | 同名异源碰撞，禁止文件名兜底 |
| 换库期外业补报同名图 | 候选 `CAND-001` → 归档 `IMG-6623` | `FEAT-6620` | `b49f946c…`（H_B） | 内容已核验、待归档补件 |
| 模拟损坏文件 | 候选 `CAND-002` | `FEAT-6620` | `76db205c…`（H_X） | 截断 PNG，核验拦截入隔离区 |

关键规则：

- **按身份取图，不按文件名**：引用支持归档号（`IMG-6620`）、旧绝对路径/后缀、
  `legacy://…`、`vault://img/IMG-6620@1`、`credential:<id>` 或 `IVC1.*` 令牌；
  直接拿文件名 `IMG-6620.png` 解析会返回 `filename_fallback_refused` 与同名证据。
- **未核实不能归档**：上传字节先做 PNG 分块/解压校验与 SHA-256 比对；损坏件进
  `runtime/image_vault/quarantine/`，摄影归档对其返回 `candidate_not_verifiable`。
- **失败同号续办、幂等去重**：迁移在切换阶段可注入失败；已核内容写入内容寻址对象库，
  凭据 ID 由 `VC-<归档号>-<哈希前12位>` 确定性派生，续办复用同一对象与凭据。
  「不同已用图」按 `(归档号, SHA-256)` 去重，失败副本、重复副本、未核新件都不计数。
- **两套流程共用凭据**：`POST /api/image-vault/case-requests`（遗迹案卷取图）返回的
  `shared_credential.token` 可直接交给 `POST /api/image-vault/photography/archive`
  （摄影整理归档）验签并确认归档。

主要接口（前缀 `/api/image-vault`）：

| 方法与路径 | 用途 |
| --- | --- |
| `GET /csv/legacy` | 旧 CSV 原文与行（含原样 `abs_path`） |
| `GET /resolve?ref=…` | 用旧引用/归档号/凭据解析当前可核验照片 |
| `GET /raw?ref=…` | 取图原始字节，响应头带 `X-Content-SHA256`、`X-Verified` |
| `GET /by-name?file_name=…` | 同名文件碰撞全景（旧 CSV/新库索引/收件） |
| `POST /intake?file_name=&feature_code=` | 原始字节上传收件（补件/损坏模拟走同一入口） |
| `POST /migration/run`、`POST /migration/resume` | 迁移（可 `simulate_failure`）与同号续办 |
| `POST /case-requests` | 案卷取图回查：实际照片/待修旧件/补件/拦截/碰撞 + 可用性矩阵 |
| `POST /photography/archive` | 共用凭据确认归档，或把已核验补件归档为新归档号 |
| `GET /archives/{no}/trace` | 旧编号回查：CSV 路径、引用版本链、迁移尝试、领用台账 |
| `GET /verify?ref=…&credential=…` | 哈希/图像/凭据签名/遗迹绑定全项复核 |
| `GET /ledger`、`GET /usage-summary` | 全链路台账与去重计数 |
| `POST /scenario/walkthrough` | 服务端一键重演九步剧本 |
| `POST /reset` | 清空运行态并重建初始台账（夹具不动） |

### 验收方式

```bash
# 1) 单元/场景测试（标准库 unittest，临时运行态）
cd backend && .venv/bin/python -m unittest discover -s tests -v

# 2) 端到端剧本：进程内直驱领域服务（默认隔离临时目录，66 项断言）
.venv/bin/python scripts/verify_image_migration.py

# 3) 启动后端后走真实 HTTP（65 项断言，含原始字节哈希）
./run.sh                      # 另开终端
.venv/bin/python scripts/verify_image_migration.py --http http://127.0.0.1:8000

# 或 make verify-vault 依次跑测试与进程内剧本
```

前端启动后访问 `http://127.0.0.1:5173/image-vault`（侧边栏「影像换库核验」），
页面提供分步按钮（旧引用打开 → 补传同名图 → 模拟损坏 → 换库失败 → 同号续办 →
案卷取图 → 共用凭据归档 → 恢复核验）与「一键重演全流程」报告、CSV、图片、回查链和台账。

运行态（`backend/runtime/image_vault/`：`state.json`、内容对象、收件箱、隔离区）
可随时用 `POST /api/image-vault/reset` 或删除该目录重建；夹具目录
`backend/data/image_vault/` 由引导脚本确定性生成，删除后服务启动或验收脚本会重建。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
