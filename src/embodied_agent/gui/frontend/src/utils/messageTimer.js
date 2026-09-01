// SPDX-License-Identifier: Apache-2.0
// 一次性提示的自动清除定时器（#1080/#1163）：连续 show 时旧定时器先被 clearTimeout，
// 保证后一条提示活满自己的生命周期，不会被前一条的定时器提前清掉；组件卸载时 clear() 防止泄漏。
export function createMessageTimer() {
  let timerId = null
  return {
    set(fn, delayMs) {
      if (timerId !== null) clearTimeout(timerId)
      timerId = setTimeout(() => {
        timerId = null
        fn()
      }, delayMs)
    },
    clear() {
      if (timerId !== null) clearTimeout(timerId)
      timerId = null
    },
  }
}
