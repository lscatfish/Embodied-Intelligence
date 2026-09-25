// SPDX-License-Identifier: Apache-2.0
import { flushPromises, shallowMount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  getZones: vi.fn(),
  colorCalibProfile: vi.fn(),
  colorCalibCatalog: vi.fn(),
  imagingBasisGet: vi.fn(),
  imagingBasisCalibrate: vi.fn(),
  imagingBasisClear: vi.fn(),
}))

vi.mock('../../src/api.js', () => ({ api }))

import ColorCalibView from '../../src/views/ColorCalibView.vue'

const basis = (exposure = 8000) => ({
  exposure_us: exposure,
  gain_db: 3.5,
  white_balance: { Red: 1500, Green: 1024, Blue: 1800 },
  captured_at: '2026-09-24T22:30:00',
})

const mountView = () => shallowMount(ColorCalibView, {
  global: { stubs: { ArmMovePanel: true } },
})

describe('ColorCalibView 成像基准面板（#1926 需求 A）', () => {
  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset()
    api.getZones.mockResolvedValue({ zones: [{ key: 'source_area_obs', label: '物块源拍照区', needs_calibration: true }] })
    api.colorCalibProfile.mockResolvedValue({ color_profile: 'default', colors: {} })
    api.colorCalibCatalog.mockResolvedValue({ colors: [] })
  })

  it('未标定时显示自动档，并给出锁定按钮', async () => {
    api.imagingBasisGet.mockResolvedValue({ available: true, mode: 'auto', basis: null })
    const wrapper = mountView()
    await flushPromises()

    // $t 在 tests/setup.js 里被 mock 成回传 key（全仓视图测试同款口径）
    expect(wrapper.text()).toContain('colorCalib.basisAuto')
    expect(wrapper.text()).toContain('colorCalib.basisCalibrate')
  })

  it('点标定后调后端并切到已锁定（含读回的曝光/白平衡）', async () => {
    api.imagingBasisGet.mockResolvedValue({ available: true, mode: 'auto', basis: null })
    api.imagingBasisCalibrate.mockResolvedValue({ ok: true, mode: 'locked', basis: basis() })
    const wrapper = mountView()
    await flushPromises()

    const button = wrapper.findAll('button').find((b) => b.text().includes('colorCalib.basisCalibrate'))
    await button.trigger('click')
    await flushPromises()

    expect(api.imagingBasisCalibrate).toHaveBeenCalledTimes(1)
    expect(wrapper.vm.basisMode).toBe('locked')
    expect(wrapper.text()).toContain('colorCalib.basisLocked')
    // 读回的基准值原样透出给操作员核对（曝光/增益/三通道白平衡）
    expect(wrapper.vm.basisLabel).toEqual({ exposure: 8000, gain: '3.50', r: 1500, g: 1024, b: 1800 })
  })

  it('删除基准后回自动档', async () => {
    api.imagingBasisGet.mockResolvedValue({ available: true, mode: 'locked', basis: basis() })
    api.imagingBasisClear.mockResolvedValue({ ok: true, mode: 'auto', removed: true })
    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.vm.basisMode).toBe('locked')

    await wrapper.vm.onClearBasis()
    await flushPromises()

    expect(wrapper.vm.basisMode).toBe('auto')
    expect(wrapper.vm.basis).toBe(null)
  })

  it('后端不支持（VM 采图）时整块面板隐藏，不打扰颜色标定', async () => {
    api.imagingBasisGet.mockRejectedValue(new Error('当前采图后端不支持成像基准标定'))
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.vm.basisAvailable).toBe(false)
    expect(wrapper.text()).not.toContain('colorCalib.basisTitle')
  })
})
