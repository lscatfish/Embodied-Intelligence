// SPDX-License-Identifier: Apache-2.0
import { config } from '@vue/test-utils'
import { afterEach, vi } from 'vitest'

config.global.mocks = {
  $t: (key) => key,
  $te: () => false,
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
  document.body.innerHTML = ''
})
