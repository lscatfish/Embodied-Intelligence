<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="page">
    <h2>{{ $t('toolCalib.title') }}</h2>
    <div v-if="error" class="notice error">{{ error }}</div>

    <!-- 未开始：已落盘偏心状态 + 开始标定 -->
    <section v-if="stage === 'idle'" class="panel">
      <h3>{{ $t('toolCalib.stored') }}</h3>
      <div v-if="status.calibrated" class="readout mono">
        <div>{{ $t('toolCalib.eccentricity') }}: ({{ num(status.stored_eccentricity_xy[0]) }}, {{ num(status.stored_eccentricity_xy[1]) }})mm</div>
        <div>{{ $t('toolCalib.magnitude') }}: {{ num(storedEccMag) }}mm</div>
        <div>{{ $t('toolCalib.measuredAt') }}: {{ status.measured_at || '—' }}</div>
      </div>
      <div v-if="status.calibrated" class="actions">
        <button class="danger" :disabled="busy" @click="deleteEccentricity">{{ $t('toolCalib.deleteEccentricity') }}</button>
      </div>
      <p v-else class="hint">{{ $t('toolCalib.uncalibrated') }}</p>
      <p class="hint">{{ $t('toolCalib.startHint') }}</p>
      <button class="primary" :disabled="busy" @click="start">{{ $t('toolCalib.start') }}</button>
    </section>

    <!-- 会话进行中（tip 双触，issue #735）：就位/确认/跳过 + 会话运动面板（module="tool"） -->
    <section v-else-if="stage === 'tip'" class="panel">
      <h3>{{ $t('toolCalib.session') }}</h3>
      <!-- 会话运动面板（issue #667 期 4c/#735）：tool 会话接管——仅平移（z 向贴合修正），
           实时位姿/拍照预览/点位快捷一并就地可用 -->
      <ArmMovePanel compact module="tool" />
      <CalibrationStepBar :sequence="sequence" :current="current" />
      <CalibrationStepCard
        :step="currentStep || { id: 'tip', label: $t('toolCalib.title'), state: 'active' }"
        :busy="busy"
      >
        <template #controls>
          <div class="pending"><span>{{ $t('toolCalib.tipHint') }}</span></div>
          <div class="row">
            <button :disabled="busy" @click="tipPrepare('pos')">{{ $t('toolCalib.tipPreparePos') }}</button>
            <button :disabled="busy" @click="tipConfirm('pos')">{{ $t('toolCalib.tipConfirmPos') }}</button>
            <span v-if="tipTouches.includes('pos')" class="ok-tag">✓</span>
          </div>
          <div class="row">
            <button :disabled="busy" @click="tipPrepare('neg')">{{ $t('toolCalib.tipPrepareNeg') }}</button>
            <button :disabled="busy" @click="tipConfirm('neg')">{{ $t('toolCalib.tipConfirmNeg') }}</button>
            <span v-if="tipTouches.includes('neg')" class="ok-tag">✓</span>
          </div>
          <div v-if="tipEccentricity" class="row">
            <span class="ok-tag">✓ {{ $t('toolCalib.tipSolved', { mm: tipEccentricityMag }) }}</span>
          </div>
        </template>
        <template #actions>
          <button class="danger" :disabled="busy" @click="skipTip">{{ $t('toolCalib.skipTip') }}</button>
          <button class="danger" :disabled="busy" @click="cancel">{{ $t('toolCalib.cancel') }}</button>
        </template>
      </CalibrationStepCard>
    </section>

    <!-- 完成（结果展示 + 完成按钮收口） -->
    <section v-else-if="stage === 'complete'" class="panel">
      <h3>{{ $t('toolCalib.complete') }}</h3>
      <CalibrationStepBar :sequence="sequence" :current="current" />
      <div class="readout mono">
        <div v-if="tipEccentricity">
          {{ $t('toolCalib.eccentricity') }}: ({{ num(tipEccentricity[0]) }}, {{ num(tipEccentricity[1]) }})mm
          （{{ $t('toolCalib.magnitude') }}: {{ num(tipEccentricityMag) }}mm）
        </div>
        <div v-else>{{ $t('toolCalib.zeroed') }}</div>
      </div>
      <div class="notice warn">{{ $t('toolCalib.invalidated') }}</div>
      <div class="actions">
        <button :disabled="busy" @click="end">{{ $t('toolCalib.end') }}</button>
      </div>
    </section>
  </div>
</template>

<script>
import { api } from '../api.js'
import ArmMovePanel from '../components/ArmMovePanel.vue'
import CalibrationStepBar from '../components/CalibrationStepBar.vue'
import CalibrationStepCard from '../components/CalibrationStepCard.vue'
import { SerialPoller } from '../serial_poller.js'

export default {
  name: 'ToolCalibView',
  components: { ArmMovePanel, CalibrationStepBar, CalibrationStepCard },
  data() {
    return {
      status: { stage: 'idle', sequence: [], current: null },
      busy: false,
      error: '',
      poller: null,
    }
  },
  computed: {
    stage() { return this.status.stage || 'idle' },
    sequence() { return this.status.sequence || [] },
    current() { return this.status.current || null },
    currentStep() {
      return this.sequence.find((step) => step.id === this.current) || null
    },
    tipTouches() { return this.status.tip_touches || [] },
    tipEccentricity() { return this.status.tip_eccentricity_xy || null },
    tipEccentricityMag() {
      return this.tipEccentricity ? Math.hypot(...this.tipEccentricity).toFixed(2) : '0.00'
    },
    storedEccMag() {
      const v = this.status.stored_eccentricity_xy
      return v ? Math.hypot(v[0], v[1]).toFixed(2) : '0.00'
    },
  },
  watch: {
    // tip 会话轮询跟随 stage 启停（issue #1079 统一 SerialPoller，照 verticality 惯例）：
    // 进入 tip 启动，离开（完成/取消）停止并中止在途请求
    stage() { this.syncPolling() },
  },
  async mounted() {
    await this.refresh()
  },
  beforeUnmount() { this.poller?.stop() },
  methods: {
    num(value) { return Number(value || 0).toFixed(2) },
    async run(action) {
      this.busy = true; this.error = ''
      try { await action() } catch (error) { this.error = String(error.message || error) } finally { this.busy = false }
    },
    async refresh() { await this.run(async () => { this.status = await api.toolStatus() }) },
    async start() {
      if (!window.confirm(this.$t('toolCalib.startConfirm'))) return
      await this.run(async () => { this.status = await api.toolStart() })
    },
    // 点动经会话运动面板（ArmMovePanel module="tool"）下发，视图不持有 jog 响应——
    // 会话字段靠轮询刷新（单飞/页面隐藏暂停/失败退避）
    syncPolling() {
      const active = this.stage === 'tip'
      if (active === !!this.poller) return
      if (active) {
        this.poller = new SerialPoller(
          (signal) => api.toolStatus({ signal }),
          {
            intervalMs: 500,
            onResult: (status) => { this.status = status; this.error = '' },
            onError: (error) => { this.error = String(error.message || error) },
          },
        )
        this.poller.start()
      } else {
        this.poller.stop()
        this.poller = null
      }
    },
    async tipPrepare(side) {
      await this.run(async () => { this.status = await api.toolStepPrepare('tip', { side }) })
    },
    async tipConfirm(side) {
      await this.run(async () => { this.status = await api.toolStepConfirm('tip', { side }) })
    },
    async skipTip() {
      // 跳过双触 = 显式置零发布（服务端落盘 w=None，指纹失效链照常触发）——二次确认
      if (!window.confirm(this.$t('toolCalib.skipConfirm'))) return
      await this.run(async () => { this.status = await api.toolStepSkip('tip') })
    },
    async deleteEccentricity() {
      if (!window.confirm(this.$t('toolCalib.deleteEccentricityConfirm'))) return
      await this.run(async () => { this.status = await api.toolDeleteEccentricity() })
    },
    async cancel() {
      if (window.confirm(this.$t('toolCalib.cancelConfirm'))) await this.run(async () => { this.status = await api.toolCancel() })
    },
    async end() { await this.run(async () => { this.status = await api.toolEnd() }) },
  },
}
</script>

<style scoped>
.page { max-width: 980px; margin: 0 auto; } h2 { font-size: 18px; margin-bottom: 12px; }
.panel { background: #fff; border-radius: 8px; padding: 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
.steps, .actions, .row { display: flex; gap: 12px; flex-wrap: wrap; margin: 12px 0; align-items: center; }
button { padding: 6px 12px; border: 0; border-radius: 4px; cursor: pointer; background: #e5e7eb; }
button:disabled { opacity: .5; cursor: not-allowed; } .primary { background: #2563eb; color: #fff; } .danger { background: #fee2e2; color: #b91c1c; }
.readout { background: #eef2ff; padding: 10px; border-radius: 6px; line-height: 1.8; margin: 12px 0; }
.notice { padding: 9px 12px; border-radius: 5px; margin: 10px 0; } .warn { background: #fef3c7; color: #92400e; } .error { background: #fee2e2; color: #991b1b; }
.hint { color: #6b7280; font-size: 13px; } .mono { font-family: monospace; }
.pending { display: flex; align-items: center; gap: 12px; margin-top: 8px; padding: 8px; background: #fef9c3; border-radius: 6px; }
.ok-tag { color: #166534; font-size: 13px; }
</style>
