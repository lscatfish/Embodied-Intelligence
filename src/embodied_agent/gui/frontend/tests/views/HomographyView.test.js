// SPDX-License-Identifier: Apache-2.0
import { flushPromises, shallowMount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  homographyStart: vi.fn(),
  homographyStatus: vi.fn(),
  homographyShapes: vi.fn(),
  homographySession: vi.fn(),
  homographyStepConfirm: vi.fn(),
  planeSession: vi.fn(),
  colorCalibCatalog: vi.fn(),
}))

vi.mock('../../src/api.js', () => ({ api }))

import HomographyView from '../../src/views/HomographyView.vue'
import { colorCatalogState } from '../../src/stores/colorCatalog.js'

const mountView = () => shallowMount(HomographyView)

// 后端 start 的 409 契约（sweep.py：已有会话且非 force 时抛结构化 detail）
const makeConflictError = () => {
  const err = new Error('已有进行中的标定会话')
  err.status = 409
  err.detail = {
    message: '已有进行中的标定会话',
    session: { tier_index: 0, point_index: 2, points_per_tier: 9, total_points: 27 },
  }
  return err
}

describe('HomographyView onHomoStart 自定义网格 ≥8 点校验（issue #1820）', () => {
  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset()
    api.homographyStatus.mockResolvedValue({ model: { calibrated: false, plane_calibrated: false } })
    api.homographyShapes.mockResolvedValue({ shapes: [] })
    api.homographySession.mockResolvedValue({ active: false })
    api.planeSession.mockResolvedValue({ active: false })
    api.colorCalibCatalog.mockResolvedValue({ colors: [] })
  })

  it('自定义 2×3（6 点 < 8）直接拦下：notify 报错、不发 start 请求、不进入会话态', async () => {
    const wrapper = mountView()
    await flushPromises()
    wrapper.vm.gridShape = 'custom'
    wrapper.vm.gridCols = 2
    wrapper.vm.gridRows = 3
    await wrapper.vm.onHomoStart()

    expect(api.homographyStart).not.toHaveBeenCalled()
    expect(wrapper.vm.messageIsError).toBe(true)
    expect(wrapper.vm.homoActive).toBe(false)
  })

  it('自定义 3×3（9 点 ≥ 8）放行：正常发 start（拼 grid3x3）', async () => {
    api.homographyStart.mockResolvedValue({ phase: 'locate', anchor: { x: 0.1, y: 0.2, z: 0.3 } })
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    const wrapper = mountView()
    await flushPromises()
    wrapper.vm.gridShape = 'custom'
    wrapper.vm.gridCols = 3
    wrapper.vm.gridRows = 3
    await wrapper.vm.onHomoStart()

    expect(api.homographyStart).toHaveBeenCalledTimes(1)
    expect(api.homographyStart).toHaveBeenCalledWith(expect.objectContaining({ shape: 'grid3x3' }))
    expect(wrapper.vm.homoActive).toBe(true)
  })
})

describe('HomographyView onHomoStart 409 冲突重试（issue #1076）', () => {
  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset()
    api.homographyStatus.mockResolvedValue({ model: { calibrated: false, plane_calibrated: false } })
    api.homographyShapes.mockResolvedValue({ shapes: [] })
    api.homographySession.mockResolvedValue({ active: false })
    api.planeSession.mockResolvedValue({ active: false })
    api.colorCalibCatalog.mockResolvedValue({ colors: [] })
    api.homographyStart.mockResolvedValue({ phase: 'locate', anchor: { x: 0, y: 0, z: 0 } })
    vi.spyOn(window, 'confirm').mockReturnValue(true)
  })

  it('409 确认后 force 重试失败：notify 错误提示 + busy 复位 + 不进入会话态（不再静默）', async () => {
    const wrapper = mountView()
    await flushPromises()
    api.homographyStart
      .mockRejectedValueOnce(makeConflictError())
      .mockRejectedValueOnce(new Error('运动会话建立失败：连接断开'))

    await wrapper.vm.onHomoStart()

    expect(api.homographyStart).toHaveBeenCalledTimes(2)
    expect(api.homographyStart).toHaveBeenLastCalledWith(expect.objectContaining({ force: true }))
    expect(wrapper.vm.message).toBe('运动会话建立失败：连接断开')
    expect(wrapper.vm.messageIsError).toBe(true)
    expect(wrapper.vm.busy).toBe(false)
    expect(wrapper.vm.homoActive).toBe(false)
  })

  it('409 确认后 force 重试成功：进入会话态（guard 不误伤成功路径）', async () => {
    const wrapper = mountView()
    await flushPromises()
    api.homographyStart
      .mockRejectedValueOnce(makeConflictError())
      .mockResolvedValueOnce({ phase: 'locate', anchor: { x: 0.1, y: 0.2, z: 0.3 } })

    await wrapper.vm.onHomoStart()

    expect(api.homographyStart).toHaveBeenCalledTimes(2)
    expect(api.homographyStart).toHaveBeenLastCalledWith(expect.objectContaining({ force: true }))
    expect(wrapper.vm.homoActive).toBe(true)
    expect(wrapper.vm.phase).toBe('locate')
    expect(wrapper.vm.busy).toBe(false)
  })

  it('409 确认拒绝：静默返回且不发 force 请求', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm')
    confirmSpy.mockReset()
    confirmSpy.mockReturnValueOnce(true)   // anchorPreconfirm
    confirmSpy.mockReturnValueOnce(false)  // conflictConfirm（409 分支）
    const wrapper = mountView()
    await flushPromises()
    api.homographyStart.mockRejectedValueOnce(makeConflictError())

    await wrapper.vm.onHomoStart()

    expect(api.homographyStart).toHaveBeenCalledTimes(1)
    expect(api.homographyStart).not.toHaveBeenCalledWith(expect.objectContaining({ force: true }))
    expect(wrapper.vm.message).toBe('')
    expect(wrapper.vm.homoActive).toBe(false)
    expect(wrapper.vm.busy).toBe(false)
  })
})

describe('HomographyView 颜色目录消费（issue #1824）', () => {
  // 九色目录行（服务端有序：红橙黄绿蓝紫青粉棕；tray_allowed 与生产一致：青/粉/棕
  // 无槽位为 false）；zh 用占位值以锁死 zh/hex 均来自 catalog 行、组件不复制第二套色表
  const CATALOG_9 = ['RED', 'ORANGE', 'YELLOW', 'GREEN', 'BLUE', 'PURPLE', 'CYAN', 'PINK', 'BROWN'].map(
    (en) => ({
      en,
      zh: `${en}_ZH`,
      display_hex: `#${en}`,
      block_edge_mm: 30.0,
      tray_allowed: !['CYAN', 'PINK', 'BROWN'].includes(en),
    }),
  )

  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset()
    api.homographyStatus.mockResolvedValue({ model: { calibrated: false, plane_calibrated: false } })
    api.homographyShapes.mockResolvedValue({ shapes: [] })
    api.homographySession.mockResolvedValue({ active: false })
    api.planeSession.mockResolvedValue({ active: false })
    api.colorCalibCatalog.mockResolvedValue({ colors: CATALOG_9 })
    // store 是模块级单例且 loaded 后缓存：复位后由 mounted 的 loadColorCatalog 经公开
    // 加载路径填充（跨 describe 的既有用例可能已把 loaded 置真）
    const state = colorCatalogState()
    state.colors = []
    state.loaded = false
    state.error = null
  })

  afterEach(() => {
    const state = colorCatalogState()
    state.colors = []
    state.loaded = false
    state.error = null
  })

  it('colors 计算属性 = catalog 六色子集（红橙黄绿蓝紫），zh/hex 取自 catalog 行', async () => {
    const wrapper = mountView()
    await flushPromises()

    expect(api.colorCalibCatalog).toHaveBeenCalledTimes(1)
    expect(wrapper.vm.colors.map((c) => c.en)).toEqual(['RED', 'ORANGE', 'YELLOW', 'GREEN', 'BLUE', 'PURPLE'])
    expect(wrapper.vm.colors[0]).toEqual(CATALOG_9[0])
    expect(wrapper.vm.colors[0].zh).toBe('RED_ZH')
  })

  it('catalog 加载失败时 colors 为空（store 契约：不回退手写色表）', async () => {
    colorCatalogState().colors = []
    colorCatalogState().loaded = false
    api.colorCalibCatalog.mockRejectedValue(new Error('HTTP 503'))
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.vm.colors).toEqual([])
  })
})


describe('HomographyView 斜角自检（issue #1863）', () => {
  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset()
    api.homographyStatus.mockResolvedValue({ model: { calibrated: false, plane_calibrated: false } })
    api.homographyShapes.mockResolvedValue({ shapes: [] })
    api.homographySession.mockResolvedValue({ active: false })
    api.planeSession.mockResolvedValue({ active: false })
    api.colorCalibCatalog.mockResolvedValue({ colors: [] })
  })

  const selfcheckPass = {
    ok: true, done: true, step: 'selfcheck', phase: 'review',
    state: 'passed', passed: true, corrected: true, pre_rotated: true,
    alpha_deg: 220.0, beta_deg: 177.6, lever: 0.723,
    residual_mm: [0.02, -0.03], solved_e_mm: [-3.06, 0.69], world_offset_mm: [-3.06, 0.69],
  }

  it('一键自检：confirm selfcheck → 结果回填（α/杠杆/残差/e/已校正/通过）', async () => {
    api.homographyStepConfirm.mockResolvedValueOnce(selfcheckPass)
    const wrapper = mountView()
    await flushPromises()
    wrapper.vm.homoActive = true
    wrapper.vm.phase = 'selfcheck'

    await wrapper.vm.onSelfCheck()

    expect(api.homographyStepConfirm).toHaveBeenCalledWith('selfcheck')
    expect(wrapper.vm.selfcheckResult).toMatchObject({ passed: true, corrected: true, lever: 0.723 })
    expect(wrapper.vm.selfcheckResult.solved_e_mm).toEqual([-3.06, 0.69])
    expect(wrapper.vm.phase).toBe('review')  // applyStepResult 已回填游标派生相位
    expect(wrapper.vm.selfcheckRunning).toBe(false)
    expect(wrapper.vm.messageIsError).toBe(false)
  })

  it('未通过：结果保留 + 中文指引提示（重新锚定/检查摆放）', async () => {
    api.homographyStepConfirm.mockResolvedValueOnce({ ...selfcheckPass, passed: false, state: 'blocked' })
    const wrapper = mountView()
    await flushPromises()
    wrapper.vm.homoActive = true
    wrapper.vm.phase = 'selfcheck'

    await wrapper.vm.onSelfCheck()

    expect(wrapper.vm.selfcheckResult.passed).toBe(false)
    expect(wrapper.vm.selfcheckResult.state).toBe('blocked')
    expect(wrapper.vm.messageIsError).toBe(true)  // 未通过走错误提示通道
    expect(wrapper.vm.message).toContain('selfcheckBlockedHint')  // 中文指引键（i18l 未接线时为键名）
  })

  it('会话恢复：session.selfcheck 存档回填 selfcheckResult', async () => {
    api.homographySession.mockResolvedValueOnce({
      active: true, phase: 'review', color: 'RED', records: [],
      sequence: [], current: 'review', view: {},
      selfcheck: { state: 'passed', passed: true, alpha_deg: 220.0, lever: 0.723, residual_mm: [0.0, 0.0], solved_e_mm: [-3.06, 0.69], corrected: true, world_offset_mm: [-3.06, 0.69], pre_rotated: true },
    })
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.vm.selfcheckResult.passed).toBe(true)
    expect(wrapper.vm.selfcheckResult.solved_e_mm).toEqual([-3.06, 0.69])
  })
})