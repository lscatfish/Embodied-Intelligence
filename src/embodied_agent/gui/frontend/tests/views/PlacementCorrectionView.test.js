// SPDX-License-Identifier: Apache-2.0
import { flushPromises, shallowMount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  placementCorrectionStatus: vi.fn(),
  placementCorrectionSession: vi.fn(),
  placementCorrectionSettings: vi.fn(),
  placementCorrectionStart: vi.fn(),
  placementCorrectionStepConfirm: vi.fn(),
  placementCorrectionCancel: vi.fn(),
  placementCorrectionContinue: vi.fn(),
  placementCorrectionEnd: vi.fn(),
  placementCorrectionActivate: vi.fn(),
  placementCorrectionDelete: vi.fn(),
}))

vi.mock('../../src/api.js', () => ({ api }))

// SerialPoller 替身（照 ArmMovePanel.test.js 惯例）：捕获 task/options，start/stop 可断言
const pollers = vi.hoisted(() => [])
vi.mock('../../src/serial_poller.js', () => ({
  SerialPoller: class {
    constructor(task, options) {
      this.task = task
      this.options = options
      this.start = vi.fn()
      this.stop = vi.fn()
      pollers.push(this)
    }
  },
}))

import PlacementCorrectionView from '../../src/views/PlacementCorrectionView.vue'

const mountView = () => shallowMount(PlacementCorrectionView)

const fullStatus = (stage, extra = {}) => ({
  session: { stage, sequence: [], current: stage === 'idle' ? null : stage, step: 'locating_block', ...extra },
  samples: [{
    id: 's1', timestamp: '2026-09-01T10:00:00', block_color: 'RED', tray_color: 'BLUE',
    calibration_valid: true, status: { active: true, abnormal: false },
  }],
  settings: { approach_margin_mm: 2 },
  layer_fingerprints: {},
})

// /session 端点载荷：扁平会话投影（无 session 键、无 samples）
const sessionProjection = (stage) => ({
  stage,
  step: 'manual',
  sequence: [],
  current: stage,
  boundary_remaining: { translation_mm: 10, rotation_deg: 5 },
})

describe('PlacementCorrectionView 会话轮询（issue #1079 统一 SerialPoller）', () => {
  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset()
    api.placementCorrectionStatus.mockResolvedValue(fullStatus('idle'))
    pollers.length = 0
    vi.spyOn(window, 'confirm').mockReturnValue(true)
  })

  it('idle 态不建轮询器；start 乐观置 automatic 即建轮询，期轮全量状态', async () => {
    const wrapper = mountView()
    await flushPromises()
    expect(pollers.length).toBe(0)

    let resolveStart
    api.placementCorrectionStart.mockImplementation(() => new Promise((resolve) => { resolveStart = resolve }))
    api.placementCorrectionStatus.mockResolvedValue(fullStatus('automatic'))
    await wrapper.find('input[type="checkbox"]').setValue(true)
    await wrapper.find('button.primary').trigger('click')
    await flushPromises()

    // 乐观 automatic（start POST 在途）已驱动轮询建立
    expect(wrapper.vm.stage).toBe('automatic')
    expect(pollers.length).toBe(1)
    expect(pollers[0].start).toHaveBeenCalled()
    expect(pollers[0].options.intervalMs).toBe(500)

    api.placementCorrectionStatus.mockClear()
    await pollers[0].task('sig')
    expect(api.placementCorrectionStatus).toHaveBeenCalledWith({ signal: 'sig' })
    resolveStart()
    await flushPromises()
  })

  it('start 在途时丢弃「无会话」旧响应，防乐观 automatic 态被回滚', async () => {
    const wrapper = mountView()
    await flushPromises()

    let resolveStart
    api.placementCorrectionStart.mockImplementation(() => new Promise((resolve) => { resolveStart = resolve }))
    await wrapper.find('input[type="checkbox"]').setValue(true)
    await wrapper.find('button.primary').trigger('click')
    await flushPromises()
    const poller = pollers[0]

    // 早于后端建会话的 idle 旧响应应被丢弃
    poller.options.onResult(fullStatus('idle'))
    await flushPromises()
    expect(wrapper.vm.stage).toBe('automatic')

    // start 返回后终态刷新接管（automatic → manual）
    api.placementCorrectionStatus.mockResolvedValue(fullStatus('manual'))
    resolveStart()
    await flushPromises()
    expect(wrapper.vm.stage).toBe('manual')
  })

  it('manual 期只轮 /session，投影写 status.session 不动样本', async () => {
    api.placementCorrectionStatus.mockResolvedValue(fullStatus('manual'))
    const wrapper = mountView()
    await flushPromises()
    expect(pollers.length).toBe(1)
    const poller = pollers[0]

    api.placementCorrectionStatus.mockClear()
    api.placementCorrectionSession.mockClear()
    await poller.task('sig')
    expect(api.placementCorrectionStatus).not.toHaveBeenCalled()
    expect(api.placementCorrectionSession).toHaveBeenCalledWith({ signal: 'sig' })

    poller.options.onResult(sessionProjection('manual'))
    await flushPromises()
    expect(wrapper.vm.stage).toBe('manual')
    expect(wrapper.vm.status.session.boundary_remaining.translation_mm).toBe(10)
    expect(wrapper.vm.status.samples.length).toBe(1)
  })

  it('confirm 收口 complete 后停止轮询器', async () => {
    api.placementCorrectionStatus.mockResolvedValue(fullStatus('manual'))
    const wrapper = mountView()
    await flushPromises()
    const poller = pollers[0]
    expect(poller.stop).not.toHaveBeenCalled()

    // confirm 步完成后视图拉全量状态收口（confirm 端点响应本身不被写状态）
    api.placementCorrectionStepConfirm.mockResolvedValue({})
    api.placementCorrectionStatus.mockResolvedValue(fullStatus('complete'))
    wrapper.findComponent({ name: 'CalibrationStepCard' }).vm.$emit('confirm')
    await flushPromises()

    expect(api.placementCorrectionStepConfirm).toHaveBeenCalledWith('manual')
    expect(wrapper.vm.stage).toBe('complete')
    expect(poller.stop).toHaveBeenCalled()
    expect(wrapper.vm.poller).toBe(null)
  })

  it('恢复中会话（mounted 即 automatic）建立轮询，卸载停止', async () => {
    api.placementCorrectionStatus.mockResolvedValue(fullStatus('automatic'))
    const wrapper = mountView()
    await flushPromises()
    expect(pollers.length).toBe(1)
    expect(pollers[0].start).toHaveBeenCalled()

    wrapper.unmount()
    expect(pollers[0].stop).toHaveBeenCalled()
  })
})
