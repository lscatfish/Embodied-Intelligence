// SPDX-License-Identifier: Apache-2.0
import { flushPromises, shallowMount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  getZones: vi.fn(),
  getWaypoints: vi.fn(),
  getObservationSites: vi.fn(),
  placementCorrectionStatus: vi.fn(),
  saveZone: vi.fn(),
  getTrayProfile: vi.fn(),
  trayProfileStart: vi.fn(),
  trayProfileCapture: vi.fn(),
  trayProfileCommit: vi.fn(),
  trayProfileCancel: vi.fn(),
}))

vi.mock('../../src/api.js', () => ({ api }))

import CalibrationView from '../../src/views/CalibrationView.vue'

const zones = () => ({
  zones: [
    { key: 'scene_obs', label: '任务一拍照区', pose: null, pinned: false },
    { key: 'task_card_obs', label: '任务二卡拍照区', pose: null, pinned: false },
    { key: 'source_area_obs', label: '物块源拍照区', pose: null, pinned: false },
    { key: 'target_area_obs', label: '托盘拍照区', pose: null, pinned: false },
  ],
})
const waypoints = () => ({
  source_area_obs: { note: '物块源拍照区' },
  target_area_obs: { note: '托盘拍照区' },
})
// 已示教点位（x/y/z 存在 → trayWaypoints 候选；未示教点不含坐标）
const taughtWaypoints = () => ({
  source_area_obs: { note: '物块源拍照区', x: 0.3, y: 0.0, z: 0.1 },
  target_area_obs: { note: '托盘拍照区', x: 0.3, y: 0.0, z: 0.1 },
  not_taught_obs: { note: '未示教点', x: 0, y: 0, z: 0 },
})
const sites = (taught = { source: false, target: false }) => ({
  sites: [
    {
      site_id: 'source_main', label: '物块区主观察位', waypoint: 'source_area_obs', note: '',
      taught: taught.source, pinned: false, priority: 10, enabled: true, candidate_roles: ['block_area'],
      base_site_id: null,
    },
    {
      site_id: 'target_main', label: '托盘区主观察位', waypoint: 'target_area_obs', note: '',
      taught: taught.target, pinned: false, priority: 10, enabled: true, candidate_roles: ['tray_area'],
      base_site_id: null,
    },
    {
      site_id: 'task_card', label: '任务卡观察位', waypoint: 'task_card_obs', note: '',
      taught: false, pinned: false, priority: 10, enabled: true, candidate_roles: ['task_card_1', 'task_card_2'],
      base_site_id: null,
    },
  ],
})

const mountView = () => shallowMount(CalibrationView, {
  // 标定页含「放置校正」入口 router-link，测试环境未装路由，显式 stub 避免解析告警
  global: { stubs: { 'router-link': true } },
})

describe('CalibrationView 保存拍照区点位刷新观察点（issue #1087）', () => {
  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset()
    api.getZones.mockResolvedValue(zones())
    api.getWaypoints.mockResolvedValue(waypoints())
    api.getObservationSites.mockResolvedValue(sites())
    api.placementCorrectionStatus.mockResolvedValue({ samples: [], session: {} })
    api.saveZone.mockResolvedValue({ ok: true, warning: null })
    // 托盘建档卡读取挂载（issue #1401）：空态默认值
    api.getTrayProfile.mockResolvedValue({ profile: null, session: { stage: 'idle', collected_slots: [], missing_slots: [], evidence_ids: [], captured_waypoints: [], last_capture_waypoint: null } })
  })

  it('保存拍照区点位后重新拉取观察点，分组主观察位 taught 同步落盘状态', async () => {
    const wrapper = mountView()
    await flushPromises()
    // 挂载期已拉取一次；保存前展示未示教
    expect(api.getObservationSites).toHaveBeenCalledTimes(1)
    expect(wrapper.vm.stationsView[0].main.taught).toBe(false)

    // 保存后后端点位已示教（taught 翻转），刷新应重新拉取并覆盖展示
    api.getObservationSites.mockResolvedValueOnce(sites({ source: true }))
    await wrapper.vm.onSaveZone('source_area_obs')
    await flushPromises()

    expect(api.getObservationSites).toHaveBeenCalledTimes(2)
    expect(wrapper.vm.stationsView[0].main.taught).toBe(true)
  })

  it('保存带扫点可达性软警告时仅 toast 提示，观察点仍刷新', async () => {
    api.saveZone.mockResolvedValue({ ok: true, warning: '扫点可达性预警' })
    const wrapper = mountView()
    await flushPromises()
    expect(api.getObservationSites).toHaveBeenCalledTimes(1)

    api.getObservationSites.mockResolvedValueOnce(sites({ target: true }))
    await wrapper.vm.onSaveZone('target_area_obs')
    await flushPromises()

    expect(wrapper.vm.message).toBe('扫点可达性预警')
    expect(wrapper.vm.messageIsError).toBe(true)
    expect(api.getObservationSites).toHaveBeenCalledTimes(2)
    expect(wrapper.vm.stationsView[1].main.taught).toBe(true)
  })
})

// ─── 静态托盘构型档案建档（issue #1401） ───
const traySlots = () => ['T_RED', 'T_ORANGE', 'T_YELLOW', 'T_GREEN', 'T_BLUE', 'T_PURPLE'].map((slot_id) => ({
  slot_id, x_m: 0.1, y_m: 0.05, direction_deg: 0.0,
}))
const trayIdle = () => ({
  profile: null,
  session: {
    stage: 'idle', collected_slots: [], missing_slots: traySlots().map((s) => s.slot_id),
    evidence_ids: [], captured_waypoints: [], last_capture_waypoint: null,
  },
})
const trayCollecting = (missing = []) => ({
  profile: null,
  session: {
    stage: 'collecting',
    collected_slots: traySlots().filter((s) => !missing.includes(s.slot_id)),
    missing_slots: missing,
    evidence_ids: ['target_area_obs_RED.jpg'],
    captured_waypoints: ['target_area_obs'],
    last_capture_waypoint: 'target_area_obs',
  },
})
const trayCommitted = (revision = 1) => ({
  profile: {
    revision, profile_id: 'p', model_id: 'M', created_at: '2026-09-05T00:00:00+00:00',
    geometry_digest: 'abcdef123456', evidence_ids: ['a.jpg'], slots: traySlots(),
  },
  session: trayIdle().session,
})

describe('CalibrationView 托盘建档卡（issue #1401）', () => {
  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset()
    api.getZones.mockResolvedValue(zones())
    api.getWaypoints.mockResolvedValue(taughtWaypoints())
    api.getObservationSites.mockResolvedValue(sites())
    api.placementCorrectionStatus.mockResolvedValue({ samples: [], session: {} })
    api.getTrayProfile.mockResolvedValue(trayIdle())
    api.trayProfileCapture.mockResolvedValue(trayCollecting())
    vi.spyOn(window, 'confirm').mockReturnValue(true)
  })

  it('挂载加载托盘档案状态：无档案空态，会话 idle 六槽缺失', async () => {
    const wrapper = mountView()
    await flushPromises()
    expect(api.getTrayProfile).toHaveBeenCalledTimes(1)
    expect(wrapper.vm.trayProfile.profile).toBeNull()
    expect(wrapper.vm.traySession.stage).toBe('idle')
    expect(wrapper.vm.traySession.missing_slots).toHaveLength(6)
  })

  it('无已示教观察位时清空 v-model、禁用采帧并提示先示教', async () => {
    api.getWaypoints.mockResolvedValue(waypoints())  // 全部未示教/无坐标
    const wrapper = mountView()
    await flushPromises()
    // 下拉无候选 → 不默认选中未示教点（避免配置默认 target_area_obs 直采）
    expect(wrapper.vm.trayWaypoints).toHaveLength(0)
    expect(wrapper.vm.trayCaptureWaypoint).toBe('')

    api.trayProfileStart.mockResolvedValue(trayCollecting())
    await wrapper.vm.onTrayStart()
    const captureButton = wrapper.findAll('button').find((btn) => btn.text() === 'trayProfile.capture')
    expect(captureButton.attributes('disabled')).toBeDefined()
    expect(wrapper.find('.hint.warn').text()).toBe('trayProfile.waypointMissingHint')
  })

  it('开始建档 → 会话 collecting；采帧后已集齐槽位与缺失槽更新', async () => {
    api.trayProfileStart.mockResolvedValue(trayCollecting(['T_GREEN', 'T_PURPLE']))
    const wrapper = mountView()
    await flushPromises()

    await wrapper.vm.onTrayStart()
    expect(api.trayProfileStart).toHaveBeenCalledTimes(1)
    expect(wrapper.vm.traySession.stage).toBe('collecting')
    expect(wrapper.vm.traySession.missing_slots).toEqual(['T_GREEN', 'T_PURPLE'])

    api.trayProfileCapture.mockResolvedValue(trayCollecting())
    await wrapper.vm.onTrayCapture()
    expect(api.trayProfileCapture).toHaveBeenCalledWith('target_area_obs')
    expect(wrapper.vm.traySession.missing_slots).toHaveLength(0)
    expect(wrapper.vm.traySession.evidence_ids).toHaveLength(1)
  })

  it('六槽未集齐时提交按钮禁用；提交成功提示新 revision', async () => {
    api.trayProfileStart.mockResolvedValue(trayCollecting(['T_PURPLE']))
    const wrapper = mountView()
    await flushPromises()
    await wrapper.vm.onTrayStart()

    await wrapper.setData({ trayModelId: '标准托盘-A' })
    // 面板内 commit 按钮：六槽未集齐时 disabled
    expect(wrapper.find('button.primary').attributes('disabled')).toBeDefined()

    api.trayProfileCapture.mockResolvedValue(trayCollecting())
    await wrapper.vm.onTrayCapture()
    api.trayProfileCommit.mockResolvedValue(trayCommitted(1))
    await wrapper.vm.onTrayCommit()
    expect(api.trayProfileCommit).toHaveBeenCalledWith('标准托盘-A')
    expect(wrapper.vm.traySession.stage).toBe('idle')
    expect(wrapper.vm.trayProfile.profile.revision).toBe(1)
    expect(wrapper.vm.message).toContain('trayProfile.commitSuccess')
    expect(wrapper.vm.trayModelId).toBe('')
  })

  it('提交失败：面板展示失败信息与「旧档案未受影响」，档案保持原样', async () => {
    api.trayProfileStart.mockResolvedValue(trayCollecting())
    const wrapper = mountView()
    await flushPromises()
    await wrapper.vm.onTrayStart()
    await wrapper.vm.onTrayCapture()

    api.trayProfileCommit.mockRejectedValue(new Error('六槽未集齐（缺 T_PURPLE），不接受部分槽建档'))
    await wrapper.vm.onTrayCommit()
    expect(wrapper.vm.trayFailure).toContain('六槽未集齐')
    expect(wrapper.find('.notice.warn').text()).toContain('trayProfile.archiveIntact')
    expect(wrapper.vm.trayProfile.profile).toBeNull()
    expect(wrapper.vm.traySession.stage).toBe('collecting')
  })

  it('取消建档：回到 idle 且不产生档案', async () => {
    api.trayProfileStart.mockResolvedValue(trayCollecting())
    const wrapper = mountView()
    await flushPromises()
    await wrapper.vm.onTrayStart()

    api.trayProfileCancel.mockResolvedValue(trayIdle())
    await wrapper.vm.onTrayCancel()
    expect(api.trayProfileCancel).toHaveBeenCalledTimes(1)
    expect(wrapper.vm.traySession.stage).toBe('idle')
    expect(wrapper.vm.trayProfile.profile).toBeNull()
  })
})
