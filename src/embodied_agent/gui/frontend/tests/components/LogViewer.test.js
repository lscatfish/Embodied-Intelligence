// SPDX-License-Identifier: Apache-2.0
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  socket: { on: vi.fn(), off: vi.fn() },
  api: {
    getLogFiles: vi.fn(),
    readLogTail: vi.fn(),
    readLogBefore: vi.fn(),
  },
}))

vi.mock('../../src/socket.js', () => ({ default: mocks.socket }))
vi.mock('../../src/api.js', () => ({ api: mocks.api }))

import LogViewer from '../../src/components/LogViewer.vue'

// jsdom 无布局：clientHeight=0 → 组件保留缺省视口高 320 → 渲染窗口 = ceil(320/20)+2×10 = 36 行
const EXPECTED_WINDOW = 36
// 与 LogViewer.vue 的 live 软上限一致
const MAX_ENTRIES = 20000

const FILES = {
  agent: 'agent-2026-09-01.jsonl',
  speech: 'speech-2026-09-01.jsonl',
  eai_box: 'eai_box-2026-09-01.jsonl',
}

const entry = (source, time, message, level = 'info') => ({ source, time, level, message })
const t = (ms) => new Date(Date.parse('2026-09-01T10:00:00') + ms).toISOString()

const mountViewer = () => mount(LogViewer)

const logHandler = () => mocks.socket.on.mock.calls.find(([event]) => event === 'log.entry')[1]

describe('LogViewer（issue #1078 有界渲染 + live 软上限）', () => {
  beforeEach(() => {
    mocks.socket.on.mockReset()
    mocks.socket.off.mockReset()
    for (const mock of Object.values(mocks.api)) mock.mockReset()
    mocks.api.getLogFiles.mockImplementation(async (key) => ({ files: [{ name: FILES[key] }] }))
    // 每源 tail 两条，便于核对丢弃后的翻页游标
    mocks.api.readLogTail.mockImplementation(async (key) => ({
      entries: [entry(key, t(0), `${key}-old0`), entry(key, t(1), `${key}-old1`)],
    }))
    mocks.api.readLogBefore.mockResolvedValue({ entries: [] })
  })

  it('初始加载 300 条只渲染窗口行数，滚动后窗口随定位平移', async () => {
    mocks.api.readLogTail.mockImplementation(async (key) => ({
      entries: key === 'agent'
        ? Array.from({ length: 300 }, (_, i) => entry('agent', t(i), `m${String(i).padStart(3, '0')}`))
        : [],
    }))
    const wrapper = mountViewer()
    await flushPromises()

    let lines = wrapper.findAll('.log-line')
    expect(lines.length).toBe(EXPECTED_WINDOW)
    expect(lines[0].text()).toContain('m000')

    // 滚到第 100 行（scrollTop=2000px）：窗口首行 = 第 90 条（视口上方缓冲 10 行），
    // 顶部 spacer 撑起前 90 行高度
    const list = wrapper.find('.log-list')
    list.element.scrollTop = 2000
    await list.trigger('scroll')
    await flushPromises()
    lines = wrapper.findAll('.log-line')
    expect(lines.length).toBe(EXPECTED_WINDOW)
    expect(lines[0].text()).toContain('m090')
    expect(wrapper.find('.log-list div').attributes('style')).toContain('height: 1800px')
  })

  it('搜索过滤经窗口渲染：命中数小于窗口时全量呈现', async () => {
    mocks.api.readLogTail.mockImplementation(async (key) => ({
      entries: key === 'agent'
        ? Array.from({ length: 300 }, (_, i) => entry('agent', t(i), `m${String(i).padStart(3, '0')}`))
        : [],
    }))
    const wrapper = mountViewer()
    await flushPromises()

    await wrapper.find('input.search').setValue('m29')
    await flushPromises()
    const lines = wrapper.findAll('.log-line')
    expect(lines.length).toBe(10) // m290~m299
    expect(lines[0].text()).toContain('m290')
  })

  it('live 超软上限丢最旧条目并把翻页游标前移到被丢条目（无断档续读）', async () => {
    const wrapper = mountViewer()
    await flushPromises()
    const handler = logHandler()

    // 基线 6 条（每源 2）+ live 20005 条 → 丢最旧 11 条 = 6 条基线 + live[0..4]
    const pushCount = MAX_ENTRIES + 5
    const liveTime = (i) => t(60_000 + i)
    for (let i = 0; i < pushCount; i += 1) handler(entry('agent', liveTime(i), `live${i}`))
    await flushPromises()

    expect(wrapper.vm.entries.length).toBe(MAX_ENTRIES)
    expect(wrapper.vm.entries[0].message).toBe('live5')
    // 每源游标 = 该源最后一条被丢条目的 time（agent=live4；speech/eai_box=各自基线末条）
    expect(wrapper.vm.oldestBySource.agent).toBe(liveTime(4))
    expect(wrapper.vm.oldestBySource.speech).toBe(t(1))
    expect(wrapper.vm.oldestBySource.eai_box).toBe(t(1))

    // loadOlder 以新游标从文件续读被丢区间
    await wrapper.vm.loadOlder()
    expect(mocks.api.readLogBefore).toHaveBeenCalledWith('agent', FILES.agent, liveTime(4), 500)
    expect(mocks.api.readLogBefore).toHaveBeenCalledWith('speech', FILES.speech, t(1), 500)
  })

  it('live 推送在窗口内即时追加（跟随态渲染末尾）', async () => {
    const wrapper = mountViewer()
    await flushPromises()
    const handler = logHandler()

    handler(entry('agent', t(60_000), 'fresh-line'))
    await flushPromises()
    const messages = wrapper.findAll('.msg').map((n) => n.text())
    expect(messages).toContain('fresh-line')
  })
})
