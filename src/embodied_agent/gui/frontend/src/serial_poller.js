// SPDX-License-Identifier: Apache-2.0
/**
 * 可取消、单飞的串行轮询器。
 *
 * task(signal) 由调用方提供真实请求；本模块只拥有调度、取消、退避和代次。
 */
export class SerialPoller {
  constructor(task, {
    intervalMs = 1000,
    // 失败退避（issue #322）：未显式配置时，失败后按两倍正常间隔调度，降低离线轮询频率
    retryIntervalMs = intervalMs * 2,
    onResult = () => {},
    onError = () => {},
    timer = globalThis,
    documentRef = typeof document === 'undefined' ? null : document,
  } = {}) {
    this.task = task
    this.intervalMs = intervalMs
    this.retryIntervalMs = retryIntervalMs
    this.onResult = onResult
    this.onError = onError
    this.timer = timer
    this.documentRef = documentRef
    this.running = false
    this.paused = false
    this._timerId = null
    this._generation = 0
    this._inFlight = null
    this._onVisibilityChange = () => {
      if (this.documentRef?.hidden) this._pause()
      else this._resume()
    }
  }

  start() {
    if (this.running) return
    this.running = true
    this.documentRef?.addEventListener('visibilitychange', this._onVisibilityChange)
    this.paused = !!this.documentRef?.hidden
    if (!this.paused) this._schedule(0)
  }

  stop() {
    if (!this.running && this._inFlight === null) return
    this.running = false
    this.paused = false
    this._generation += 1
    this.documentRef?.removeEventListener('visibilitychange', this._onVisibilityChange)
    if (this._timerId !== null) {
      this.timer.clearTimeout(this._timerId)
      this._timerId = null
    }
    if (this._inFlight !== null) {
      this._inFlight.controller.abort()
    }
  }

  refresh() {
    if (!this.running || this.paused) return Promise.resolve(undefined)
    if (this._inFlight !== null) return this._inFlight.promise
    if (this._timerId !== null) {
      this.timer.clearTimeout(this._timerId)
      this._timerId = null
    }
    return this._tick(this._generation)
  }

  _schedule(delayMs) {
    if (!this.running || this.paused || this._timerId !== null || this._inFlight !== null) return
    this._timerId = this.timer.setTimeout(() => {
      this._timerId = null
      this._tick(this._generation)
    }, delayMs)
  }

  _tick(generation) {
    if (!this.running || this.paused || this._inFlight !== null || generation !== this._generation) {
      return Promise.resolve(undefined)
    }
    const controller = new AbortController()
    const promise = (async () => {
      let failed = false
      try {
        const result = await this.task(controller.signal)
        if (this.running && generation === this._generation) this.onResult(result)
        return result
      } catch (error) {
        failed = true
        if (this.running && generation === this._generation && !controller.signal.aborted) {
          this.onError(error)
        }
        throw error
      } finally {
        if (this._inFlight?.promise === promise) this._inFlight = null
        if (this.running && !this.paused) {
          this._schedule(failed ? this.retryIntervalMs : this.intervalMs)
        }
      }
    })()
    this._inFlight = { controller, promise }
    // 定时触发不应产生未处理 rejection；refresh() 仍返回原始 promise 供调用方观察。
    promise.catch(() => {})
    return promise
  }

  _pause() {
    if (!this.running || this.paused) return
    this.paused = true
    this._generation += 1
    if (this._timerId !== null) {
      this.timer.clearTimeout(this._timerId)
      this._timerId = null
    }
    this._inFlight?.controller.abort()
  }

  _resume() {
    if (!this.running || !this.paused) return
    this.paused = false
    this._generation += 1
    this._schedule(0)
  }
}
