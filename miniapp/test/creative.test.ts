/**
 * M9 Task 5 creative 前端纯函数回归（vitest + mock @tarojs/taro，Node 环境；
 * 纯逻辑统一放 src/api/assistant.ts——@tarojs/components 在 vitest 里不可 import，
 * creative-map 组件只做平台分支渲染）。
 * 覆盖：asCreative 窄型（happy / 畸形）、creative_error 文案窄型、clarify 动作
 * chip → chat 请求体映射（current_location=wgs84 / pick_location=gcj02+name）、
 * routeSvg（每段一条 polyline + 轮廓虚线 + kind 配色 + 空段/空点兜底）。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  getStorageSync: vi.fn(),
  setStorageSync: vi.fn(),
  removeStorageSync: vi.fn(),
}))

vi.mock('@tarojs/taro', () => ({
  default: {
    getStorageSync: mocks.getStorageSync,
    setStorageSync: mocks.setStorageSync,
    removeStorageSync: mocks.removeStorageSync,
  },
}))

import {
  asCreative,
  asCreativeActions,
  creativeErrorMessage,
  creativeScale,
  locationActionRequest,
  routeSvg,
  svgToDataUri,
} from '../src/api/assistant'

/** display_payload 形状的合法 payload（对齐 backend/app/assistant/creative_service.py） */
function goodPayload(): Record<string, unknown> {
  return {
    id: 7,
    shape: 'heart',
    shape_label: '爱心',
    radius_m: 640.5,
    rotation_deg: 150.0,
    similarity: 0.678,
    loop_km: 4.02,
    access_km: 0.31,
    total_km: 4.33,
    connector_km: 0.0,
    detour_ratio: 1.28,
    anchors_total: 18,
    anchors_dropped: 1,
    has_climb: false,
    warnings: ['路网较稀疏，绕行较多'],
    center: [22.5455, 114.058],
    bounds: [22.54, 114.05, 22.55, 114.07],
    coords: 'gcj02',
    outline: [[22.545, 114.056], [22.546, 114.058], [22.545, 114.060]],
    segments: [
      { kind: 'road', points: [[22.545, 114.056], [22.546, 114.058]], km: 1.2, climb: false, labels: ['香蜜湖路'] },
      { kind: 'access', points: [[22.5449, 114.0579], [22.545, 114.056]], km: 0.3, climb: false, labels: [] },
    ],
  }
}

beforeEach(() => {
  mocks.getStorageSync.mockReturnValue(null)
})

describe('asCreative', () => {
  it('happy path：字段全保留，坐标点转 [lat, lon] 元组', () => {
    const p = asCreative(goodPayload())
    expect(p).not.toBeNull()
    expect(p!.id).toBe(7)
    expect(p!.shape_label).toBe('爱心')
    expect(p!.similarity).toBeCloseTo(0.678)
    expect(p!.has_climb).toBe(false)
    expect(p!.warnings).toEqual(['路网较稀疏，绕行较多'])
    expect(p!.center).toEqual([22.5455, 114.058])
    expect(p!.bounds).toEqual([22.54, 114.05, 22.55, 114.07])
    expect(p!.coords).toBe('gcj02')
    expect(p!.segments).toHaveLength(2)
    expect(p!.segments[0]).toEqual({
      kind: 'road',
      points: [[22.545, 114.056], [22.546, 114.058]],
      km: 1.2,
      climb: false,
      labels: ['香蜜湖路'],
    })
    expect(p!.fit_ratio).toBeUndefined()
  })

  it('fit_ratio 为有限数时保留（引擎并行新增的可选字段）', () => {
    const p = asCreative({ ...goodPayload(), fit_ratio: 0.842 })
    expect(p!.fit_ratio).toBeCloseTo(0.842)
  })

  it('畸形数据 → null：非对象 / 缺 id / center 非点 / bounds 不足 4 值', () => {
    expect(asCreative(null)).toBeNull()
    expect(asCreative('x')).toBeNull()
    expect(asCreative(42)).toBeNull()
    expect(asCreative({ ...goodPayload(), id: 'abc' })).toBeNull()
    expect(asCreative({ ...goodPayload(), center: 'nope' })).toBeNull()
    expect(asCreative({ ...goodPayload(), bounds: [22.5, 114.0] })).toBeNull()
    expect(asCreative({ ...goodPayload(), id: 1, center: [22.5, 114], bounds: null })).toBeNull()
  })

  it('兜底归一：缺字段给缺省值、非法坐标点丢弃、segment.kind 缺省 road', () => {
    const p = asCreative({
      id: 3,
      center: [22.5, 114],
      bounds: [22.4, 113.9, 22.6, 114.1],
      outline: [[22.5, 114], ['x', 'y'], [22.51, 114.01]],
      segments: [{ points: [[22.5, 114]], km: 'bad', climb: 1, labels: ['a', 2] }],
    })
    expect(p).not.toBeNull()
    expect(p!.shape_label).toBe('')
    expect(p!.similarity).toBe(0)
    expect(p!.outline).toEqual([[22.5, 114], [22.51, 114.01]])
    expect(p!.segments[0].kind).toBe('road')
    expect(p!.segments[0].km).toBe(0)
    expect(p!.segments[0].climb).toBe(true)
    expect(p!.segments[0].labels).toEqual(['a'])
    expect(p!.warnings).toEqual([])
  })
})

describe('creativeErrorMessage', () => {
  it('字符串 message 原样保留', () => {
    expect(creativeErrorMessage({ code: 'LOW_QUALITY', message: '附近路网太稀疏' })).toBe(
      '附近路网太稀疏',
    )
  })

  it('非字符串 / 缺失 / null data → 通用文案兜底', () => {
    const fallback = '形状路线生成失败，请稍后重试'
    expect(creativeErrorMessage({ code: 'X', message: 42 })).toBe(fallback)
    expect(creativeErrorMessage({})).toBe(fallback)
    expect(creativeErrorMessage(undefined)).toBe(fallback)
    expect(creativeErrorMessage(null)).toBe(fallback)
  })
})

describe('asCreativeActions', () => {
  it('保留两种已知动作，label 缺省兜底；未知 type 丢弃', () => {
    const acts = asCreativeActions([
      { type: 'current_location', label: '用我的当前位置' },
      { type: 'pick_location' },
      { type: 'share', label: '分享' },
      'junk',
    ])
    expect(acts).toEqual([
      { type: 'current_location', label: '用我的当前位置' },
      { type: 'pick_location', label: '在地图上选位置' },
    ])
    expect(asCreativeActions(undefined)).toEqual([])
  })
})

describe('locationActionRequest（clarify 动作 chip → chat 请求体映射）', () => {
  it('current_location：Taro.getLocation(wgs84) 结果 → wgs84 + 固定话术', () => {
    const req = locationActionRequest('current_location', { latitude: 22.5455, longitude: 114.058 })
    expect(req).toEqual({
      message: '用我的当前位置',
      display: '用我的当前位置',
      location: { lat: 22.5455, lon: 114.058, coords: 'wgs84' },
    })
  })

  it('pick_location：chooseLocation(GCJ-02) 结果 → gcj02 + name 进 location；发送中性文案，地名只用于展示', () => {
    const req = locationActionRequest('pick_location', {
      latitude: 22.5185,
      longitude: 113.9585,
      name: '深圳湾公园',
    })
    expect(req).toEqual({
      message: '在地图上选的位置',
      display: '在「深圳湾公园」附近',
      location: { lat: 22.5185, lon: 113.9585, coords: 'gcj02', name: '深圳湾公园' },
    })
  })

  it('pick_location：地名含形状/意图关键词也不会进入发送文案（后端会解析消息文本）', () => {
    const req = locationActionRequest('pick_location', {
      latitude: 22.5,
      longitude: 114.0,
      name: '爱心湖攻略',
    })
    expect(req!.message).not.toMatch(/爱心|攻略/)
    expect(req!.display).toBe('在「爱心湖攻略」附近')
    expect(req!.location.name).toBe('爱心湖攻略')
  })

  it('pick_location 无名地名 → 展示与 location.name 兜底', () => {
    const req = locationActionRequest('pick_location', { latitude: 30.2455, longitude: 120.1455 })
    expect(req!.display).toBe('在「所选位置」附近')
    expect(req!.location.name).toBe('所选位置')
    expect(req!.location.coords).toBe('gcj02')
  })

  it('经纬度缺失/非法 → null（页面 toast 后保持问题未答）', () => {
    expect(locationActionRequest('current_location', {})).toBeNull()
    expect(locationActionRequest('pick_location', { latitude: 'x', longitude: 114 })).toBeNull()
    expect(locationActionRequest('unknown_type', { latitude: 1, longitude: 2 })).toBeNull()
  })
})

describe('routeSvg', () => {
  const svg = (payload: unknown = goodPayload(), w = 640, h = 300): string =>
    routeSvg(asCreative(payload)!, w, h)

  it('轮廓一条虚线 polyline + 每个段一条 polyline（共 3 条）', () => {
    const s = svg()
    const polylines = s.match(/<polyline /g) ?? []
    expect(polylines).toHaveLength(3) // 1 outline + 2 segments
    expect(s).toMatch(/stroke-dasharray="5 4"/) // outline dashed
    expect(s).toContain('viewBox="0 0 640 300"')
    expect(s).toContain('<circle') // 起点
  })

  it('kind 配色：road=accent / access=amber / connector=red', () => {
    const payload = goodPayload()
    payload.segments = [
      { kind: 'road', points: [[22.545, 114.056], [22.546, 114.058]], km: 1, climb: false, labels: [] },
      { kind: 'access', points: [[22.546, 114.058], [22.547, 114.059]], km: 1, climb: false, labels: [] },
      { kind: 'connector', points: [[22.547, 114.059], [22.548, 114.06]], km: 1, climb: false, labels: [] },
    ]
    const s = svg(payload)
    expect(s).toContain('stroke="#a4f150"') // road → --color-accent
    expect(s).toContain('stroke="#ffc857"') // access → --color-amber
    expect(s).toContain('stroke="#ff6d5a"') // connector → --color-red
    expect(s).not.toContain('stroke="null"')
  })

  it('空 segments：只剩轮廓 polyline；点全部畸形 → 空内容 svg 不抛错', () => {
    const onlyOutline = asCreative({ ...goodPayload(), segments: [] })!
    const s1 = routeSvg(onlyOutline, 640, 300)
    expect((s1.match(/<polyline /g) ?? []).length).toBe(1)

    const empty = asCreative({
      id: 1,
      center: [22, 114],
      bounds: [22, 114, 22.1, 114.1],
      outline: [],
      segments: [],
    })!
    const s2 = routeSvg(empty, 640, 300)
    expect(s2).toContain('<svg')
    expect(s2).not.toContain('<polyline')
  })
})

describe('creativeScale / svgToDataUri', () => {
  it('bounds 越小 scale 越大（16 → 13 分档）；超大范围给 10', () => {
    expect(creativeScale([22.545, 114.058, 22.546, 114.059])).toBeGreaterThanOrEqual(16)
    expect(creativeScale([22.5, 114.0, 22.55, 114.05])).toBeLessThanOrEqual(15)
    expect(creativeScale([20.0, 110.0, 40.0, 130.0])).toBe(10)
    const s = creativeScale([22.5455, 114.058, 22.5555, 114.068])
    expect(s).toBeGreaterThanOrEqual(3)
    expect(s).toBeLessThanOrEqual(20)
  })

  it('data URI 前缀与保留字符转义（# → %23）', () => {
    const uri = svgToDataUri('<svg xmlns="http://www.w3.org/2000/svg"><rect fill="#a4f150"/></svg>')
    expect(uri.startsWith('data:image/svg+xml;charset=utf-8,')).toBe(true)
    expect(uri).not.toContain('#a4f150')
    expect(uri).toContain('%23a4f150')
  })
})
