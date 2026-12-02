/**
 * M9 Task 5 · 形状路线地图（creative payload → 原生 Map / SVG 兜底）：
 * - weapp：原生 <Map>（免 key），polyline = 轮廓灰虚线 + 分段着色（road=accent /
 *   track=accent-2 / access=amber / connector=red，值见 api/assistant
 *   CREATIVE_KIND_COLORS，与 tokens.css 同源）；markers = 起点（callout 起点）+
 *   每个 climb 段首点（callout 攀爬）；fit 时 include-points 全点自适应视野；
 *   onError（创建/鉴权失败）回退 SVG。
 * - H5：@tarojs/components 的 web 版 Map 硬编码百度地图脚本（getscript?ak=…固定
 *   demo AK，见 dist/components/taro-map-core.js），仓库未配置任何地图 key 且
 *   payload 为 GCJ-02（百度底图是 BD-09，直喂会整体偏移）→ H5 一律渲染 SVG 兜底
 *   （routeSvg → data URI → <Image>，scenes.ts 同款双端口径）。
 * payload 坐标已是 GCJ-02（display_payload 出口统一转换），本组件不做二次转换。
 * 纯逻辑（routeSvg/creativeScale/creativeStartPoint/kindColor）在 api/assistant，
 * 本文件只做平台分支与渲染（vitest 不可 import @tarojs/components，测试打在纯函数上）。
 */
import { Image, Map, View } from '@tarojs/components'
import Taro from '@tarojs/taro'
import { useMemo, useState } from 'react'
import type { ComponentProps } from 'react'

import {
  creativeScale,
  creativeStartPoint,
  kindColor,
  routeSvg,
  svgToDataUri,
  type CreativePayload,
} from '@/api/assistant'
import './creative-map.scss'

type MapMarker = NonNullable<ComponentProps<typeof Map>['markers']>[number]
type MapPolyline = NonNullable<ComponentProps<typeof Map>['polyline']>[number]

/** SVG viewBox 宽（设计稿 750 口径下的卡片内宽近似值；等比缩放不受轻微失配影响） */
const VIEW_W = 640

const latlng = (points: [number, number][]): { latitude: number; longitude: number }[] =>
  points.map(([lat, lon]) => ({ latitude: lat, longitude: lon }))

export function CreativeMap({ payload, height, fit = false }: {
  payload: CreativePayload
  /** 渲染高度（px） */
  height: number
  /** 详情页：include-points 自适应视野 */
  fit?: boolean
}): JSX.Element {
  // H5 web 版 Map 无可用 key（百度 demo AK 硬编码 + BD-09 坐标系不符）：直接 SVG 兜底
  const [failed, setFailed] = useState(false)
  const svgUri = useMemo(
    () => svgToDataUri(routeSvg(payload, VIEW_W, height)),
    [payload, height],
  )
  // inline style 的 px 运行时不做 pxtransform：统一走 pxTransform（weapp → rpx / h5 → rem）
  const boxHeight = Taro.pxTransform(height)

  const markers = useMemo(() => {
    const out: MapMarker[] = []
    const start = creativeStartPoint(payload)
    out.push({
      id: 1,
      latitude: start[0],
      longitude: start[1],
      // weapp iconPath 缺省时展示默认大头针；callout 常显承担信息展示
      iconPath: '',
      callout: {
        content: '起点',
        color: '#0d1506',
        fontSize: 12,
        borderRadius: 8,
        borderWidth: 1,
        borderColor: 'rgba(13,21,6,.3)',
        bgColor: '#a4f150',
        padding: 5,
        display: 'ALWAYS',
        textAlign: 'center',
        anchorX: 0,
        anchorY: 0,
      },
    })
    let mid = 2
    for (const seg of payload.segments) {
      if (seg.climb && seg.points.length > 0) {
        out.push({
          id: mid++,
          latitude: seg.points[0][0],
          longitude: seg.points[0][1],
          iconPath: '',
          callout: {
            content: '攀爬',
            color: '#f1f7e6',
            fontSize: 12,
            borderRadius: 8,
            borderWidth: 1,
            borderColor: 'rgba(255,109,90,.5)',
            bgColor: 'rgba(255,109,90,.85)',
            padding: 5,
            display: 'ALWAYS',
            textAlign: 'center',
            anchorX: 0,
            anchorY: 0,
          },
        })
      }
    }
    return out
  }, [payload])

  const polyline = useMemo<MapPolyline[]>(() => {
    const out: MapPolyline[] = []
    if (payload.outline.length >= 2) {
      out.push({ points: latlng(payload.outline), color: '#a7b494', width: 3, dottedLine: true })
    }
    for (const seg of payload.segments) {
      if (seg.points.length >= 2) {
        out.push({ points: latlng(seg.points), color: kindColor(seg.kind), width: 4 })
      }
    }
    return out
  }, [payload])

  if (process.env.TARO_ENV === 'h5' || failed) {
    return (
      <View className="creative-map-fallback" style={{ height: boxHeight }}>
        <Image className="creative-map-svg" mode="aspectFit" src={svgUri} />
      </View>
    )
  }

  const includePoints = fit
    ? [
        { latitude: payload.bounds[0], longitude: payload.bounds[1] },
        { latitude: payload.bounds[2], longitude: payload.bounds[3] },
        ...payload.segments.flatMap((s) => latlng(s.points.slice(0, 1))),
      ]
    : undefined

  return (
    <View className="creative-map-native" style={{ height: boxHeight }}>
      <Map
        className="creative-map-canvas"
        style={{ width: '100%', height: '100%' }}
        latitude={payload.center[0]}
        longitude={payload.center[1]}
        scale={creativeScale(payload.bounds)}
        polyline={polyline}
        markers={markers}
        includePoints={includePoints}
        showLocation={false}
        onError={() => setFailed(true)}
      />
    </View>
  )
}
