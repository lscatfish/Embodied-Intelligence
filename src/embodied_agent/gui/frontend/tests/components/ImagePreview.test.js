// SPDX-License-Identifier: Apache-2.0
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import { nextTick } from 'vue'

import ImagePreview from '../../src/components/ImagePreview.vue'
import { makeTaskRecord, makeTaskSession } from '../fixtures/task_image.js'

describe('ImagePreview', () => {
  // 时限 10s：CI 慢机 jsdom 环境装载慢曾超 vitest 默认 5s（本地全套 tests 2.6s；断言面不变）
  it('人工选择历史图片后暂停跟随，并可回到最新图片', { timeout: 10000 }, async () => {
    const first = makeTaskRecord()
    const second = makeTaskRecord({
      record_id: 'record-2',
      sequence: 2,
      revision: 2,
      image_url: '/api/images/task-2.jpg',
    })
    const wrapper = mount(ImagePreview, {
      props: { session: makeTaskSession({ revision: 2, records: [first, second] }) },
    })

    await wrapper.findAll('button.record')[0].trigger('click')
    expect(wrapper.vm.selected.record_id).toBe('record-1')
    expect(wrapper.vm.followLatest).toBe(false)

    const third = makeTaskRecord({
      record_id: 'record-3',
      sequence: 3,
      revision: 3,
      image_url: '/api/images/task-3.jpg',
    })
    await wrapper.setProps({
      session: makeTaskSession({ revision: 3, records: [first, second, third] }),
    })
    await nextTick()

    expect(wrapper.vm.selected.record_id).toBe('record-1')
    expect(wrapper.vm.newCount).toBe(1)
    expect(wrapper.text()).toContain('imagePreview.newPhotos')

    const followButton = wrapper.findAll('button').find(button => button.text() === 'imagePreview.backToLatest')
    await followButton.trigger('click')
    expect(wrapper.vm.selected.record_id).toBe('record-3')
    expect(wrapper.vm.followLatest).toBe(true)
    expect(wrapper.text()).not.toContain('imagePreview.newPhotos')
  })

  it('图片图源变化和加载成功都会清除旧错误', async () => {
    const wrapper = mount(ImagePreview, {
      props: { session: makeTaskSession() },
    })
    const image = wrapper.find('.media img')

    await image.trigger('error')
    expect(wrapper.text()).toContain('imagePreview.imageUnavailable')

    await wrapper.setProps({
      session: makeTaskSession({
        revision: 2,
        records: [makeTaskRecord({ revision: 2, image_url: '/api/images/task-2.jpg' })],
      }),
    })
    expect(wrapper.text()).not.toContain('imagePreview.imageUnavailable')

    await wrapper.find('.media img').trigger('error')
    expect(wrapper.text()).toContain('imagePreview.imageUnavailable')
    await wrapper.find('.media img').trigger('load')
    expect(wrapper.text()).not.toContain('imagePreview.imageUnavailable')
  })

  it('后端不提供检测框时保留原图并显示明确提示', () => {
    const wrapper = mount(ImagePreview, {
      props: { session: makeTaskSession() },
    })

    expect(wrapper.find('.media img').attributes('src')).toContain('/api/images/task-1.jpg?v=1')
    expect(wrapper.text()).toContain('imagePreview.noOverlay')
  })

  it('block 目标指令走叠放文案分支，tray 目标沿用托盘文案（issue #1809 字段迁移）', () => {
    const block = mount(ImagePreview, {
      props: {
        session: makeTaskSession({
          activity: {
            code: 'starting_assembly_step',
            params: { block_color: '蓝', target_kind: 'block', target_color: '红' },
            step: 1,
            total: 2,
            last_result: null,
          },
        }),
      },
    })
    expect(block.vm.activityHeadline).toBe('imagePreview.activity.currentBlockInstruction')
    expect(block.vm.hasAssemblyInstruction).toBe(true)

    const tray = mount(ImagePreview, {
      props: {
        session: makeTaskSession({
          activity: {
            code: 'starting_assembly_step',
            params: { block_color: '蓝', target_kind: 'tray', target_color: '黄' },
            step: 1,
            total: 2,
            last_result: null,
          },
        }),
      },
    })
    expect(tray.vm.activityHeadline).toBe('imagePreview.activity.currentInstruction')
    expect(tray.vm.hasAssemblyInstruction).toBe(true)
  })
})
