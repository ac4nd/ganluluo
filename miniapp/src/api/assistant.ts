/** AI 助手端点封装（chat POST SSE、plan、quota、sessions、memory） */
import { request, sse, type SseEvent, type SseHandle, type SseOptions } from './client'

import type { components } from './schema'

type S = components['schemas']

export type ChatIn = S['ChatIn']
export type PlanIn = S['PlanIn']
export type UsageOut = S['UsageOut']
export type TripPlanCard = S['TripPlanCard']
export type LocationIn = NonNullable<ChatIn['location']>

/** /assistant/sessions、/assistant/memory 后端契约是 loose dict 数组 */
export type AssistantSession = Record<string, unknown>
export type MemoryItem = Record<string, unknown>

/* ---------- M9 creative（形状轨迹）----------
 * 后端 GET /assistant/creative/{id} 与 SSE creative 事件共用 creative_service.
 * display_payload 的 loose dict（openapi 无 CreativeOut schema），字段形状在此
 * 手工对齐；事件数据一律先过 asCreative 窄型再进渲染层。 */

/** 段 kind：road=路网 / track=库内轨迹 / access=起点接驳 / connector=直线连接（不可通行） */
export type CreativeSegmentKind = 'road' | 'track' | 'access' | 'connector'

export interface CreativeSegment {
  kind: CreativeSegmentKind | string
  /** [lat, lon] GCJ-02（display_payload 已从 WGS-84 转换，前端不再转） */
  points: [number, number][]
  km: number
  climb: boolean
  labels: string[]
}

/** SSE creative 事件 data 与 GET /assistant/creative/{id} 的载荷形状 */
export interface CreativePayload {
  id: number
  shape: string
  shape_label: string
  radius_m: number
  rotation_deg: number
  similarity: number
  loop_km: number
  access_km: number
  total_km: number
  connector_km: number
  detour_ratio: number
  anchors_total: number
  anchors_dropped: number
  has_climb: boolean
  warnings: string[]
  center: [number, number]
  /** [min_lat, min_lon, max_lat, max_lon]（GCJ-02） */
  bounds: [number, number, number, number]
  coords: 'gcj02'
  outline: [number, number][]
  segments: CreativeSegment[]
  /** 贴合率 0..1（引擎并行新增字段，可能缺省） */
  fit_ratio?: number
}

/** clarify 事件 data.actions 的动作 chip（前端执行定位/选点后随 location 回传） */
export interface CreativeAction {
  type: 'current_location' | 'pick_location'
  label: string
}

const isFiniteNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)

/** 单个 [lat, lon] 点窄型：数组且两元素均为有限数；非规则点返回 null（调用方丢弃） */
function asPoint(v: unknown): [number, number] | null {
  if (!Array.isArray(v) || v.length < 2) return null
  const lat = Number(v[0])
  const lon = Number(v[1])
  return Number.isFinite(lat) && Number.isFinite(lon) ? [lat, lon] : null
}

function asPointList(v: unknown): [number, number][] {
  if (!Array.isArray(v)) return []
  return v.map(asPoint).filter((p): p is [number, number] => p !== null)
}

function asStrList(v: unknown): string[] {
  return Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : []
}

/**
 * SSE creative 事件 data 窄型（对齐 chat 页 asCards/asSources 的防御口径）：
 * id/center/bounds 任一非法 → null（整条丢弃）；其余字段按可兜底值归一。
 */
export function asCreative(data: unknown): CreativePayload | null {
  if (data === null || typeof data !== 'object') return null
  const x = data as Record<string, unknown>
  const id = Number(x.id)
  const center = asPoint(x.center)
  const boundsRaw = Array.isArray(x.bounds) ? x.bounds.map(Number) : []
  if (!Number.isFinite(id) || center === null || boundsRaw.length < 4
      || !boundsRaw.every((n) => Number.isFinite(n))) {
    return null
  }
  const num = (v: unknown, fallback = 0): number => (isFiniteNum(v) ? v : fallback)
  const segments: CreativeSegment[] = Array.isArray(x.segments)
    ? (x.segments as unknown[])
        .filter((s): s is Record<string, unknown> => s !== null && typeof s === 'object')
        .map((s) => ({
          kind: typeof s.kind === 'string' && s.kind ? s.kind : 'road',
          points: asPointList(s.points),
          km: num(s.km),
          climb: Boolean(s.climb),
          labels: asStrList(s.labels),
        }))
    : []
  const payload: CreativePayload = {
    id,
    shape: typeof x.shape === 'string' ? x.shape : '',
    shape_label: typeof x.shape_label === 'string' && x.shape_label ? x.shape_label : (typeof x.shape === 'string' ? x.shape : ''),
    radius_m: num(x.radius_m),
    rotation_deg: num(x.rotation_deg),
    similarity: num(x.similarity),
    loop_km: num(x.loop_km),
    access_km: num(x.access_km),
    total_km: num(x.total_km),
    connector_km: num(x.connector_km),
    detour_ratio: num(x.detour_ratio),
    anchors_total: num(x.anchors_total),
    anchors_dropped: num(x.anchors_dropped),
    has_climb: Boolean(x.has_climb),
    warnings: asStrList(x.warnings),
    center,
    bounds: [boundsRaw[0], boundsRaw[1], boundsRaw[2], boundsRaw[3]],
    coords: 'gcj02',
    outline: asPointList(x.outline),
    segments,
  }
  if (isFiniteNum(x.fit_ratio)) payload.fit_ratio = x.fit_ratio
  return payload
}

/** clarify 事件 data.actions 窄型：仅保留两种已知动作 chip，label 缺省给占位文案 */
export function asCreativeActions(data: unknown): CreativeAction[] {
  if (!Array.isArray(data)) return []
  const types = ['current_location', 'pick_location']
  return data
    .filter((a): a is Record<string, unknown> => a !== null && typeof a === 'object')
    .filter((a) => typeof a.type === 'string' && types.includes(a.type))
    .map((a) => ({
      type: a.type as CreativeAction['type'],
      label: typeof a.label === 'string' && a.label ? a.label : (a.type === 'current_location' ? '用我的当前位置' : '在地图上选位置'),
    }))
}

/**
 * SSE creative_error 事件 data = {code, message} 窄型：message 非字符串
 * （后端 loose dict）或为空 → 通用文案兜底。
 */
export function creativeErrorMessage(data: unknown): string {
  const d = (data ?? {}) as Record<string, unknown>
  return typeof d.message === 'string' && d.message ? d.message : '形状路线生成失败，请稍后重试'
}

/**
 * clarify 动作 chip → chat 请求体映射（纯函数，页面只负责取 Taro 定位/选点结果）：
 * - current_location：wgs84 定位结果原样回传，话术「用我的当前位置」；
 * - pick_location：chooseLocation 返回 GCJ-02 → coords:'gcj02' + name 回传。
 * message 是发给后端的中性文案：后端会对消息文本做意图/形状关键词解析，地名
 * （如「爱心湖」「XX攻略」）不能出现在里面，否则会改写形状或意图；地名只放进
 * location.name，气泡展示用 display（「在「地名」附近」，无名兜底「所选位置」）。
 * 经纬度缺失/非法 → null（调用方 toast 后保持问题未答）。
 */
export function locationActionRequest(
  type: string,
  res: { latitude?: unknown; longitude?: unknown; name?: unknown },
): { message: string; display: string; location: LocationIn } | null {
  const lat = Number(res.latitude)
  const lon = Number(res.longitude)
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null
  if (type === 'current_location') {
    return { message: '用我的当前位置', display: '用我的当前位置', location: { lat, lon, coords: 'wgs84' } }
  }
  if (type === 'pick_location') {
    const name = typeof res.name === 'string' && res.name ? res.name : '所选位置'
    return {
      message: '在地图上选的位置',
      display: `在「${name}」附近`,
      location: { lat, lon, coords: 'gcj02', name },
    }
  }
  return null
}

/* ---------- creative 地图绘制共享常量/纯函数（chat 卡片与详情页、creative-map 组件共用） ---------- */

/** 段 kind → 折线色（值取自 styles/tokens.css：accent / accent-2 / amber / red） */
export const CREATIVE_KIND_COLORS: Record<string, string> = {
  road: '#a4f150', // --color-accent
  track: '#5fd23c', // --color-accent-2
  access: '#ffc857', // --color-amber
  connector: '#ff6d5a', // --color-red
}

/** 轮廓虚线色（--color-muted） */
export const CREATIVE_OUTLINE_COLOR = '#a7b494'

export const kindColor = (kind: string): string =>
  CREATIVE_KIND_COLORS[kind] ?? CREATIVE_OUTLINE_COLOR

/**
 * bounds [min_lat, min_lon, max_lat, max_lon] → weapp Map scale（3-20）。
 * 按对角线距离分档；fit 场景 include-points 会进一步校正，这里给合理初值。
 */
export function creativeScale(bounds: [number, number, number, number]): number {
  const [minLat, minLon, maxLat, maxLon] = bounds
  const midLat = (minLat + maxLat) / 2
  const dy = (maxLat - minLat) * 111320
  const dx = (maxLon - minLon) * 111320 * Math.max(0.01, Math.cos((midLat * Math.PI) / 180))
  const diagKm = Math.sqrt(dx * dx + dy * dy) / 1000
  const steps: [number, number][] = [
    [0.3, 17], [0.6, 16], [1.2, 15], [2.5, 14], [5, 13], [10, 12], [20, 11],
  ]
  for (const [km, scale] of steps) {
    if (diagKm < km) return scale
  }
  return 10
}

/** 环线起点：access 段首点（真起点）→ 首段首点 → center（兜底） */
export function creativeStartPoint(payload: CreativePayload): [number, number] {
  const first = payload.segments.find((s) => s.points.length > 0)
  if (first && first.kind === 'access') return first.points[0]
  if (first) return first.points[0]
  return payload.center
}

/**
 * payload → 俯视 SVG 字符串（Map 不可用时的兜底渲染：H5 无地图 key、weapp Map onError）。
 * 全点（outline + 各段）等比缩放置中进 viewBox（含 padding，cos(midLat) 修正纵横比）；
 * 轮廓灰虚线，各段按 kind 着色；起点画绿色圆点。
 */
export function routeSvg(payload: CreativePayload, width: number, height: number): string {
  const outline = payload.outline
  const segments = payload.segments.filter((s) => s.points.length >= 2)
  const pad = 12
  const all = [...outline, ...segments.flatMap((s) => s.points)]
  let inner = ''
  if (all.length >= 2) {
    const lats = all.map((p) => p[0])
    const lons = all.map((p) => p[1])
    const lat0 = Math.min(...lats)
    const lat1 = Math.max(...lats)
    const lon0 = Math.min(...lons)
    const lon1 = Math.max(...lons)
    const k = Math.max(0.01, Math.cos((((lat0 + lat1) / 2) * Math.PI) / 180))
    const xs = all.map((p) => (p[1] - lon0) * k)
    const ys = all.map((p) => lat1 - p[0])
    const spanX = Math.max(...xs) - Math.min(...xs) || 1e-6
    const spanY = Math.max(...ys) - Math.min(...ys) || 1e-6
    const scale = Math.min((width - pad * 2) / spanX, (height - pad * 2) / spanY)
    const offX = (width - spanX * scale) / 2
    const offY = (height - spanY * scale) / 2
    const px = (lon: number): number => +(offX + ((lon - lon0) * k - Math.min(...xs)) * scale).toFixed(1)
    const py = (lat: number): number => +(offY + ((lat1 - lat) - Math.min(...ys)) * scale).toFixed(1)

    if (outline.length >= 2) {
      const pts = outline.map((p) => `${px(p[1])},${py(p[0])}`).join(' ')
      inner += `<polyline points="${pts}" fill="none" stroke="${CREATIVE_OUTLINE_COLOR}" stroke-width="1.6" stroke-dasharray="5 4" stroke-linejoin="round" opacity=".8"/>`
    }
    for (const seg of segments) {
      const pts = seg.points.map((p) => `${px(p[1])},${py(p[0])}`).join(' ')
      inner += `<polyline points="${pts}" fill="none" stroke="${kindColor(seg.kind)}" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>`
    }
    // 起点：access 段首点（真起点）
    const start = creativeStartPoint(payload)
    if (outline.length >= 2 || segments.length > 0) {
      inner += `<circle cx="${px(start[1])}" cy="${py(start[0])}" r="3.4" fill="#a4f150" stroke="#0d1506" stroke-width="1"/>`
    }
  }
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" preserveAspectRatio="xMidYMid meet">${inner}</svg>`
}

/** SVG 字符串 → data URI（encodeURIComponent 处理 # 等保留字符，双端 <Image> 可用） */
export function svgToDataUri(svg: string): string {
  return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg)
}

/**
 * POST /assistant/chat —— POST SSE 事件流
 * （session / clarify / retrieve / cards / token / sources / done，见对齐矩阵 06 页）。
 * 双端可用：H5 fetch 流式；weapp Taro.request enableChunked。返回 SseHandle（可 abort）。
 */
export function chat(payload: ChatIn, onEvent: (event: SseEvent) => void, opts?: SseOptions): SseHandle {
  return sse('/assistant/chat', payload, onEvent, opts)
}

/** POST /assistant/plan：槽位选线 → 生成计划卡 */
export async function generatePlan(payload: PlanIn): Promise<TripPlanCard> {
  return request<TripPlanCard>('/assistant/plan', { method: 'POST', data: payload })
}

/** GET /assistant/quota：用户侧配额（对齐矩阵 P0 G-1） */
export async function quota(): Promise<UsageOut> {
  return request<UsageOut>('/assistant/quota')
}

export async function listSessions(): Promise<AssistantSession[]> {
  return request<AssistantSession[]>('/assistant/sessions')
}

export async function listMemory(): Promise<MemoryItem[]> {
  return request<MemoryItem[]>('/assistant/memory')
}

export async function deleteMemory(memoryId: number | string): Promise<Record<string, unknown>> {
  return request<Record<string, unknown>>(`/assistant/memory/${memoryId}`, { method: 'DELETE' })
}

/**
 * GET /assistant/creative/{id}：归属查询形状轨迹（M9 creative；他人/不存在一律 404）。
 * 后端返回 creative_service.display_payload 的 loose dict，字段经 CreativePayload 手工对齐。
 */
export async function creativeGet(id: number | string): Promise<CreativePayload> {
  return request<CreativePayload>(`/assistant/creative/${id}`)
}
