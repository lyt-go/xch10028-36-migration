<template>
  <section class="vault-page" data-testid="image-vault-view">
    <header class="page-head">
      <div>
        <h2>影像换库核验台</h2>
        <p class="page-desc">
          FEAT-6620 / IMG-6620 演练：把只存绝对路径的归档照片迁移为
          「归档号 + 遗迹绑定 + SHA-256 + 图像换库核验凭据」的跨工作站可核验引用；
          旧 CSV 路径字段原样保留，同名文件不靠文件名兜底。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" type="button" :disabled="busy" @click="resetAll">重置场景</button>
        <button class="btn primary" type="button" :disabled="busy" @click="runWalkthrough">一键重演全流程</button>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">归档号</span>
        <strong class="stat-value">{{ snapshot?.archives?.length ?? '—' }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">迁移完成 / 失败 / 旧引用</span>
        <strong class="stat-value">{{ statusCounts.completed ?? 0 }} / {{ statusCounts.failed ?? 0 }} / {{ statusCounts.legacy_only ?? 0 }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">台账事件</span>
        <strong class="stat-value">{{ usage?.ledger_event_count ?? '—' }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">不同已用图（去重）</span>
        <strong class="stat-value accent">{{ usage?.distinct_used_image_count ?? '—' }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">收件候选 / 拦截</span>
        <strong class="stat-value">{{ candidateTotal }} / {{ rejectedTotal }}</strong>
      </article>
    </div>

    <section v-if="walkReport" class="card walk-report">
      <h3>
        一键演练结果
        <span class="walk-verdict" :class="walkReport.ok ? 'ok' : 'fail'">
          {{ walkReport.ok ? `全部 ${walkReport.steps.length} 步通过` : '存在失败步骤' }}
        </span>
      </h3>
      <ol class="walk-steps">
        <li v-for="step in walkReport.steps" :key="step.id" :class="step.ok ? 'ok' : 'fail'">
          <span class="step-mark">{{ step.ok ? '✓' : '✕' }}</span>
          <div>
            <strong>{{ step.title }}</strong>
            <p>{{ step.detail }}</p>
          </div>
        </li>
      </ol>
    </section>

    <section class="card console-card">
      <h3>分步办理（对应验收剧本）</h3>
      <div class="action-grid">
        <button class="btn" type="button" :disabled="busy" @click="openOldRef">① 旧引用打开 IMG-6620</button>
        <button class="btn" type="button" :disabled="busy" @click="uploadSupplement">② 外业补报同名图</button>
        <button class="btn" type="button" :disabled="busy" @click="injectCorrupt">③ 模拟损坏文件</button>
        <label class="btn upload-btn" :class="{ disabled: busy }">
          ④ 上传本地同名文件
          <input type="file" accept="image/*" hidden :disabled="busy" @change="onFilePick" />
        </label>
        <button class="btn warn" type="button" :disabled="busy" @click="runFailMigration">⑤ 执行换库（模拟失败）</button>
        <button class="btn primary" type="button" :disabled="busy" @click="runResume">⑥ 同一归档号续办</button>
        <button class="btn" type="button" :disabled="busy" @click="loadCase">⑦ 遗迹案卷取图</button>
        <button class="btn primary" type="button" :disabled="busy" @click="doArchivePrimary">⑧ 摄影归档（共用凭据）</button>
        <button class="btn" type="button" :disabled="busy" @click="doArchiveSupplement">⑨ 归档补件（新归档号）</button>
        <button class="btn" type="button" :disabled="busy" @click="verifyOriginal">⑩ 恢复后核验原件</button>
        <button class="btn ghost" type="button" :disabled="busy" @click="loadTrace()">旧编号回查</button>
        <button class="btn ghost" type="button" :disabled="busy" @click="loadCsv">查回旧 CSV</button>
      </div>
      <div v-if="busyText" class="busy-line"><span class="spinner" />{{ busyText }}</div>
      <div v-if="error" class="error-box">
        <strong>操作被核验拦截：</strong>{{ error }}
      </div>
      <pre v-if="logLines.length" class="terminal-log">{{ logLines.join('\n') }}</pre>
    </section>

    <div class="vault-grid">
      <section class="card viewer-card">
        <h3>取图与核验</h3>
        <div class="ref-bar">
          <input v-model="refInput" placeholder="归档号 / 旧绝对路径 / legacy:// / IVC1 凭据" @keyup.enter="openRefInput" />
          <button class="btn primary" type="button" :disabled="busy" @click="openRefInput">解析引用</button>
        </div>
        <div v-if="current" class="viewer">
          <div class="img-frame">
            <img v-if="!imgError" :src="currentImageUrl" :alt="`${current.archive_no} 照片`" @error="imgError = true" />
            <div v-else class="img-broken">图片字节加载失败：引用未通过内容核验</div>
          </div>
          <dl class="meta-grid">
            <dt>归档号</dt>
            <dd><strong>{{ current.archive_no }}</strong></dd>
            <dt>所属遗迹</dt>
            <dd>{{ current.feature_code }} · {{ current.feature_name }}</dd>
            <dt>引用版本</dt>
            <dd>{{ current.reference_kind }}</dd>
            <dd class="mono ref-value">{{ current.reference }}</dd>
            <dt>旧 CSV 路径字段</dt>
            <dd class="mono path-value">{{ current.legacy_abs_path || '（补件无旧工作站路径）' }}</dd>
            <dt>SHA-256</dt>
            <dd class="mono hash-value">{{ current.sha256 }}</dd>
            <dt>核验结果</dt>
            <dd>
              <span class="badge" :class="current.content_verified ? 'ok' : 'bad'">
                {{ current.content_verified ? '哈希一致 · 图像可解码' : '核验未通过' }}
              </span>
              <span class="muted small">字节来源：{{ current.verification?.source }}</span>
            </dd>
            <dt>核验凭据</dt>
            <dd class="mono small">{{ current.credential_id || '—' }}</dd>
          </dl>
        </div>
        <div v-else class="empty-state">
          用旧引用打开编年表照片；迁移前后均可解析，系统按归档号+遗迹+哈希定位，不按文件名兜底。
        </div>
      </section>

      <section class="card csv-card">
        <h3>旧归档 CSV（路径字段只读保留）
          <button class="link" type="button" @click="loadCsv">刷新</button>
        </h3>
        <div class="table-scroll csv-scroll">
          <table class="data-table">
            <thead>
              <tr>
                <th>归档号</th><th>遗迹</th><th>文件名</th><th class="path-col">abs_path（旧工作站绝对路径）</th>
                <th>SHA-256</th><th>归档状态</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in csvRows" :key="row.archive_no" :class="{ highlight: row.archive_no === 'IMG-6620' }">
                <td><button class="link" type="button" @click="focusArchive(row.archive_no)">{{ row.archive_no }}</button></td>
                <td>{{ row.feature_code }}</td>
                <td>{{ row.file_name }}</td>
                <td class="mono path-cell">{{ row.abs_path }}</td>
                <td class="mono hash-cell">{{ short(row.sha256) }}</td>
                <td>{{ row.archive_state }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </div>

    <section v-if="caseBundle" class="card case-card">
      <h3>遗迹案卷取图回查 · {{ caseBundle.feature.feature_code }} {{ caseBundle.feature.feature_name }}</h3>
      <p class="guard-line">
        解析依据：{{ caseBundle.resolution_basis }}。
        同名文件兜底：
        <strong :class="caseBundle.guard.filename_fallback_used ? 'text-bad' : 'text-ok'">
          {{ caseBundle.guard.filename_fallback_used ? '已使用（错误）' : '未使用' }}
        </strong>
        ；同名命中 {{ caseBundle.guard.same_name_hits }} 处，排除另一遗迹同名图
        {{ caseBundle.guard.foreign_hits_excluded }} 处。
      </p>
      <div class="case-groups">
        <div v-for="column in caseColumns" :key="column.key" class="case-col">
          <h4>{{ column.title }} <span class="count">{{ column.items.length }}</span></h4>
          <div
            v-for="item in column.items"
            :key="item.archive_no || item.candidate_id"
            class="case-item"
            :class="item.direct_use ? 'usable' : 'blocked'"
          >
            <div class="thumb">
              <img
                v-if="item.image_url && item.content_verified !== false"
                :src="item.image_url"
                :alt="item.label || item.file_name"
                loading="lazy"
              />
              <div v-else class="thumb-fallback">🚫</div>
            </div>
            <div class="case-info">
              <div class="case-title">
                {{ item.label || column.fallbackLabel }}
                <span class="badge" :class="item.direct_use ? 'ok' : 'bad'">
                  {{ item.direct_use ? '可直接使用' : '不可直接用' }}
                </span>
              </div>
              <div class="mono small">
                {{ item.archive_no || item.candidate_id }} · {{ item.feature_code }} · {{ item.file_name }}
              </div>
              <div class="small muted">{{ item.use_reason || item.reason || item.status }}</div>
              <div class="mono tiny hash">{{ short(item.sha256) }}</div>
            </div>
          </div>
          <div v-if="!column.items.length" class="empty-state small">暂无</div>
        </div>
      </div>
    </section>

    <div class="vault-grid bottom-grid">
      <section v-if="traceData" class="card trace-card">
        <h3>旧编号回查 · {{ traceData.archive_no }}
          <button class="link" type="button" @click="loadTrace(traceData.archive_no)">刷新</button>
        </h3>
        <dl class="trace-chain">
          <div v-for="version in traceData.reference_chain" :key="version.version" class="chain-row">
            <dt>{{ version.version }}</dt>
            <dd>
              <div class="mono small ref-value">{{ version.ref || '—' }}</div>
              <div class="muted small">
                {{ version.note }}<span v-if="version.status">（状态：{{ version.status }}）</span>
              </div>
            </dd>
          </div>
        </dl>
        <h4>迁移尝试（失败后同号续办留痕）</h4>
        <ul class="attempts">
          <li v-for="attempt in traceData.migration.attempts" :key="attempt.run" :class="attempt.outcome">
            第 {{ attempt.run }} 次：{{ attempt.outcome === 'completed' ? '成功' : '失败' }}
            <span v-for="stage in attempt.stages" :key="stage.stage" class="stage" :class="{ ok: stage.ok }">
              {{ stage.stage }}{{ stage.ok ? '✓' : '✕' }}
            </span>
          </li>
          <li v-if="!traceData.migration.attempts.length" class="muted small">尚未执行迁移</li>
        </ul>
        <h4>实际领用 / 办理事件</h4>
        <div class="table-scroll">
          <table class="data-table compact">
            <thead>
              <tr><th>#</th><th>时间</th><th>事件</th><th>行为方</th><th>哈希</th><th>说明</th></tr>
            </thead>
            <tbody>
              <tr v-for="event in traceData.usage_events" :key="event.seq">
                <td>{{ event.seq }}</td>
                <td class="small">{{ event.ts }}</td>
                <td>{{ eventLabel(event.type) }}</td>
                <td class="small">{{ event.actor || '—' }}</td>
                <td class="mono tiny">{{ short(event.sha256) }}</td>
                <td class="small event-detail">{{ event.detail }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="card ledger-card">
        <h3>领用台账与去重计数
          <button class="link" type="button" @click="loadLedger">刷新</button>
        </h3>
        <div class="usage-cards" v-if="usage">
          <div class="usage-card"><span>台账事件</span><strong>{{ usage.ledger_event_count }}</strong></div>
          <div class="usage-card"><span>不同已用图</span><strong class="accent">{{ usage.distinct_used_image_count }}</strong></div>
          <div class="usage-card"><span>迁移尝试</span><strong>{{ usage.migration_attempt_total }}</strong></div>
          <div class="usage-card"><span>已归档号</span><strong>{{ usage.archived_archive_numbers.length }}</strong></div>
        </div>
        <p class="rule-note">{{ usage?.rule }}</p>
        <div class="table-scroll ledger-scroll">
          <table class="data-table compact">
            <thead>
              <tr><th>#</th><th>事件</th><th>归档号</th><th>行为方</th><th>说明</th></tr>
            </thead>
            <tbody>
              <tr v-for="event in ledgerItems" :key="event.seq">
                <td>{{ event.seq }}</td>
                <td>{{ eventLabel(event.type) }}</td>
                <td>{{ event.archive_no || '—' }}</td>
                <td class="small">{{ event.actor || '—' }}</td>
                <td class="small event-detail">{{ event.detail }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { vaultApi, rawImageUrl } from '@/api/image-vault'

const busy = ref(false)
const busyText = ref('')
const error = ref('')
const logLines = ref<string[]>([])

const snapshot = ref<any>(null)
const usage = ref<any>(null)
const csvRows = ref<any[]>([])
const ledgerItems = ref<any[]>([])
const current = ref<any>(null)
const imgError = ref(false)
const refInput = ref('IMG-6620')
const caseBundle = ref<any>(null)
const traceData = ref<any>(null)
const walkReport = ref<any>(null)

const statusCounts = computed<Record<string, number>>(() => snapshot.value?.migration_status_counts ?? {})
const candidateTotal = computed(() => Object.values(snapshot.value?.candidate_status_counts ?? {}).reduce((a: number, b: any) => a + Number(b), 0))
const rejectedTotal = computed(() => Number(snapshot.value?.candidate_status_counts?.rejected_corrupt ?? 0)
  + Number(snapshot.value?.candidate_status_counts?.rejected_feature_mismatch ?? 0))

const currentImageUrl = computed(() => (current.value?.image_url ? rawImageUrl(current.value.reference, Date.now()) : ''))

const caseColumns = computed(() => {
  const groups = caseBundle.value?.groups ?? {}
  return [
    { key: 'actual_photos', title: '实际照片（可直接使用）', items: groups.actual_photos ?? [], fallbackLabel: '案卷实际照片' },
    { key: 'repair_pending_old', title: '待修旧件', items: groups.repair_pending_old ?? [], fallbackLabel: '待修旧件' },
    { key: 'supplements', title: '补件（准备纳入归档）', items: groups.supplements ?? [], fallbackLabel: '补件' },
    { key: 'rejected', title: '损坏/拦截件（不可归档）', items: groups.rejected ?? [], fallbackLabel: '拦截件' },
    { key: 'excluded_collisions', title: '同名碰撞排除', items: groups.excluded_collisions ?? [], fallbackLabel: '碰撞件' },
  ]
})

const EVENT_LABELS: Record<string, string> = {
  checkout: '领用',
  reference_open: '旧引用打开',
  upload_received: '补件收件',
  upload_rejected: '损坏拒收',
  migration_stage: '迁移阶段',
  migration_failed: '换库失败',
  migration_completed: '换库完成',
  migration_replay: '幂等重放',
  case_retrieval: '案卷取图',
  archive_confirmed: '摄影归档',
  archive_replay: '归档重放',
  supplement_archived: '补件归档',
  reference_verified: '原件核验',
}

function eventLabel(type: string): string {
  return EVENT_LABELS[type] ?? type
}

function short(value?: string | null): string {
  return value ? `${value.slice(0, 12)}…` : '—'
}

function log(line: string): void {
  const ts = new Date().toLocaleTimeString('zh-CN', { hour12: false })
  logLines.value.push(`[${ts}] ${line}`)
  if (logLines.value.length > 120) logLines.value.splice(0, logLines.value.length - 120)
}

async function withBusy(text: string, fn: () => Promise<void>): Promise<void> {
  if (busy.value) return
  busy.value = true
  busyText.value = text
  error.value = ''
  try {
    await fn()
  } catch (exc) {
    const message = exc instanceof Error ? exc.message : String(exc)
    error.value = message
    log(`✕ ${text}失败：${message}`)
  } finally {
    busy.value = false
    busyText.value = ''
    await refreshState()
  }
}

async function refreshState(): Promise<void> {
  try {
    const [snap, use, ledger] = await Promise.all([
      vaultApi.snapshot(),
      vaultApi.usage(),
      vaultApi.ledger(),
    ])
    snapshot.value = snap
    usage.value = use
    ledgerItems.value = ledger.items ?? []
  } catch (exc) {
    log(`状态刷新失败：${exc instanceof Error ? exc.message : exc}`)
  }
}

async function loadCsv(): Promise<void> {
  await withBusy('查回旧 CSV', async () => {
    const data = await vaultApi.legacyCsv()
    csvRows.value = data.rows ?? []
    log(`旧 CSV 已查回：${csvRows.value.length} 行，SHA-256=${short(data.sha256)}；abs_path 字段原样保留`)
  })
}

async function loadLedger(): Promise<void> {
  const data = await vaultApi.ledger()
  ledgerItems.value = data.items ?? []
}

async function openRef(ref: string, actor?: string): Promise<void> {
  const view = await vaultApi.resolve(ref, { actor, recordOpen: Boolean(actor) })
  current.value = view
  imgError.value = false
  refInput.value = ref
  log(`解析引用 ${ref} → ${view.archive_no}/${view.feature_code}，哈希 ${short(view.sha256)}，核验通过`)
}

function openOldRef(): Promise<void> {
  return withBusy('用旧引用打开编年表照片', async () => {
    await openRef('IMG-6620', '编年表')
  })
}

function openRefInput(): Promise<void> {
  const ref = refInput.value.trim()
  if (!ref) return Promise.resolve()
  return withBusy(`解析引用 ${ref}`, async () => {
    await openRef(ref)
  })
}

function focusArchive(archiveNo: string): void {
  refInput.value = archiveNo
  void openRefInput()
}

function uploadSupplement(): Promise<void> {
  return withBusy('外业补报同名图', async () => {
    const result = await vaultApi.reportSupplement()
    const candidate = result.candidate
    log(`外业补件 ${candidate.candidate_id}（${candidate.file_name}）：${candidate.status}，哈希 ${short(candidate.sha256)}`)
  })
}

function injectCorrupt(): Promise<void> {
  return withBusy('模拟损坏文件', async () => {
    const result = await vaultApi.injectCorrupt()
    const candidate = result.candidate
    log(`损坏模拟件 ${candidate.candidate_id}：${candidate.status}（${candidate.reason}），已隔离不可归档`)
  })
}

function onFilePick(event: Event): void {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  void withBusy(`上传本地文件 ${file.name}`, async () => {
    const result = await vaultApi.uploadIntake(file, {
      featureCode: 'FEAT-6620',
      archiveNo: 'IMG-6620',
      source: 'browser_upload',
      actor: '工作台上传',
    })
    const candidate = result.candidate
    log(`本地文件 ${file.name}（${file.size} 字节）→ ${candidate.candidate_id}：${candidate.status}${candidate.reason ? `（${candidate.reason}）` : ''}`)
  }).finally(() => {
    input.value = ''
  })
}

function runFailMigration(): Promise<void> {
  return withBusy('执行换库并注入失败', async () => {
    const result = await vaultApi.migrate('IMG-6620', true)
    log(`第 ${result.run ?? 1} 次迁移结果：${result.status}；${result.message ?? ''}；凭据 ${result.credential?.credential_id}`)
  })
}

function runResume(): Promise<void> {
  return withBusy('同一归档号续办', async () => {
    const result = await vaultApi.resume('IMG-6620')
    log(`续办结果：${result.status}（第 ${result.run} 次尝试）；凭据复用 ${result.credential?.credential_id}；${result.message ?? ''}`)
    await openRef('IMG-6620')
  })
}

async function loadCase(): Promise<void> {
  await withBusy('遗迹案卷取图', async () => {
    caseBundle.value = await vaultApi.caseRequest('FEAT-6620', '遗迹案卷')
    const b = caseBundle.value
    log(`案卷取图回查：实际照片 ${b.groups.actual_photos.length}、待修旧件 ${b.groups.repair_pending_old.length}、补件 ${b.groups.supplements.length}、拦截 ${b.groups.rejected.length}；同名兜底未使用`)
    await openRef('IMG-6620')
  })
}

function doArchivePrimary(): Promise<void> {
  return withBusy('摄影整理归档（共用凭据）', async () => {
    if (!caseBundle.value?.shared_credential?.token) {
      caseBundle.value = await vaultApi.caseRequest('FEAT-6620', '遗迹案卷')
    }
    const token = caseBundle.value.shared_credential.token
    const result = await vaultApi.photographyArchive({ archive_no: 'IMG-6620', credential: token })
    log(`IMG-6620 摄影归档：${result.action}（幂等=${result.idempotent}），凭据 ${result.credential?.credential_id}，核验 overall=${result.verification?.overall}`)
  })
}

function doArchiveSupplement(): Promise<void> {
  return withBusy('归档待纳入补件', async () => {
    if (!caseBundle.value) {
      caseBundle.value = await vaultApi.caseRequest('FEAT-6620', '遗迹案卷')
    }
    const pending = (caseBundle.value.groups.supplements ?? []).find(
      (item: any) => item.category === 'supplement_pending_archive' && item.candidate_id,
    )
    if (!pending) {
      // 可能已经归档：刷新案卷包后找已归档补件
      caseBundle.value = await vaultApi.caseRequest('FEAT-6620', '遗迹案卷')
      const archived = (caseBundle.value.groups.supplements ?? []).find((item: any) => item.category === 'supplement_archived')
      if (archived) {
        log(`补件此前已归档为 ${archived.archived_archive_no}，无需重复办理`)
        return
      }
      throw new Error('没有找到正准备纳入归档的已核验补件，请先执行「② 外业补报同名图」')
    }
    const result = await vaultApi.photographyArchive({ candidate_id: pending.candidate_id, actor: '摄影整理归档' })
    log(`补件 ${pending.candidate_id} 归档为 ${result.archive?.archive_no}（关联 ${result.archive?.supplement_of}）`)
    caseBundle.value = await vaultApi.caseRequest('FEAT-6620', '遗迹案卷')
  })
}

function verifyOriginal(): Promise<void> {
  return withBusy('恢复后核验原件', async () => {
    const check = await vaultApi.verify('IMG-6620')
    log(`原件复核 overall=${check.overall}：CSV哈希=${check.csv_hash_match}，图像解码=${check.image_decodable}，凭据签名=${check.credential_signature_valid}，绑定一致=${check.credential_binding_match}`)
    await openRef('IMG-6620')
  })
}

function loadTrace(archiveNo = 'IMG-6620'): Promise<void> {
  return withBusy(`旧编号回查 ${archiveNo}`, async () => {
    traceData.value = await vaultApi.trace(archiveNo)
    log(`回查 ${archiveNo}：引用版本 ${traceData.value.reference_chain.length} 个，迁移尝试 ${traceData.value.migration.attempts.length} 次，领用事件 ${traceData.value.usage_events.length} 条`)
  })
}

function resetAll(): Promise<void> {
  return withBusy('重置场景运行态', async () => {
    await vaultApi.reset()
    walkReport.value = null
    caseBundle.value = null
    traceData.value = null
    current.value = null
    csvRows.value = []
    logLines.value = []
    await loadCsv()
    log('场景已重置：旧 CSV 与夹具不变，运行台账回到初始（含编年表 IMG-6620 领用记录）')
  })
}

function runWalkthrough(): Promise<void> {
  return withBusy('一键重演全流程', async () => {
    walkReport.value = await vaultApi.walkthrough()
    log(`一键演练完成：${walkReport.value.ok ? '全部步骤通过' : '存在失败'}（${walkReport.value.steps.length} 步）`)
    const [csv, bundle, trace] = await Promise.all([
      vaultApi.legacyCsv(),
      vaultApi.caseRequest('FEAT-6620', '遗迹案卷'),
      vaultApi.trace('IMG-6620'),
    ])
    csvRows.value = csv.rows ?? []
    caseBundle.value = bundle
    traceData.value = trace
    await openRef('IMG-6620')
  })
}

onMounted(async () => {
  await loadCsv()
  await refreshState()
  try {
    await openRef('IMG-6620', '编年表')
  } catch {
    // 初始状态下服务可能尚未就绪，用户可手动点击
  }
})
</script>

<style scoped>
.vault-page { display: flex; flex-direction: column; gap: 16px; }
.card { background: #fff; border: 1px solid var(--border, #cfdbd5); border-radius: 12px; padding: 16px 18px; }
.card h3 { margin: 0 0 12px; font-size: 17px; color: #163e32; display: flex; align-items: center; gap: 10px; }
.page-actions { display: flex; gap: 10px; flex-wrap: wrap; }
.btn.warn { border-color: #b45309; color: #92400e; background: #fff7ed; }
.btn.warn:hover { background: #ffedd5; }
.accent { color: #175849; }
.text-ok { color: #15803d; }
.text-bad { color: #b42318; }
.small { font-size: 12px; }
.tiny { font-size: 11px; }
.muted { color: var(--muted, #50665e); }
.mono { font-family: "IBM Plex Mono", ui-monospace, SFMono-Regular, Menlo, monospace; word-break: break-all; }

.walk-report { border-left: 4px solid #175849; }
.walk-verdict { font-size: 12px; padding: 3px 10px; border-radius: 999px; font-weight: 700; }
.walk-verdict.ok { background: #dcfce7; color: #166534; }
.walk-verdict.fail { background: #fee2e2; color: #991b1b; }
.walk-steps { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 8px; }
.walk-steps li { display: flex; gap: 10px; padding: 10px 12px; border-radius: 8px; background: #f6f8f5; border: 1px solid #e3ebe5; }
.walk-steps li.fail { background: #fef2f2; border-color: #fecaca; }
.step-mark { flex: 0 0 22px; height: 22px; border-radius: 50%; display: grid; place-items: center; font-weight: 700; color: #fff; background: #15803d; }
.walk-steps li.fail .step-mark { background: #b91c1c; }
.walk-steps p { margin: 2px 0 0; font-size: 12px; color: #50665e; line-height: 1.55; }

.console-card .action-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 10px; }
.action-grid .btn { min-height: 42px; text-align: left; justify-content: flex-start; }
.upload-btn { display: inline-flex; align-items: center; justify-content: center; cursor: pointer; text-align: center; }
.upload-btn.disabled { opacity: 0.58; cursor: wait; }
.busy-line { margin-top: 10px; font-size: 13px; color: #175849; display: flex; align-items: center; gap: 8px; }
.spinner { width: 14px; height: 14px; border: 2px solid #b9cfc2; border-top-color: #175849; border-radius: 50%; animation: vault-spin 0.8s linear infinite; }
@keyframes vault-spin { to { transform: rotate(360deg); } }
.error-box { margin-top: 10px; padding: 10px 12px; border-radius: 8px; background: #fef2f2; border: 1px solid #fecaca; color: #991b1b; font-size: 13px; line-height: 1.6; }
.terminal-log { margin: 12px 0 0; padding: 12px 14px; background: #1e293b; color: #d7f0e2; border-radius: 8px; font-family: "IBM Plex Mono", ui-monospace, monospace; font-size: 12px; line-height: 1.7; max-height: 220px; overflow-y: auto; white-space: pre-wrap; }

.vault-grid { display: grid; grid-template-columns: minmax(0, 1.05fr) minmax(0, 1fr); gap: 16px; align-items: start; }
.bottom-grid { grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr); }
@media (max-width: 1100px) { .vault-grid, .bottom-grid { grid-template-columns: 1fr; } }

.ref-bar { display: flex; gap: 8px; margin-bottom: 12px; }
.ref-bar input { flex: 1; min-width: 0; font: inherit; border: 1px solid #9eafa4; border-radius: 6px; padding: 8px 10px; }
.viewer { display: grid; grid-template-columns: minmax(0, 220px) minmax(0, 1fr); gap: 14px; }
@media (max-width: 720px) { .viewer { grid-template-columns: 1fr; } }
.img-frame { border: 1px solid #cfdbd5; border-radius: 8px; overflow: hidden; background: #eef2ee; min-height: 160px; display: grid; place-items: center; }
.img-frame img { width: 100%; height: auto; display: block; image-rendering: auto; }
.img-broken { padding: 24px; color: #b42318; font-size: 13px; text-align: center; }
.meta-grid { display: grid; grid-template-columns: 92px minmax(0, 1fr); gap: 6px 10px; margin: 0; font-size: 13px; }
.meta-grid dt { color: var(--muted, #50665e); font-size: 12px; padding-top: 2px; }
.meta-grid dd { margin: 0; min-width: 0; }
.ref-value { font-size: 11px; color: #175849; }
.path-value { font-size: 11px; }
.hash-value { font-size: 11px; color: #344e40; }
.badge { display: inline-block; padding: 2px 9px; border-radius: 999px; font-size: 12px; font-weight: 700; margin-right: 6px; }
.badge.ok { background: #dcfce7; color: #166534; }
.badge.bad { background: #fee2e2; color: #991b1b; }

.csv-scroll { max-height: 420px; }
.path-col { min-width: 220px; }
.path-cell { font-size: 11px; color: #344e40; }
.hash-cell { font-size: 11px; }
.data-table tr.highlight { background: #f1f7ec; }
.data-table tr.highlight td:first-child { box-shadow: inset 3px 0 #708c70; }
.compact th, .compact td { padding: 7px 9px; font-size: 12px; }
.event-detail { max-width: 320px; }

.guard-line { font-size: 13px; color: #50665e; line-height: 1.7; margin: 0 0 14px; }
.case-groups { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 14px; }
.case-col h4 { margin: 0 0 8px; font-size: 14px; color: #344e40; display: flex; align-items: center; gap: 8px; }
.count { background: #e6ede7; color: #344e40; border-radius: 999px; font-size: 12px; padding: 1px 9px; }
.case-item { display: flex; gap: 10px; border: 1px solid #e0e8e2; border-radius: 10px; padding: 10px; margin-bottom: 8px; background: #fbfdfb; }
.case-item.usable { border-left: 4px solid #15803d; }
.case-item.blocked { border-left: 4px solid #b42318; background: #fdf7f6; }
.thumb { flex: 0 0 76px; width: 76px; height: 58px; border-radius: 6px; overflow: hidden; border: 1px solid #d8e2db; background: #eef2ee; display: grid; place-items: center; }
.thumb img { width: 100%; height: 100%; object-fit: cover; }
.thumb-fallback { font-size: 24px; }
.case-info { min-width: 0; display: flex; flex-direction: column; gap: 3px; }
.case-title { font-size: 13px; font-weight: 700; color: #192e27; display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }

.trace-chain { margin: 0 0 12px; }
.chain-row { display: grid; grid-template-columns: 190px minmax(0, 1fr); gap: 10px; padding: 8px 0; border-bottom: 1px dashed #d8e2db; }
.chain-row dt { font-size: 12px; color: #50665e; font-weight: 700; }
.chain-row dd { margin: 0; }
.attempts { list-style: none; margin: 0 0 14px; padding: 0; display: flex; flex-direction: column; gap: 6px; }
.attempts li { font-size: 12px; padding: 8px 10px; border-radius: 8px; background: #f6f8f5; border: 1px solid #e3ebe5; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.attempts li.completed { border-left: 4px solid #15803d; }
.attempts li.failed { border-left: 4px solid #b42318; background: #fef6f5; }
.stage { font-family: "IBM Plex Mono", monospace; font-size: 11px; padding: 1px 7px; border-radius: 999px; background: #fee2e2; color: #991b1b; }
.stage.ok { background: #dcfce7; color: #166534; }
.usage-cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 10px; margin-bottom: 10px; }
.usage-card { background: #f6f8f5; border: 1px solid #e0e8e2; border-radius: 10px; padding: 10px 12px; display: flex; flex-direction: column; gap: 4px; }
.usage-card span { font-size: 12px; color: #50665e; }
.usage-card strong { font: 600 22px/1.3 "IBM Plex Mono", monospace; color: #163e32; }
.rule-note { font-size: 12px; color: #50665e; background: #f1f7ec; border-radius: 8px; padding: 8px 10px; line-height: 1.6; margin: 0 0 10px; }
.ledger-scroll { max-height: 420px; }
</style>
