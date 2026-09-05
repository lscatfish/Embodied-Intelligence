// SPDX-License-Identifier: Apache-2.0
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import { nextTick } from 'vue'

import ImagePreview from '../../src/components/ImagePreview.vue'
import en from '../../src/locales/en.json'
import zh from '../../src/locales/zh.json'
import { makeTaskRecord, makeTaskSession } from '../fixtures/task_image.js'

// 以真实 locale JSON 解析键（测试基建默认 $t/$te 为直通假件，此处按需覆盖）
function resolveKey(dict, key, params = {}) {
  const value = key.split('.').reduce((node, part) => (node == null ? node : node[part]), dict)
  if (typeof value !== 'string') return key
  return value.replace(/\{(\w+)\}/g, (_, name) => (name in params ? params[name] : `{${name}}`))
}
function hasKey(dict, key) {
  const value = key.split('.').reduce((node, part) => (node == null ? node : node[part]), dict)
  return typeof value === 'string'
}

// STEP_SKIPPED 跳过原因值域（AssemblyStepFailure / EntityResolveFailure / unresolved_step，
// 经 last_result.code 投影进 results.* 键，issue #1338 与 W4 评审 P3 遗留）
const SKIP_REASON_KEYS = [
  'tray_occupied',
  'block_not_found',
  'source_unavailable',
  'tray_not_found',
  'tray_pose_uncertain',
  'height_unresolved',
  'target_unresolved',
  'carried_unconfirmed',
  'pick_action_failed',
  'place_action_failed',
  'prerequisite_unavailable',
  'unresolved_step',
]

describe('ImagePreview', () => {
  it('人工选择历史图片后暂停跟随，并可回到最新图片', async () => {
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

  it('跳过原因 i18n 键 zh/en 双语齐全（跳过原因不静默丢弃）', () => {
    for (const reason of SKIP_REASON_KEYS) {
      const key = `imagePreview.activity.results.${reason}`
      expect(hasKey(zh, key), `zh 缺键 ${key}`).toBe(true)
      expect(hasKey(en, key), `en 缺键 ${key}`).toBe(true)
    }
  })

  it('last_result 携带跳过原因时渲染明确文案（不再静默丢弃）', async () => {
    const wrapper = mount(ImagePreview, {
      props: {
        session: makeTaskSession({
          activity: {
            code: 'starting_assembly_step',
            params: { block_color: '红', target_kind: 'tray', target_color: '黄' },
            step: 1,
            total: 3,
            last_result: { code: 'height_unresolved', params: { block_color: '红' } },
            updated_at: '2026-08-10T10:00:00+08:00',
          },
        }),
      },
      global: {
        mocks: {
          $t: (key, params) => resolveKey(zh, key, params),
          $te: (key) => hasKey(zh, key),
        },
      },
    })
    await nextTick()
    expect(wrapper.text()).toContain('上一条已跳过：红色方块高度测量未确定')
  })

  it('叠放携带状态未确认的跳过原因同样渲染（carried_unconfirmed）', async () => {
    const wrapper = mount(ImagePreview, {
      props: {
        session: makeTaskSession({
          activity: {
            code: 'starting_assembly_step',
            params: { block_color: '蓝', target_kind: 'block', target_color: '红' },
            step: 2,
            total: 3,
            last_result: { code: 'carried_unconfirmed', params: { block_color: '蓝' } },
            updated_at: '2026-08-10T10:00:00+08:00',
          },
        }),
      },
      global: {
        mocks: {
          $t: (key, params) => resolveKey(zh, key, params),
          $te: (key) => hasKey(zh, key),
        },
      },
    })
    await nextTick()
    expect(wrapper.text()).toContain('上一条已跳过：蓝色方块携带状态未确认，保持抬升')
  })
})
