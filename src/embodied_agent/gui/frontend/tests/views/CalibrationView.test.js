// SPDX-License-Identifier: Apache-2.0
import { flushPromises, shallowMount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  getZones: vi.fn(),
  getWaypoints: vi.fn(),
  getObservationSites: vi.fn(),
  placementCorrectionStatus: vi.fn(),
  saveZone: vi.fn(),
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
