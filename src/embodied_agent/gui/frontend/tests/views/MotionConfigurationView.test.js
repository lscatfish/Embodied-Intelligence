// SPDX-License-Identifier: Apache-2.0
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

import MotionConfigurationView from '../../src/views/MotionConfigurationView.vue'
import { makeMotionConfiguration } from '../fixtures/motion.js'

const api = vi.hoisted(() => ({
  getMotionConfiguration: vi.fn(),
  getMotionProfiles: vi.fn(),
  updateMotionConfiguration: vi.fn(),
}))

vi.mock('../../src/api.js', () => ({ api }))

const mountView = async () => {
  const wrapper = mount(MotionConfigurationView)
  await flushPromises()
  return wrapper
}

describe('MotionConfigurationView', () => {
  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset()
    api.getMotionConfiguration.mockResolvedValue(makeMotionConfiguration())
    api.getMotionProfiles.mockResolvedValue({ available: false, profiles: [], message: '机器人离线' })
  })

  it('集中确认全部超档风险并提交完整配置和三元组', async () => {
    api.updateMotionConfiguration.mockResolvedValue(makeMotionConfiguration({
      revision: 8,
      assignments: {
        approach_source: 'FAST',
        release_block: 'VERY_FAST',
      },
    }))
    const wrapper = await mountView()
    wrapper.vm.draft.approach_source = 'FAST'
    wrapper.vm.draft.release_block = 'VERY_FAST'
    await nextTick()

    wrapper.vm.requestSave()
    await nextTick()

    expect(api.updateMotionConfiguration).not.toHaveBeenCalled()
    expect(wrapper.vm.confirmRisks).toEqual([
      {
        action_id: 'approach_source',
        label: '接近物块',
        selected_profile: 'FAST',
        recommended_max: 'SLOW',
      },
      {
        action_id: 'release_block',
        label: '释放物块',
        selected_profile: 'VERY_FAST',
        recommended_max: 'MEDIUM',
      },
    ])

    wrapper.vm.confirmAndSave()
    await flushPromises()

    expect(api.updateMotionConfiguration).toHaveBeenCalledWith(
      7,
      {
        approach_source: 'FAST',
        release_block: 'VERY_FAST',
      },
      [
        {
          action_id: 'approach_source',
          selected_profile: 'FAST',
          recommended_max: 'SLOW',
        },
        {
          action_id: 'release_block',
          selected_profile: 'VERY_FAST',
          recommended_max: 'MEDIUM',
        },
      ],
    )
    expect(wrapper.vm.configuration.revision).toBe(8)
    expect(wrapper.vm.dirtyCount).toBe(0)
    expect(wrapper.vm.saved).toBe(true)
  })

  it('取消风险确认时不发送保存请求', async () => {
    const wrapper = await mountView()
    wrapper.vm.draft.approach_source = 'FAST'
    wrapper.vm.requestSave()
    await nextTick()

    wrapper.vm.cancelConfirmation()

    expect(wrapper.vm.confirmRisks).toEqual([])
    expect(api.updateMotionConfiguration).not.toHaveBeenCalled()
  })

  it('revision 冲突时保留本地草稿，只有明确确认后才重新加载', async () => {
    api.updateMotionConfiguration.mockRejectedValue({
      status: 409,
      detail: { reason: 'revision_conflict', current_revision: 9 },
    })
    const wrapper = await mountView()
    wrapper.vm.draft.approach_source = 'MEDIUM'

    await wrapper.vm.saveDraft([])

    expect(wrapper.vm.conflictRevision).toBe(9)
    expect(wrapper.vm.draft.approach_source).toBe('MEDIUM')
    const initialLoads = api.getMotionConfiguration.mock.calls.length

    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    await wrapper.vm.reloadAfterConflict()
    expect(api.getMotionConfiguration).toHaveBeenCalledTimes(initialLoads)
    expect(wrapper.vm.draft.approach_source).toBe('MEDIUM')

    api.getMotionConfiguration.mockResolvedValue(makeMotionConfiguration({ revision: 9 }))
    confirm.mockReturnValue(true)
    await wrapper.vm.reloadAfterConflict()

    expect(api.getMotionConfiguration).toHaveBeenCalledTimes(initialLoads + 1)
    expect(wrapper.vm.configuration.revision).toBe(9)
    expect(wrapper.vm.draft.approach_source).toBe('SLOW')
  })

  it('Lua profiles 读取失败时仍可加载和编辑本地配置', async () => {
    api.getMotionProfiles.mockRejectedValue(new Error('机器人离线'))

    const wrapper = await mountView()

    expect(wrapper.vm.configuration).not.toBeNull()
    expect(wrapper.vm.profiles).toEqual({
      available: false,
      profiles: [],
      message: 'motionConfig.unavailable',
    })
    wrapper.vm.draft.approach_source = 'MEDIUM'
    await nextTick()
    expect(wrapper.vm.dirtyCount).toBe(1)
    expect(wrapper.findAll('select')).toHaveLength(2)
  })

  it('服务端要求补充超档确认时使用返回的完整风险列表', async () => {
    const risks = [
      {
        action_id: 'approach_source',
        label: '接近物块',
        selected_profile: 'FAST',
        recommended_max: 'SLOW',
      },
    ]
    api.updateMotionConfiguration.mockRejectedValue({
      status: 409,
      detail: { reason: 'override_confirmation_required', risks },
    })
    const wrapper = await mountView()
    wrapper.vm.draft.approach_source = 'FAST'

    await wrapper.vm.saveDraft([])

    expect(wrapper.vm.confirmRisks).toEqual(risks)
    expect(wrapper.vm.draft.approach_source).toBe('FAST')
  })
})
