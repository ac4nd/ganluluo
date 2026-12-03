/**
 * 形状轨迹详情页（M9 Task 5）：GET /assistant/creative/{id}（登录态必需 + 归属查询，
 * 他人/不存在一律 404）。展示：
 * - 大图地图（CreativeMap fit：weapp 原生 Map include-points 自适应；H5 无地图 key →
 *   组件内 SVG 兜底）
 * - 指标格：相似度 / 贴合率（可选字段，缺省隐藏）/ 环线 km / 接驳 km / 总长 km /
 *   绕行比 ×N.N / 实际半径 m
 * - connector 段（直线连接不可通行）与 has_climb 的显著警示；warnings 列表
 * - 分段列表（kind 徽标 + km + 道路名 labels）
 * - 「返回对话」（navigateBack，兜底回首页）+ 「导出轨迹」（api/track-export.ts：先选格式
 *   GPX / KML / KMZ；weapp 发送到微信聊天、H5 浏览器下载；文件名 {形状}路线.{格式}）；
 *   未登录 → 登录提示卡（M8 游客模式口径，goLoginEntry 由用户确认跳转，不自动 reLaunch）；
 *   404 → 「路线不存在」
 */
import { useCallback, useEffect, useState } from 'react'
import { Text, View } from '@tarojs/components'
import Taro, { useRouter } from '@tarojs/taro'

import { creativeGet, type CreativePayload } from '@/api/assistant'
import { getTokenPair, HOME_PAGE, type ApiError } from '@/api/client'
import { chooseTrackFormat, exportCreativeTrack, exportTrackWithFeedback } from '@/api/track-export'
import { goLoginEntry } from '@/api/guard'
import { CreativeMap } from '@/components/creative-map'
import './index.scss'

const KIND_LABELS: Record<string, string> = {
  road: '路网',
  track: '轨迹',
  access: '接驳',
  connector: '直线连接',
}

const KIND_CLS: Record<string, string> = {
  road: 'road',
  track: 'track',
  access: 'access',
  connector: 'connector',
}

const fmtNum = (v: number): string => v.toFixed(1).replace(/\.0$/, '')

/** 绕行比：×1.3 形态（保留一位小数） */
const fmtRatio = (v: number): string => `×${v.toFixed(1)}`

export default function CreativeDetail() {
  const router = useRouter()
  const routeId = Number(router.params.id)

  // M8 游客模式口径（chat 页同款）：初始登录态只读一次；未登录先出提示卡
  // （goLoginEntry 确认跳转），不发无效请求
  const [authed] = useState<boolean>(() => getTokenPair() !== null)
  const [detail, setDetail] = useState<CreativePayload | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [errorStatus, setErrorStatus] = useState(0)
  const [exporting, setExporting] = useState(false)

  const load = useCallback(async (): Promise<void> => {
    if (!Number.isFinite(routeId) || routeId <= 0) {
      setError('缺少路线 id')
      setLoading(false)
      return
    }
    setLoading(true)
    setError('')
    setErrorStatus(0)
    try {
      const d = await creativeGet(routeId)
      setDetail(d)
    } catch (err) {
      const e = err as ApiError
      setErrorStatus(e?.status ?? 0)
      setError(e?.detail || String(err))
    } finally {
      setLoading(false)
    }
  }, [routeId])

  useEffect(() => {
    if (!authed) {
      setLoading(false)
      return
    }
    void load()
  }, [authed, load])

  const goBack = (): void => {
    void Taro.navigateBack().catch(() => void Taro.reLaunch({ url: HOME_PAGE }))
  }

  /* 导出轨迹：先选格式，再导出；按钮自维护 busy 态（「正在导出…」），提示口径在 exportTrackWithFeedback */
  const doExport = async (): Promise<void> => {
    if (exporting || !detail) return
    const format = await chooseTrackFormat()
    if (!format) return
    setExporting(true)
    void exportTrackWithFeedback(() => exportCreativeTrack(detail.id, `${detail.shape_label}路线`, format))
      .finally(() => setExporting(false))
  }

  /* ---------- 加载 / 错误 / 登录态 ---------- */
  if (!authed) {
    return (
      <View className="crpage">
        <View className="crpage-state">
          <View className="crpage-state-ico">🔐</View>
          <View className="crpage-state-title">形状轨迹需要登录后查看</View>
          <View className="btn btn-primary crpage-state-btn" onClick={() => goLoginEntry()}>
            去登录
          </View>
        </View>
      </View>
    )
  }
  if (loading) {
    return (
      <View className="crpage">
        <View className="crpage-state">加载中…</View>
      </View>
    )
  }
  if (error || !detail) {
    return (
      <View className="crpage">
        <View className="crpage-state">
          <View className="crpage-state-title">{errorStatus === 404 ? '路线不存在' : '加载失败'}</View>
          <View className="crpage-state-sub">{error || '未知错误'}</View>
          <View className="btn btn-ghost crpage-state-btn" onClick={() => void load()}>
            重试
          </View>
          {errorStatus === 401 ? (
            <View className="btn btn-primary crpage-state-btn" onClick={() => goLoginEntry()}>
              去登录
            </View>
          ) : null}
        </View>
      </View>
    )
  }

  const connectorCount = detail.segments.filter((s) => s.kind === 'connector').length
  const start = detail.segments.find((s) => s.points.length > 0)

  return (
    <View className="crpage">
      {/* ---------- M3 顶栏（同 route-detail：返回圆钮 + 居中标题） ---------- */}
      <View className="crpage-topbar">
        <View className="icon-btn" onClick={goBack}>
          ‹
        </View>
        <Text className="crpage-topbar-title">形状轨迹 · {detail.shape_label}</Text>
        <View className="icon-btn crpage-topbar-pad">·</View>
      </View>

      {/* ---------- 大图地图（fit 自适应视野） ---------- */}
      <View className="crpage-map">
        <CreativeMap payload={detail} height={420} fit />
        <View className="crpage-map-cap">
          坐标系 GCJ-02 · {detail.coords === 'gcj02' ? '腾讯底图直读' : '待转换'}
        </View>
      </View>

      {/* ---------- 指标格 ---------- */}
      <View className="crpage-stats">
        <View className="crpage-stat hl">
          <View className="v">{Math.round(detail.similarity * 100)}%</View>
          <View className="k">相似度</View>
        </View>
        {typeof detail.fit_ratio === 'number' ? (
          <View className="crpage-stat">
            <View className="v">{Math.round(detail.fit_ratio * 100)}%</View>
            <View className="k">贴合率</View>
          </View>
        ) : null}
        <View className="crpage-stat">
          <View className="v">{fmtNum(detail.loop_km)}</View>
          <View className="k">环线 km</View>
        </View>
        <View className="crpage-stat">
          <View className="v">{fmtNum(detail.access_km)}</View>
          <View className="k">接驳 km</View>
        </View>
        <View className="crpage-stat">
          <View className="v">{fmtNum(detail.total_km)}</View>
          <View className="k">总长 km</View>
        </View>
        <View className="crpage-stat">
          <View className="v">{fmtRatio(detail.detour_ratio)}</View>
          <View className="k">绕行比</View>
        </View>
        <View className="crpage-stat">
          <View className="v">{Math.round(detail.radius_m)}</View>
          <View className="k">实际半径 m</View>
        </View>
      </View>

      {/* ---------- 显著警示：直线连接 / 攀爬 ---------- */}
      {connectorCount > 0 ? (
        <View className="crpage-notice conn">
          <Text className="n-ico">⚠️</Text>
          <Text className="n-text">有 {connectorCount} 段为直线连接，不可直接通行</Text>
        </View>
      ) : null}
      {detail.has_climb ? (
        <View className="crpage-notice climb">
          <Text className="n-ico">⛰️</Text>
          <Text className="n-text">全程含需要攀爬的路段（via ferrata / SAC T4+），请勿独自前往</Text>
        </View>
      ) : null}

      {/* ---------- warnings 列表 ---------- */}
      {detail.warnings.length > 0 ? (
        <View className="crpage-warns">
          {detail.warnings.map((w, i) => (
            <View key={i} className="crpage-warn">
              {w}
            </View>
          ))}
        </View>
      ) : null}

      {/* ---------- 分段列表 ---------- */}
      <View className="crpage-segs">
        <View className="crpage-segs-head">
          分段详情 · {detail.segments.length} 段
          {detail.anchors_total > 0 ? (
            <Text className="crpage-segs-meta">
              锚点 {detail.anchors_total - detail.anchors_dropped}/{detail.anchors_total}
            </Text>
          ) : null}
        </View>
        {detail.segments.map((seg, i) => (
          <View key={i} className="crpage-seg">
            <View className={`crpage-seg-kind ${KIND_CLS[seg.kind] ?? 'other'}`}>
              {KIND_LABELS[seg.kind] ?? seg.kind}
            </View>
            <View className="crpage-seg-main">
              <View className="crpage-seg-km">
                {fmtNum(seg.km)} km
                {seg.climb ? <Text className="crpage-seg-climb"> · ⛰ 攀爬</Text> : null}
              </View>
              {seg.labels.length > 0 ? (
                <View className="crpage-seg-labels">{seg.labels.join(' · ')}</View>
              ) : null}
            </View>
          </View>
        ))}
        {start ? null : <View className="crpage-seg-empty">该轨迹暂无分段数据</View>}
      </View>

      {/* ---------- 底部操作条：返回对话 + 导出轨迹（GPX / KML / KMZ） ---------- */}
      <View className="crpage-action">
        <View className="crpage-action-row">
          <View className="btn btn-ghost crpage-action-back" onClick={goBack}>
            ← 返回对话
          </View>
          <View
            className={`btn btn-primary crpage-action-main${exporting ? ' is-loading' : ''}`}
            onClick={() => void doExport()}
          >
            {exporting ? '正在导出…' : '导出轨迹'}
          </View>
        </View>
        {/* weapp 没有「下载到手机」：先说明文件去向，免得用户被系统选人界面弄懵 */}
        {process.env.TARO_ENV === 'weapp' ? (
          <View className="crpage-action-hint">
            轨迹文件将发送到微信聊天，可发给「文件传输助手」后在电脑保存
          </View>
        ) : null}
      </View>
    </View>
  )
}
