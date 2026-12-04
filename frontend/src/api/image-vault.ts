/** 图像换库核验台接口封装：所有路径走统一 /api 前缀（dev 由 vite 代理到 8000）。 */
import { request } from './client'

export interface VaultActionResult {
  ok: boolean
  message?: string
  [key: string]: any
}

async function parseJson<T = any>(response: Response): Promise<T> {
  const text = await response.text()
  const data = text ? JSON.parse(text) : {}
  if (!response.ok) {
    const detail = data?.detail
    const message =
      (typeof detail === 'object' && detail?.message) || data?.message || `接口返回 ${response.status}`
    const error = new Error(message) as Error & { code?: string; payload?: unknown }
    error.code = typeof detail === 'object' ? detail?.code : data?.code
    error.payload = data
    throw error
  }
  return data as T
}

function qs(params: Record<string, string | boolean | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

export function rawImageUrl(ref: string, nonce?: number | string): string {
  const base = `/api/image-vault/raw${qs({ ref })}`
  return nonce === undefined ? base : `${base}&_=${nonce}`
}

export function candidateRawUrl(candidateId: string, nonce?: number | string): string {
  const base = `/api/image-vault/candidates/${encodeURIComponent(candidateId)}/raw`
  return nonce === undefined ? base : `${base}?_=${nonce}`
}

export const vaultApi = {
  reset(): Promise<any> {
    return request('/api/image-vault/reset', { method: 'POST' }).then(parseJson)
  },
  snapshot(): Promise<any> {
    return request('/api/image-vault/snapshot').then(parseJson)
  },
  legacyCsv(): Promise<any> {
    return request('/api/image-vault/csv/legacy').then(parseJson)
  },
  newIndex(): Promise<any> {
    return request('/api/image-vault/library/new-index').then(parseJson)
  },
  resolve(ref: string, extra: { featureCode?: string; actor?: string; recordOpen?: boolean } = {}) {
    return request(`/api/image-vault/resolve${qs({
      ref,
      feature_code: extra.featureCode,
      actor: extra.actor,
      record_open: extra.recordOpen ? 'true' : undefined,
    })}`).then(parseJson)
  },
  byFileName(fileName: string) {
    return request(`/api/image-vault/by-name${qs({ file_name: fileName })}`).then(parseJson)
  },
  trace(archiveNo: string) {
    return request(`/api/image-vault/archives/${encodeURIComponent(archiveNo)}/trace`).then(parseJson)
  },
  verify(ref?: string, credential?: string) {
    return request(`/api/image-vault/verify${qs({ ref, credential })}`).then(parseJson)
  },
  ledger(archiveNo?: string) {
    return request(`/api/image-vault/ledger${qs({ archive_no: archiveNo, limit: '500' })}`).then(parseJson)
  },
  usage() {
    return request('/api/image-vault/usage-summary').then(parseJson)
  },
  migrate(archiveNo: string, simulateFailure = false) {
    return request('/api/image-vault/migration/run', {
      method: 'POST',
      body: JSON.stringify({ archive_no: archiveNo, simulate_failure: simulateFailure }),
    }).then(parseJson<VaultActionResult>)
  },
  resume(archiveNo: string) {
    return request('/api/image-vault/migration/resume', {
      method: 'POST',
      body: JSON.stringify({ archive_no: archiveNo }),
    }).then(parseJson<VaultActionResult>)
  },
  caseRequest(featureCode: string, requester = '遗迹案卷') {
    return request('/api/image-vault/case-requests', {
      method: 'POST',
      body: JSON.stringify({ feature_code: featureCode, requester }),
    }).then(parseJson)
  },
  photographyArchive(body: {
    ref?: string
    credential?: string
    archive_no?: string
    candidate_id?: string
    new_archive_no?: string
    actor?: string
  }) {
    return request('/api/image-vault/photography/archive', {
      method: 'POST',
      body: JSON.stringify({ actor: '摄影整理归档', ...body }),
    }).then(parseJson<VaultActionResult>)
  },
  async uploadIntake(file: File, params: { featureCode: string; archiveNo?: string; source?: string; actor?: string }) {
    const query = qs({
      file_name: file.name,
      feature_code: params.featureCode,
      archive_no: params.archiveNo,
      source: params.source ?? 'browser_upload',
      actor: params.actor ?? '工作台上传',
    })
    // 直接传 File 作为 body，浏览器会带上正确的二进制内容与类型，不经过 JSON 封装。
    const response = await fetch(`/api/image-vault/intake${query}`, {
      method: 'POST',
      body: file,
    })
    return parseJson<{ ok: boolean; candidate: any }>(response)
  },
  reportSupplement() {
    return request('/api/image-vault/scenario/report-supplement', { method: 'POST' }).then(parseJson)
  },
  injectCorrupt() {
    return request('/api/image-vault/scenario/inject-corrupt', { method: 'POST' }).then(parseJson)
  },
  walkthrough() {
    return request('/api/image-vault/scenario/walkthrough', { method: 'POST' }).then(parseJson)
  },
}
