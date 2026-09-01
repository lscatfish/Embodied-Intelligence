// SPDX-License-Identifier: Apache-2.0
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  debugArmPose: vi.fn(),
  debugArmStatus: vi.fn(),
  motionActive: vi.fn(),
  motionStepOptions: vi.fn(),
  motionActivate: vi.fn(),
  motionDeactivate: vi.fn(),
  motionJog: vi.fn(),
  gotoWaypoint: vi.fn(),
  getWaypoints: vi.fn(),
  debugArmGetLimits: vi.fn(),
}))

vi.mock('../../src/api.js', () => ({ api }))

// SerialPoller 替身：不真正轮询，捕获 fetcher/onResult 供测试驱动（issue #667 期 4a）
const pollers = vi.hoisted(() => [])
vi.mock('../../src/serial_poller.js', () => ({
  SerialPoller: class {
    constructor(fetcher, { onResult }) {
      this.fetcher = fetcher
      this.onResult = onResult
      pollers.push(this)
    }
    start() {}
    stop() {}
    refresh() {
      return Promise.resolve()
    }
  },
}))

// 拍照预览自包含组件与本面板三态无关，mock 掉避免其内部请求
vi.mock('../../src/components/ArmSnapshot.vue', () => ({
  default: { name: 'ArmSnapshot', render: () => null },
}))

import ArmMovePanel from '../../src/components/ArmMovePanel.vue'

function mountPanel(props = {}) {
  return mount(ArmMovePanel, { props })
}

// 轮询回访的完整位姿载荷（模板 v-if="pose" 为真后逐字段取值，缺字段会渲染崩溃）
const POSE = { x: 0.3, y: 0, z: 0.15, rx_deg: 0, ry_deg: 0, rz_deg: 0 }

function emitPoll(active) {
  // 驱动面板轮询回调：位姿/连接 + 统一运动控制激活态
  const poller = pollers[pollers.length - 1]
  poller.onResult([POSE, { connected: true }, { active }])
}

describe('ArmMovePanel 统一运动控制三态（issue #667 期 4，4c 终态）', () => {
  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset()
    api.getWaypoints.mockResolvedValue({})
    // 离散步长档位表后端单源（issue #704）：/motion/step-options 下发生产常量，
    // 测试 mock 用与后端一致的代表性值（单源一致性由后端契约测试锁）
    api.motionStepOptions.mockResolvedValue({
      placement: { translation: [0.1, 0.5, 1, 2, 5, 10], rotation: [0.1, 0.5, 1, 2, 5] },
      verticality: { rotation: [0.1, 0.5, 1, 2, 5] },
    })
    pollers.length = 0
  })

  it('本模块已激活：显示已激活徽标与释放按钮，jog 可用', async () => {
    const wrapper = mountPanel({ module: 'debug' })
    await flushPromises()
    emitPoll('debug')
    await flushPromises()
    expect(wrapper.text()).toContain('motionControl.ownedBadge')
    expect(wrapper.text()).toContain('motionControl.deactivate')
    expect(wrapper.find('.pad button').attributes('disabled')).toBeUndefined()
    // 键盘 jog 同样放行
    expect(wrapper.vm.motionOwns).toBe(true)
  })

  it('他模块激活：显示占用文案与强制接管按钮，jog 禁用', async () => {
    const wrapper = mountPanel({ module: 'debug' })
    await flushPromises()
    emitPoll('homography')
    await flushPromises()
    expect(wrapper.text()).toContain('motionControl.occupiedBy')
    expect(wrapper.text()).toContain('motionControl.forceTakeover')
    expect(wrapper.find('.pad button').attributes('disabled')).toBeDefined()
    expect(wrapper.vm.motionOwns).toBe(false)
  })

  it('无激活者：显示未激活徽标与激活按钮，jog 禁用', async () => {
    const wrapper = mountPanel({ module: 'debug' })
    await flushPromises()
    emitPoll(null)
    await flushPromises()
    expect(wrapper.text()).toContain('motionControl.idleBadge')
    expect(wrapper.text()).toContain('motionControl.activate')
    expect(wrapper.find('.pad button').attributes('disabled')).toBeDefined()
  })

  it('强制接管按钮经 force=true 调激活端点，409 时用服务端 active 刷新三态', async () => {
    api.motionActivate.mockRejectedValue(Object.assign(new Error('occupied'), {
      status: 409,
      detail: { active: 'homography', message: '机械臂正被 homography 占用' },
    }))
    const wrapper = mountPanel({ module: 'debug' })
    await flushPromises()
    emitPoll('homography')
    await flushPromises()

    await wrapper.find('h3 .act-btn.warn').trigger('click')
    await flushPromises()

    expect(api.motionActivate).toHaveBeenCalledWith('debug', true)
    expect(wrapper.vm.motionActive).toBe('homography')
    expect(wrapper.text()).toContain('motionControl.occupiedBy')
  })

  it('空闲态激活按钮不传 force（普通激活语义）', async () => {
    api.motionActivate.mockResolvedValue({ ok: true, active: 'debug' })
    const wrapper = mountPanel({ module: 'debug' })
    await flushPromises()
    emitPoll(null)
    await flushPromises()

    await wrapper.find('h3 .act-btn').trigger('click')
    await flushPromises()

    expect(api.motionActivate).toHaveBeenCalledWith('debug', false)
  })

  it('面板 jog 恒走统一点动端点（module 必填，4c 终态：旧 debug 通道已删）', async () => {
    api.motionJog.mockResolvedValue({ ok: true })
    const wrapper = mountPanel({ module: 'debug' })
    await flushPromises()
    emitPoll('debug')
    await flushPromises()

    await wrapper.vm.jog('x', 1)
    await flushPromises()

    expect(api.motionJog).toHaveBeenCalledWith('debug', 'x', 1, wrapper.vm.posStep, wrapper.vm.rotStep)
    expect(api.motionJog).toHaveBeenCalledTimes(1)
  })

  it('点位前往被统一运动控制闸拒（409）：按 detail.active 渲染本地化占用/未激活提示（issue #1062）', async () => {
    // 会话模块持 hub 期间（前端门控失效或租约过期的竞态）：占用文案带激活者 ID
    api.gotoWaypoint.mockRejectedValue(Object.assign(new Error('occupied'), {
      status: 409,
      detail: { active: 'agent', message: '机械臂正被 agent 占用' },
    }))
    const wrapper = mountPanel({ module: 'debug' })
    await flushPromises()
    emitPoll('debug')
    await flushPromises()

    wrapper.vm.wpName = 'home'
    await wrapper.vm.goto()
    await flushPromises()

    expect(api.gotoWaypoint).toHaveBeenCalledWith('home')
    expect(wrapper.vm.msg.kind).toBe('fail')
    expect(wrapper.vm.msg.text).toContain('agent')

    // hub 空闲（未激活任何模块）：提示先激活本页控制，而非裸服务端字符串
    api.gotoWaypoint.mockRejectedValue(Object.assign(new Error('idle'), {
      status: 409,
      detail: { active: null, message: '运动控制尚未激活任何模块' },
    }))
    await wrapper.vm.goto()
    await flushPromises()
    expect(wrapper.vm.msg.kind).toBe('fail')
    expect(wrapper.vm.msg.text).toContain('激活')
  })

  it('compact 标定页面板（compact + module="debug"）三态与统一 jog 照常', async () => {
    api.motionActivate.mockResolvedValue({ ok: true, active: 'debug' })
    api.motionJog.mockResolvedValue({ ok: true })
    const wrapper = mountPanel({ compact: true, module: 'debug' })
    await flushPromises()

    // 空闲态：激活按钮可用，激活后 jog 走统一端点（恢复 4a 前即用性）
    emitPoll(null)
    await flushPromises()
    expect(wrapper.text()).toContain('motionControl.idleBadge')
    await wrapper.find('h3 .act-btn').trigger('click')
    await flushPromises()
    expect(api.motionActivate).toHaveBeenCalledWith('debug', false)
    emitPoll('debug')
    await flushPromises()
    await wrapper.vm.jog('z', -1)
    await flushPromises()
    expect(api.motionJog).toHaveBeenCalledWith('debug', 'z', -1, wrapper.vm.posStep, wrapper.vm.rotStep)

    // 会话持 hub 期间：占用呈现 + 写操作禁用
    emitPoll('homography')
    await flushPromises()
    expect(wrapper.text()).toContain('motionControl.occupiedBy')
    expect(wrapper.find('.pad button').attributes('disabled')).toBeDefined()
  })

  it('已激活态点释放：调 deactivate 并以响应 active 更新三态', async () => {
    api.motionDeactivate.mockResolvedValue({ ok: true, active: null })
    const wrapper = mountPanel({ module: 'debug' })
    await flushPromises()
    emitPoll('debug')
    await flushPromises()

    await wrapper.find('h3 .act-btn').trigger('click')
    await flushPromises()

    expect(api.motionDeactivate).toHaveBeenCalledWith('debug')
    expect(wrapper.vm.motionActive).toBeNull()
    expect(wrapper.text()).toContain('motionControl.activate')
  })

  it('激活态轮询并入既有位姿轮询（pose+status+active 三项，心跳带身份）', async () => {
    mountPanel({ module: 'debug' })
    await flushPromises()
    const poller = pollers[pollers.length - 1]

    await poller.fetcher({})
    expect(api.debugArmPose).toHaveBeenCalledTimes(1)
    // 心跳带身份（期 4c 评审修复）：motionActive 携带本面板 module，
    // 后端仅轮询者=持有者时续租（其他模块轮询只读不续）
    expect(api.motionActive).toHaveBeenCalledTimes(1)
    expect(api.motionActive).toHaveBeenCalledWith('debug', expect.anything())
  })

  it('会话模块（tool）被 debug 占用：显示占用文案且无强制接管按钮（issue #667 期 4b）', async () => {
    const wrapper = mountPanel({ compact: true, module: 'tool' })
    await flushPromises()
    emitPoll('debug')
    await flushPromises()
    expect(wrapper.text()).toContain('motionControl.occupiedBy')
    // 强制接管仅对 debug 开放：会话模块面板不提供接管入口（防误抢）
    expect(wrapper.find('h3 .act-btn').exists()).toBe(false)
    expect(wrapper.find('.pad button').attributes('disabled')).toBeDefined()
    expect(wrapper.vm.motionOwns).toBe(false)
  })

  it('会话模块（tool）仅平移：旋转键组与旋转滑块隐藏，显示仅平移提示（期 4b 评审 major-1；#735 homography 退役后 tool 为代表）', async () => {
    const wrapper = mountPanel({ compact: true, module: 'tool' })
    await flushPromises()
    const text = wrapper.text()
    expect(text).toContain('debugView.arm.translate')  // 平移键组保留
    expect(text).not.toContain('debugView.arm.rotate')  // 旋转键组隐藏（服务端对旋转轴一律拒绝）
    expect(text).not.toContain('debugView.arm.rotStep')  // 旋转步长滑块随旋转键组一并隐藏
    expect(text).toContain('motionControl.translationOnly')  // 仅平移提示（旧 jogHint 语义承接）
    expect(wrapper.findAll('.pad').length).toBe(1)  // 只剩平移 pad
  })

  it('会话模块（tool）键盘旋转键不触发 jog，平移键照常（期 4b 评审 major-1）', async () => {
    api.motionJog.mockResolvedValue({ ok: true })
    const wrapper = mountPanel({ compact: true, module: 'tool' })
    await flushPromises()
    emitPoll('tool')
    await flushPromises()

    const key = (code) => ({ code, repeat: false, target: {}, preventDefault: () => {} })
    wrapper.vm.onKeydown(key('KeyO'))  // Roll+（旋转）
    wrapper.vm.onKeydown(key('KeyL'))  // Yaw+（旋转）
    await flushPromises()
    expect(api.motionJog).not.toHaveBeenCalled()

    wrapper.vm.onKeydown(key('KeyW'))  // X+（平移）
    await flushPromises()
    expect(api.motionJog).toHaveBeenCalledWith('tool', 'x', 1, wrapper.vm.posStep, wrapper.vm.rotStep)
  })

  it('会话模块步长滑块对齐后端闭区间 0.5~10mm，debug 保持 1~50 档（期 4b 评审 major-2）', async () => {
    const session = mountPanel({ compact: true, module: 'plane' })
    await flushPromises()
    const sessionRange = session.find('input[type=range]')  // 会话面板首个 range 即平移步长（旋转滑块已隐藏）
    expect(sessionRange.attributes('min')).toBe('0.5')
    expect(sessionRange.attributes('max')).toBe('10')
    expect(sessionRange.attributes('step')).toBe('0.5')

    const debug = mountPanel({ module: 'debug' })
    await flushPromises()
    const debugRange = debug.find('input[type=range]')
    expect(debugRange.attributes('min')).toBe('1')
    expect(debugRange.attributes('max')).toBe('50')
    expect(debugRange.attributes('step')).toBe('1')
  })

  it('会话模块（tool）空闲态可自救重激活：激活按钮不传 force，jog 走统一端点', async () => {
    api.motionActivate.mockResolvedValue({ ok: true, active: 'tool' })
    api.motionJog.mockResolvedValue({ ok: true, module: 'tool', phase: 'tip' })
    const wrapper = mountPanel({ compact: true, module: 'tool' })
    await flushPromises()

    // 场景：会话被 debug 强抢后释放（hub 空闲、会话仍在）——空闲态普通激活
    emitPoll(null)
    await flushPromises()
    expect(wrapper.text()).toContain('motionControl.idleBadge')
    await wrapper.find('h3 .act-btn').trigger('click')
    await flushPromises()
    expect(api.motionActivate).toHaveBeenCalledWith('tool', false)

    // 本模块激活后 jog 按 module 分发到会话通道
    emitPoll('tool')
    await flushPromises()
    await wrapper.vm.jog('z', -1)
    await flushPromises()
    expect(api.motionJog).toHaveBeenCalledWith('tool', 'z', -1, wrapper.vm.posStep, wrapper.vm.rotStep)
  })

  it('会话模块（verticality）仅旋转：平移键组与平移滑块隐藏，键盘平移键不触发（期 4c）', async () => {
    api.motionJog.mockResolvedValue({ ok: true })
    const wrapper = mountPanel({ compact: true, module: 'verticality' })
    await flushPromises()
    emitPoll('verticality')
    await flushPromises()
    const text = wrapper.text()
    expect(text).not.toContain('debugView.arm.translate')  // 平移键组隐藏（服务端对平移轴一律拒绝）
    expect(text).toContain('debugView.arm.rotate')  // 旋转键组保留
    expect(text).toContain('motionControl.rotationOnly')  // 仅旋转提示
    expect(wrapper.findAll('.pad').length).toBe(1)  // 只剩旋转 pad

    const key = (code) => ({ code, repeat: false, target: {}, preventDefault: () => {} })
    wrapper.vm.onKeydown(key('KeyW'))  // X+（平移）
    wrapper.vm.onKeydown(key('KeyQ'))  // Z+（平移）
    await flushPromises()
    expect(api.motionJog).not.toHaveBeenCalled()

    wrapper.vm.onKeydown(key('KeyO'))  // Roll+（旋转）
    await flushPromises()
    expect(api.motionJog).toHaveBeenCalledWith('verticality', 'roll', 1, wrapper.vm.posStep, wrapper.vm.rotStep)
  })

  it('离散档位模块（placement/verticality）步长用下拉且档位经 /motion/step-options 下发（期 4c；#704 单源）', async () => {
    const placement = mountPanel({ compact: true, module: 'placement' })
    await flushPromises()
    expect(api.motionStepOptions).toHaveBeenCalled()  // 档位表来自后端端点，前端无字面量
    // select = 平移/旋转两个步长下拉（sliders 区在前）+ 点位下拉（waypoints）；步长无滑块
    const selects = placement.findAll('select')
    expect(selects.length).toBe(3)
    expect(placement.find('input[type=range]').exists()).toBe(false)
    const translationOptions = selects[0].findAll('option').map((o) => o.text())
    expect(translationOptions).toEqual(['0.1 mm', '0.5 mm', '1 mm', '2 mm', '5 mm', '10 mm'])
    const rotationOptions = selects[1].findAll('option').map((o) => o.text())
    expect(rotationOptions).toEqual(['0.1 °', '0.5 °', '1 °', '2 °', '5 °'])

    const verticality = mountPanel({ compact: true, module: 'verticality' })
    await flushPromises()
    expect(verticality.findAll('select').length).toBe(2)  // 仅旋转步长 + 点位下拉（不平移）
  })
})
