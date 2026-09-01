// SPDX-License-Identifier: Apache-2.0
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { createMessageTimer } from '../../src/utils/messageTimer.js'

describe('createMessageTimer', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('到期后执行回调', () => {
    const timer = createMessageTimer()
    const fn = vi.fn()
    timer.set(fn, 3000)
    expect(fn).not.toHaveBeenCalled()
    vi.advanceTimersByTime(3000)
    expect(fn).toHaveBeenCalledTimes(1)
  })

  it('再次 set 覆盖旧定时器，旧回调不再触发', () => {
    const timer = createMessageTimer()
    const first = vi.fn()
    const second = vi.fn()
    timer.set(first, 3000)
    vi.advanceTimersByTime(2000)
    timer.set(second, 3000)
    vi.advanceTimersByTime(1000)
    expect(first).not.toHaveBeenCalled()
    expect(second).not.toHaveBeenCalled()
    vi.advanceTimersByTime(2000)
    expect(second).toHaveBeenCalledTimes(1)
  })

  it('clear 后不再触发，且后续 set 恢复正常', () => {
    const timer = createMessageTimer()
    const fn = vi.fn()
    timer.set(fn, 3000)
    timer.clear()
    vi.advanceTimersByTime(3000)
    expect(fn).not.toHaveBeenCalled()
    const later = vi.fn()
    timer.set(later, 1000)
    vi.advanceTimersByTime(1000)
    expect(later).toHaveBeenCalledTimes(1)
  })
})
