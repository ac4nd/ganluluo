/**
 * api/track-export.ts（轨迹导出双端封装，GPX / KML / KMZ）回归测试：沿用 client.test.ts 的
 * Taro mock 口径。重点：非 request() 通道也要守同一套约定——API 同源校验、401 单飞刷新后
 * 重试必须带新 token（review Critical-1 同类）、非 2xx 归一化 ApiError；weapp 取消发送不算错误。
 */
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const ENV = vi.hoisted(() => {
  const prev = { TARO_ENV: process.env.TARO_ENV, GL_API_BASE: process.env.GL_API_BASE }
  // 固定 API origin：client.ts 在模块加载时读它拼 BASE_URL，断言里的 URL 不随端变化
  process.env.GL_API_BASE = 'http://api.test'
  return prev
})

const mocks = vi.hoisted(() => ({
  request: vi.fn(),
  getStorageSync: vi.fn(),
  setStorageSync: vi.fn(),
  removeStorageSync: vi.fn(),
  reLaunch: vi.fn(),
  downloadFile: vi.fn(),
  shareFileMessage: vi.fn(),
  readFileSync: vi.fn(),
  canIUse: vi.fn(),
  showActionSheet: vi.fn(),
  showLoading: vi.fn(),
  showToast: vi.fn(),
  showModal: vi.fn(),
}))

vi.mock('@tarojs/taro', () => ({
  default: {
    request: mocks.request,
    getStorageSync: mocks.getStorageSync,
    setStorageSync: mocks.setStorageSync,
    removeStorageSync: mocks.removeStorageSync,
    reLaunch: mocks.reLaunch,
    downloadFile: mocks.downloadFile,
    shareFileMessage: mocks.shareFileMessage,
    getFileSystemManager: () => ({ readFileSync: mocks.readFileSync }),
    canIUse: mocks.canIUse,
    showActionSheet: mocks.showActionSheet,
    showLoading: mocks.showLoading,
    showToast: mocks.showToast,
    showModal: mocks.showModal,
  },
}))

import { TOKEN_KEY } from '../src/api/client'
import {
  TRACK_FORMATS,
  chooseTrackFormat,
  exportCreativeTrack,
  exportRouteTrack,
  exportTrackWithFeedback,
  trackFileName,
} from '../src/api/track-export'

const BASE = 'http://api.test'
const OLD_PAIR = { access_token: 'old-a', refresh_token: 'r1', token_type: 'bearer' }
const NEW_PAIR = { access_token: 'new-a', refresh_token: 'r2', token_type: 'bearer' }

const store: Record<string, unknown> = {}

interface ReqOpt {
  url: string
  header?: Record<string, string>
}

beforeEach(() => {
  for (const k of Object.keys(store)) delete store[k]
  store[TOKEN_KEY] = { ...OLD_PAIR }
  mocks.getStorageSync.mockImplementation((k: string) => store[k])
  mocks.setStorageSync.mockImplementation((k: string, v: unknown) => {
    store[k] = v
  })
  mocks.removeStorageSync.mockImplementation((k: string) => {
    delete store[k]
  })
  mocks.reLaunch.mockImplementation(() => Promise.resolve())
  mocks.request.mockReset()
  mocks.request.mockImplementation((opt: ReqOpt) =>
    Promise.resolve(
      opt.url.endsWith('/auth/refresh')
        ? { statusCode: 200, data: { ...NEW_PAIR } }
        : { statusCode: 500, data: { detail: `unexpected ${opt.url}` } },
    ),
  )
  for (const fn of [
    mocks.downloadFile,
    mocks.shareFileMessage,
    mocks.readFileSync,
    mocks.canIUse,
    mocks.showActionSheet,
    mocks.showLoading,
    mocks.showToast,
    mocks.showModal,
  ]) {
    fn.mockReset()
  }
  mocks.canIUse.mockReturnValue(true)
  mocks.showToast.mockResolvedValue({ errMsg: 'showToast:ok' })
  mocks.showModal.mockResolvedValue({ errMsg: 'showModal:ok' })
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

afterAll(() => {
  if (ENV.TARO_ENV === undefined) delete process.env.TARO_ENV
  else process.env.TARO_ENV = ENV.TARO_ENV
  if (ENV.GL_API_BASE === undefined) delete process.env.GL_API_BASE
  else process.env.GL_API_BASE = ENV.GL_API_BASE
})

describe('trackFileName：文件名主体 → 带扩展名的安全文件名', () => {
  it('保留中文，按所选格式补扩展名（主体自带的轨迹后缀先剥掉）', () => {
    expect(trackFileName('爱心路线', 'gpx')).toBe('爱心路线.gpx')
    expect(trackFileName('爱心路线', 'kmz')).toBe('爱心路线.kmz')
    expect(trackFileName('trail one.GPX', 'kml')).toBe('trail one.kml')
    expect(trackFileName('线路.kmz', 'kmz')).toBe('线路.kmz')
  })

  it('路径分隔符 / 引号 / 控制字符替换为下划线，去掉开头的点', () => {
    expect(trackFileName('../../etc/passwd', 'kml')).toBe('_.._etc_passwd.kml')
    expect(trackFileName('a"b\\c/d:e?f"g<h>i|j', 'gpx')).toBe('a_b_c_d_e_f_g_h_i_j.gpx')
    expect(trackFileName('a"b\rc\nd', 'gpx')).toBe('a_b_c_d.gpx')
  })

  it('空名 / 全空白用兜底文件名', () => {
    expect(trackFileName('   ', 'gpx')).toBe('route.gpx')
    expect(trackFileName('', 'kmz', 'x')).toBe('x.kmz')
  })
})

describe('chooseTrackFormat：格式选择菜单', () => {
  it('菜单三种格式按序排列；tapIndex 映射回格式', async () => {
    expect(TRACK_FORMATS.map((f) => f.value)).toEqual(['gpx', 'kml', 'kmz'])
    for (const [index, format] of (['gpx', 'kml', 'kmz'] as const).entries()) {
      mocks.showActionSheet.mockResolvedValueOnce({ tapIndex: index, errMsg: 'showActionSheet:ok' })
      await expect(chooseTrackFormat()).resolves.toBe(format)
    }
    expect(mocks.showActionSheet).toHaveBeenLastCalledWith({
      itemList: ['GPX · 两步路 / 手表 / 运动 App', 'KML · Google Earth 等', 'KMZ · 压缩的 KML'],
    })
  })

  it('用户取消 → null，不算错误', async () => {
    mocks.showActionSheet.mockRejectedValue({ errMsg: 'showActionSheet:fail cancel' })
    await expect(chooseTrackFormat()).resolves.toBeNull()
  })

  it('越界的 tapIndex → null（不导出未知格式）', async () => {
    mocks.showActionSheet.mockResolvedValue({ tapIndex: 9, errMsg: 'showActionSheet:ok' })
    await expect(chooseTrackFormat()).resolves.toBeNull()
  })
})

describe('weapp：downloadFile → shareFileMessage', () => {
  beforeEach(() => {
    process.env.TARO_ENV = 'weapp'
  })

  it('200：带 Bearer 下载到临时文件，再以所选格式的文件名转发到聊天', async () => {
    mocks.downloadFile.mockResolvedValue({ statusCode: 200, tempFilePath: 'wxfile://tmp_1' })
    mocks.shareFileMessage.mockResolvedValue({ errMsg: 'shareFileMessage:ok' })

    await expect(exportCreativeTrack(12, '爱心路线', 'gpx')).resolves.toBe('shared')

    expect(mocks.downloadFile).toHaveBeenCalledWith({
      url: `${BASE}/assistant/creative/12/gpx`,
      header: { Authorization: 'Bearer old-a' },
    })
    expect(mocks.shareFileMessage).toHaveBeenCalledWith({
      filePath: 'wxfile://tmp_1',
      fileName: '爱心路线.gpx',
    })
    expect(mocks.readFileSync).not.toHaveBeenCalled() // 成功不读文件
  })

  it.each([
    ['kml', '/routes/3/kml', 'x.kml'],
    ['kmz', '/routes/3/kmz', 'x.kmz'],
  ] as const)('路线库 %s：URL 后缀与文件名扩展名随格式', async (format, path, fileName) => {
    mocks.downloadFile.mockResolvedValue({ statusCode: 200, tempFilePath: 'wxfile://tmp_1' })
    mocks.shareFileMessage.mockResolvedValue({ errMsg: 'shareFileMessage:ok' })

    await expect(exportRouteTrack(3, 'x', format)).resolves.toBe('shared')

    expect(mocks.downloadFile.mock.calls[0][0].url).toBe(`${BASE}${path}`)
    expect(mocks.shareFileMessage).toHaveBeenCalledWith({ filePath: 'wxfile://tmp_1', fileName })
  })

  it('Critical-1 同类回归：401 → 刷新 → 重试带新 token，再转发', async () => {
    mocks.downloadFile.mockResolvedValueOnce({ statusCode: 401, tempFilePath: 'wxfile://tmp_401' })
    mocks.downloadFile.mockResolvedValueOnce({ statusCode: 200, tempFilePath: 'wxfile://tmp_2' })
    mocks.shareFileMessage.mockResolvedValue({ errMsg: 'shareFileMessage:ok' })

    await expect(exportCreativeTrack(12, '爱心路线', 'kml')).resolves.toBe('shared')

    expect(mocks.downloadFile).toHaveBeenCalledTimes(2)
    expect(mocks.downloadFile.mock.calls[0][0].header.Authorization).toBe('Bearer old-a')
    expect(mocks.downloadFile.mock.calls[1][0].header.Authorization).toBe('Bearer new-a')
    expect(mocks.shareFileMessage).toHaveBeenCalledWith({
      filePath: 'wxfile://tmp_2',
      fileName: '爱心路线.kml',
    })
    expect(store[TOKEN_KEY]).toMatchObject(NEW_PAIR)
  })

  it('重试最多一次：仍 401 直接抛错，不二次刷新、不转发', async () => {
    mocks.downloadFile.mockResolvedValue({ statusCode: 401, tempFilePath: 'wxfile://tmp_401' })

    await expect(exportCreativeTrack(12, 'a', 'gpx')).rejects.toMatchObject({ status: 401 })

    expect(mocks.request).toHaveBeenCalledTimes(1)
    expect(mocks.shareFileMessage).not.toHaveBeenCalled()
  })

  it('非 200：从临时文件读出后端 detail 归一化，不转发', async () => {
    mocks.downloadFile.mockResolvedValue({ statusCode: 404, tempFilePath: 'wxfile://tmp_err' })
    mocks.readFileSync.mockReturnValue(JSON.stringify({ detail: '该路线没有可导出的轨迹' }))

    await expect(exportRouteTrack(3, 'x', 'gpx')).rejects.toMatchObject({
      status: 404,
      detail: '该路线没有可导出的轨迹',
    })

    expect(mocks.downloadFile.mock.calls[0][0].url).toBe(`${BASE}/routes/3/gpx`)
    expect(mocks.readFileSync).toHaveBeenCalledWith('wxfile://tmp_err', 'utf8')
    expect(mocks.shareFileMessage).not.toHaveBeenCalled()
  })

  it('错误体读不出：按状态码给兜底文案', async () => {
    mocks.downloadFile.mockResolvedValue({ statusCode: 500, tempFilePath: 'wxfile://tmp_err' })
    mocks.readFileSync.mockImplementation(() => {
      throw new Error('read failed')
    })

    await expect(exportRouteTrack(3, 'x', 'gpx')).rejects.toMatchObject({ status: 500 })
    expect(mocks.shareFileMessage).not.toHaveBeenCalled()
  })

  it('用户取消发送：返回 canceled，不抛错', async () => {
    mocks.downloadFile.mockResolvedValue({ statusCode: 200, tempFilePath: 'wxfile://tmp_1' })
    mocks.shareFileMessage.mockRejectedValue({ errMsg: 'shareFileMessage:fail cancel' })

    await expect(exportRouteTrack(3, 'x', 'gpx')).resolves.toBe('canceled')
  })

  it('转发失败：归一化为 ApiError（status 0）', async () => {
    mocks.downloadFile.mockResolvedValue({ statusCode: 200, tempFilePath: 'wxfile://tmp_1' })
    mocks.shareFileMessage.mockRejectedValue(new Error('no permission'))

    await expect(exportRouteTrack(3, 'x', 'gpx')).rejects.toMatchObject({
      status: 0,
      detail: '发送文件失败：no permission',
    })
  })

  it('基础库不支持 shareFileMessage：先于下载失败，不白下一遍', async () => {
    mocks.canIUse.mockReturnValue(false)

    await expect(exportRouteTrack(3, 'x', 'gpx')).rejects.toMatchObject({
      detail: '当前微信版本不支持发送文件，请升级微信后重试',
    })
    expect(mocks.downloadFile).not.toHaveBeenCalled()
  })

  it('downloadFile 网络 fail：归一化为 ApiError（status 0）', async () => {
    mocks.downloadFile.mockRejectedValue({ errMsg: 'downloadFile:fail timeout' })

    await expect(exportRouteTrack(3, 'x', 'gpx')).rejects.toMatchObject({
      status: 0,
      detail: '下载失败：downloadFile:fail timeout',
    })
  })
})

describe('H5：fetch → Blob → <a download>', () => {
  beforeEach(() => {
    process.env.TARO_ENV = 'h5'
    vi.useFakeTimers({ toFake: ['setTimeout'] }) // blob URL 延迟 revoke 的 60s 定时器
  })

  interface AnchorStub {
    href: string
    download: string
    rel: string
    click: ReturnType<typeof vi.fn>
    remove: ReturnType<typeof vi.fn>
  }

  /** 最小 document 桩：createElement('a') 返回可断言的锚点，body.appendChild 记调用 */
  function installAnchorStub(): { anchor: AnchorStub; appendChild: ReturnType<typeof vi.fn> } {
    const anchor: AnchorStub = { href: '', download: '', rel: '', click: vi.fn(), remove: vi.fn() }
    const appendChild = vi.fn()
    vi.stubGlobal('document', {
      createElement: (tag: string) => {
        expect(tag).toBe('a')
        return anchor
      },
      body: { appendChild },
    })
    return { anchor, appendChild }
  }

  it('200：带 Bearer 拉取，Blob 以 <a download> 触发浏览器下载', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response('<gpx/>', { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)
    const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => undefined)
    const { anchor, appendChild } = installAnchorStub()

    await expect(exportCreativeTrack(12, '爱心路线', 'gpx')).resolves.toBe('downloaded')

    expect(fetchMock).toHaveBeenCalledWith(`${BASE}/assistant/creative/12/gpx`, {
      headers: { Authorization: 'Bearer old-a' },
    })
    expect(anchor.href).toMatch(/^blob:/)
    expect(anchor.download).toBe('爱心路线.gpx')
    expect(appendChild).toHaveBeenCalledWith(anchor)
    expect(anchor.click).toHaveBeenCalledTimes(1)
    expect(anchor.remove).toHaveBeenCalledTimes(1)
    expect(revoke).not.toHaveBeenCalled() // 不立即释放：个别浏览器 click 后才异步读 blob
    vi.runAllTimers()
    expect(revoke).toHaveBeenCalledWith(anchor.href)
  })

  it.each([
    ['kml', '/assistant/creative/12/kml', '爱心路线.kml', 'application/vnd.google-earth.kml+xml'],
    ['kmz', '/routes/3/kmz', '导出验证线.kmz', 'application/vnd.google-earth.kmz'],
  ] as const)('%s：URL 与文件名随格式，响应内容原样进 Blob', async (format, path, fileName, type) => {
    const body = format === 'kmz' ? new Uint8Array([0x50, 0x4b, 0x05, 0x06]) : '<kml/>'
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
      new Response(body, { status: 200, headers: { 'Content-Type': type } })))
    let captured: Blob | null = null
    vi.spyOn(URL, 'createObjectURL').mockImplementation((blob: Blob | MediaSource) => {
      captured = blob as Blob
      return 'blob:mock'
    })
    const { anchor } = installAnchorStub()

    const run = path.startsWith('/routes/')
      ? exportRouteTrack(3, '导出验证线', format)
      : exportCreativeTrack(12, '爱心路线', format)
    await expect(run).resolves.toBe('downloaded')

    expect(anchor.download).toBe(fileName)
    expect(anchor.href).toBe('blob:mock')
    expect(anchor.click).toHaveBeenCalledTimes(1)
    // KMZ 是二进制压缩包：不能被当成文本解码，Blob 的类型与字节都要与响应一致
    expect(captured).not.toBeNull()
    expect(captured!.type).toBe(type)
    expect(new Uint8Array(await captured!.arrayBuffer())).toEqual(
      format === 'kmz' ? new Uint8Array([0x50, 0x4b, 0x05, 0x06]) : new TextEncoder().encode('<kml/>'))
  })

  it('Critical-1 同类回归：401 → 刷新 → 重试带新 token', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'expired' }), { status: 401 }))
      .mockResolvedValueOnce(new Response('<kml/>', { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)
    installAnchorStub()

    await expect(exportRouteTrack(3, 'x', 'kml')).resolves.toBe('downloaded')

    expect(fetchMock.mock.calls[0][1].headers.Authorization).toBe('Bearer old-a')
    expect(fetchMock.mock.calls[1][1].headers.Authorization).toBe('Bearer new-a')
  })

  it('非 2xx：以后端 detail 归一化，不触发下载', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ detail: '该路线没有可导出的轨迹' }), { status: 404 }),
      ),
    )
    const { anchor } = installAnchorStub()

    await expect(exportRouteTrack(3, 'x', 'kmz')).rejects.toMatchObject({
      status: 404,
      detail: '该路线没有可导出的轨迹',
    })
    expect(anchor.click).not.toHaveBeenCalled()
  })

  it('fetch 网络异常：归一化为 ApiError（status 0）', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Failed to fetch')))
    installAnchorStub()

    await expect(exportRouteTrack(3, 'x', 'gpx')).rejects.toMatchObject({
      status: 0,
      detail: '下载失败：Failed to fetch',
    })
  })
})

describe('exportTrackWithFeedback：结果 / 错误提示（不用遮罩式 loading）', () => {
  it('成功：按结果 toast（weapp 已发送 / H5 已开始下载）', async () => {
    await exportTrackWithFeedback(async () => 'downloaded')
    expect(mocks.showToast).toHaveBeenCalledWith({ title: '已开始下载', icon: 'success', duration: 1500 })

    mocks.showToast.mockClear()
    await exportTrackWithFeedback(async () => 'shared')
    expect(mocks.showToast).toHaveBeenCalledWith({ title: '已发送到聊天', icon: 'success', duration: 1500 })
    // 遮罩式 loading 会盖在 weapp 系统选人界面上：全程不用
    expect(mocks.showLoading).not.toHaveBeenCalled()
  })

  it('用户取消发送：不提示', async () => {
    await exportTrackWithFeedback(async () => 'canceled')
    expect(mocks.showToast).not.toHaveBeenCalled()
    expect(mocks.showModal).not.toHaveBeenCalled()
  })

  it('失败：showModal 展示完整错误文案', async () => {
    await exportTrackWithFeedback(async () => {
      throw Object.assign(new Error('x'), { status: 404, detail: '该路线没有可导出的轨迹' })
    })
    expect(mocks.showToast).not.toHaveBeenCalled()
    expect(mocks.showModal).toHaveBeenCalledWith({
      title: '导出失败',
      content: '该路线没有可导出的轨迹',
      showCancel: false,
      confirmColor: '#a4f150',
    })
  })
})
