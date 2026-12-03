/**
 * 轨迹导出（双端，GPX / KML / KMZ）：形状轨迹 / 路线库轨迹 → 本地文件，供两步路、手表、
 * Google Earth 等工具导入。后端返回文件而非 JSON（附件，坐标 WGS-84）：
 * - GET /assistant/creative/{id}/{gpx|kml|kmz}：仅本人（他人 / 不存在一律 404）；
 * - GET /routes/{id}/{gpx|kml|kmz}：公开（与详情同可见性；没有可导出的轨迹点 → 404）。
 *
 * 不走 request()（它只处理 JSON），但沿用同一套约定：
 * - URL 过 assertApiOrigin（API 同源约束）；
 * - 带 Authorization；401 → refreshAuth() 单飞刷新后重试一次，重试必须带新 token；
 * - 非 2xx 归一化为 ApiError（detail 取后端 {detail}，读不出时按状态码给兜底文案）。
 *
 * 端能力差异：
 * - weapp：Taro.downloadFile → 临时文件 → Taro.shareFileMessage 发送到微信聊天。
 *   小程序不能把文件存进手机公共目录：发到「文件传输助手」再在电脑 / 其他 App
 *   打开是唯一通用出口（基础库 ≥ 2.16.1；公众平台需配置 downloadFile 合法域名）。
 * - H5：fetch + Authorization → Blob → <a download> 触发浏览器下载。
 * 文件名由页面按路线名本地生成：响应头 Content-Disposition 跨域不可读，不依赖它。
 */
import Taro from '@tarojs/taro'

import {
  apiBaseUrl,
  assertApiOrigin,
  authHeaders,
  msgOf,
  normalizeError,
  refreshAuth,
  type ApiError,
} from './client'

export type TrackFormat = 'gpx' | 'kml' | 'kmz'

/** shared = 已发送到微信聊天（weapp）；downloaded = 已触发浏览器下载（H5）；canceled = 用户取消发送 */
export type TrackExportResult = 'shared' | 'downloaded' | 'canceled'

const FORMAT_EXTS: TrackFormat[] = ['gpx', 'kml', 'kmz']

/** 格式选择菜单（Taro.showActionSheet）的条目；顺序即菜单顺序 */
export const TRACK_FORMATS: { value: TrackFormat; label: string }[] = [
  { value: 'gpx', label: 'GPX · 两步路 / 手表 / 运动 App' },
  { value: 'kml', label: 'KML · Google Earth 等' },
  { value: 'kmz', label: 'KMZ · 压缩的 KML' },
]

/** 弹出格式选择；用户取消 → null（不是错误） */
export async function chooseTrackFormat(): Promise<TrackFormat | null> {
  try {
    const res = await Taro.showActionSheet({ itemList: TRACK_FORMATS.map((f) => f.label) })
    return TRACK_FORMATS[res.tapIndex]?.value ?? null
  } catch (err) {
    if (!/cancel/i.test(msgOf(err))) console.warn('[track-export] 格式选择面板打不开:', msgOf(err))
    return null
  }
}

/**
 * 文件名主体 → 带扩展名的安全文件名：路径分隔符 / 引号 / 控制字符替换为下划线，去开头的点；
 * 主体自带的 .gpx/.kml/.kmz 后缀先剥掉再按所选格式补；空名用兜底。
 */
export function trackFileName(stem: string, format: TrackFormat, fallback = 'route'): string {
  const cleaned = stem
    .replace(/[\\/:*?"<>|\u0000-\u001f\u007f]/g, '_')
    .trim()
    .replace(/^\.+/, '')
  const base = cleaned.replace(new RegExp(`\\.(?:${FORMAT_EXTS.join('|')})$`, 'i'), '')
  return `${base || fallback}.${format}`
}

/** 错误体读不出时的兜底文案（后端有 detail 时不用） */
function failureText(status: number): string {
  if (status === 401) return '登录已过期，请重新登录'
  if (status === 404) return '路线不存在或没有可导出的轨迹'
  return '导出失败，请稍后重试'
}

/** weapp：非 2xx 时错误体在临时文件里（JSON），读出来给 normalizeError；读不出返回 undefined */
function readJsonTempFile(filePath: string): unknown {
  try {
    return JSON.parse(Taro.getFileSystemManager().readFileSync(filePath, 'utf8') as string)
  } catch {
    return undefined
  }
}

/** 下载到临时文件并返回路径；401 刷新后重试一次（重试重新取 authHeaders()，必带新 token） */
async function downloadWeapp(url: string, retried: boolean): Promise<string> {
  let res: Awaited<ReturnType<typeof Taro.downloadFile>>
  try {
    res = await Taro.downloadFile({ url, header: authHeaders() })
  } catch (err) {
    throw normalizeError(0, undefined, `下载失败：${msgOf(err)}`)
  }
  if (res.statusCode === 401 && !retried) {
    await refreshAuth()
    return downloadWeapp(url, true)
  }
  if (res.statusCode !== 200) {
    throw normalizeError(res.statusCode, readJsonTempFile(res.tempFilePath), failureText(res.statusCode))
  }
  return res.tempFilePath
}

async function exportViaWeapp(url: string, fileName: string): Promise<TrackExportResult> {
  const filePath = await downloadWeapp(url, false)
  try {
    await Taro.shareFileMessage({ filePath, fileName })
    return 'shared'
  } catch (err) {
    // 用户在选人界面点取消：不是错误，静默返回
    if (/cancel/i.test(msgOf(err))) return 'canceled'
    throw normalizeError(0, undefined, `发送文件失败：${msgOf(err)}`)
  }
}

/** Blob → <a download> 触发浏览器下载（同 sse() 的 H5 分支：H5 走原生 fetch） */
async function exportViaH5(url: string, fileName: string, retried: boolean): Promise<TrackExportResult> {
  let res: Response
  try {
    res = await fetch(url, { headers: authHeaders() })
  } catch (err) {
    throw normalizeError(0, undefined, `下载失败：${msgOf(err)}`)
  }
  if (res.status === 401 && !retried) {
    await refreshAuth()
    return exportViaH5(url, fileName, true)
  }
  if (!res.ok) {
    let data: unknown
    try {
      data = await res.json()
    } catch {
      /* 非 JSON 错误体 */
    }
    throw normalizeError(res.status, data, failureText(res.status))
  }
  saveBlob(await res.blob(), fileName)
  return 'downloaded'
}

function saveBlob(blob: Blob, fileName: string): void {
  const href = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = href
  a.download = fileName
  a.rel = 'noopener'
  document.body.appendChild(a)
  a.click()
  a.remove()
  // 延迟释放：个别浏览器在 click 后才异步读 blob，立即 revoke 会下载到空文件
  setTimeout(() => URL.revokeObjectURL(href), 60_000)
}

async function exportFile(path: string, fileName: string): Promise<TrackExportResult> {
  const url = apiBaseUrl() + path
  assertApiOrigin(url)
  if (process.env.TARO_ENV === 'h5') return exportViaH5(url, fileName, false)
  // 基础库过旧没有 shareFileMessage：先于下载失败，不白下一遍
  if (!Taro.canIUse('shareFileMessage')) {
    throw normalizeError(0, undefined, '当前微信版本不支持发送文件，请升级微信后重试')
  }
  return exportViaWeapp(url, fileName)
}

/** 导出形状轨迹（仅本人；后端对他人 / 不存在的 id 一律 404）；stem 是不带扩展名的文件名主体 */
export function exportCreativeTrack(id: number, stem: string, format: TrackFormat): Promise<TrackExportResult> {
  return exportFile(`/assistant/creative/${id}/${format}`, trackFileName(stem, format))
}

/** 导出路线库轨迹（公开端点，游客可用；没有可导出的轨迹点时后端 404）；stem 是不带扩展名的文件名主体 */
export function exportRouteTrack(id: number, stem: string, format: TrackFormat): Promise<TrackExportResult> {
  return exportFile(`/routes/${id}/${format}`, trackFileName(stem, format))
}

/**
 * 结果 / 错误提示的统一口径。busy 状态由页面按钮自己维护（「正在导出…」），不用
 * showLoading：weapp 下载完成后紧接着弹系统的选人界面，遮罩式 loading 会盖在上面。
 * 成功：weapp「已发送到聊天」/ H5「已开始下载」；用户取消发送不提示；
 * 失败：showModal 展示完整错误文案（toast 会截断网络错误这类长文案）。
 */
export async function exportTrackWithFeedback(run: () => Promise<TrackExportResult>): Promise<void> {
  try {
    const result = await run()
    if (result === 'shared') {
      void Taro.showToast({ title: '已发送到聊天', icon: 'success', duration: 1500 })
    } else if (result === 'downloaded') {
      void Taro.showToast({ title: '已开始下载', icon: 'success', duration: 1500 })
    }
  } catch (err) {
    const e = err as ApiError
    void Taro.showModal({
      title: '导出失败',
      content: e?.detail || String(err),
      showCancel: false,
      confirmColor: '#a4f150',
    })
  }
}
