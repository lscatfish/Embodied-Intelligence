// SPDX-License-Identifier: Apache-2.0
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

import AssemblyHeightsView from '../../src/views/AssemblyHeightsView.vue'

const api = vi.hoisted(() => ({
  getAssemblyHeights: vi.fn(),
  updateAssemblyHeights: vi.fn(),
}))

vi.mock('../../src/api.js', () => ({ api }))

const NINE_COLORS = ['RED', 'ORANGE', 'YELLOW', 'GREEN', 'BLUE', 'PURPLE', 'CYAN', 'PINK', 'BROWN']

const emptyHeights = () => Object.fromEntries(NINE_COLORS.map(color => [color, null]))

const makeProfile = (overrides = {}) => ({
  revision: 1,
  updated_at: '2026-09-04T00:00:00+00:00',
  heights_mm: emptyHeights(),
  ...overrides,
})

const mountView = async () => {
  const wrapper = mount(AssemblyHeightsView)
  await flushPromises()
  return wrapper
}

describe('AssemblyHeightsView', () => {
  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset()
    api.getAssemblyHeights.mockResolvedValue(makeProfile())
  })

  it('加载后渲染九色输入并展示 30/28 顶面规格说明', async () => {
    api.getAssemblyHeights.mockResolvedValue(makeProfile({
      heights_mm: { ...emptyHeights(), RED: 30.5 },
    }))
    const wrapper = await mountView()

    expect(wrapper.findAll('input')).toHaveLength(9)
    expect(wrapper.vm.draft.RED).toBe('30.5')
    expect(wrapper.vm.draft.CYAN).toBe('')
    // 顶面规格仅作说明（30/28 不写进高度字段）
    expect(wrapper.text()).toContain('30 mm')
    expect(wrapper.text()).toContain('28 mm')
    // 无「默认填 30」按钮：仅保存/放弃两个操作按钮
    expect(wrapper.findAll('button')).toHaveLength(2)
    expect(wrapper.vm.isDirty).toBe(false)
  })

  it('修改后保存提交完整九色与 expected_revision', async () => {
    api.updateAssemblyHeights.mockResolvedValue(makeProfile({
      revision: 2,
      heights_mm: { ...emptyHeights(), RED: 30.5 },
    }))
    const wrapper = await mountView()
    wrapper.vm.draft.RED = '30.5'
    await nextTick()
    expect(wrapper.vm.isDirty).toBe(true)

    await wrapper.vm.saveDraft()

    expect(api.updateAssemblyHeights).toHaveBeenCalledWith(1, {
      RED: 30.5, ORANGE: null, YELLOW: null, GREEN: null, BLUE: null, PURPLE: null,
      CYAN: null, PINK: null, BROWN: null,
    })
    expect(wrapper.vm.profile.revision).toBe(2)
    expect(wrapper.vm.isDirty).toBe(false)
    expect(wrapper.vm.saved).toBe(true)
  })

  it('放弃修改恢复已保存档案', async () => {
    api.getAssemblyHeights.mockResolvedValue(makeProfile({
      heights_mm: { ...emptyHeights(), RED: 30.5 },
    }))
    const wrapper = await mountView()
    wrapper.vm.draft.RED = '40'
    wrapper.vm.draft.CYAN = '28'
    await nextTick()
    expect(wrapper.vm.isDirty).toBe(true)

    wrapper.vm.discardDraft()

    expect(wrapper.vm.draft.RED).toBe('30.5')
    expect(wrapper.vm.draft.CYAN).toBe('')
    expect(wrapper.vm.isDirty).toBe(false)
    expect(api.updateAssemblyHeights).not.toHaveBeenCalled()
  })

  it('revision 冲突保留草稿并提示重新加载', async () => {
    api.updateAssemblyHeights.mockRejectedValue({
      status: 409,
      detail: { reason: 'revision_conflict', current_revision: 7 },
    })
    const wrapper = await mountView()
    wrapper.vm.draft.RED = '30.5'

    await wrapper.vm.saveDraft()

    expect(wrapper.vm.conflictRevision).toBe(7)
    expect(wrapper.vm.draft.RED).toBe('30.5')
    const loadsBefore = api.getAssemblyHeights.mock.calls.length

    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    await wrapper.vm.reloadAfterConflict()
    expect(api.getAssemblyHeights).toHaveBeenCalledTimes(loadsBefore)

    api.getAssemblyHeights.mockResolvedValue(makeProfile({ revision: 7 }))
    confirm.mockReturnValue(true)
    await wrapper.vm.reloadAfterConflict()
    expect(api.getAssemblyHeights).toHaveBeenCalledTimes(loadsBefore + 1)
    expect(wrapper.vm.profile.revision).toBe(7)
  })

  it('非法值（非正数）不发送保存', async () => {
    const wrapper = await mountView()
    wrapper.vm.draft.RED = '-5'
    await nextTick()

    wrapper.vm.requestSave()

    expect(api.updateAssemblyHeights).not.toHaveBeenCalled()
    expect(wrapper.vm.error).not.toBe('')
  })

  it('保存失败（非 409）展示错误并保留草稿', async () => {
    api.updateAssemblyHeights.mockRejectedValue(new Error('服务端拒绝'))
    const wrapper = await mountView()
    wrapper.vm.draft.RED = '30.5'

    await wrapper.vm.saveDraft()

    expect(wrapper.vm.error).toBe('服务端拒绝')
    expect(wrapper.vm.draft.RED).toBe('30.5')
  })
})
