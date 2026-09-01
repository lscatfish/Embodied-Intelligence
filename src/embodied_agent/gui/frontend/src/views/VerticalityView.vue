<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="page">
    <h2>{{ $t('verticality.title') }}</h2>
    <div v-if="error" class="notice error">{{ error }}</div>

    <section v-if="stage === 'idle'" class="panel">
      <h3>{{ $t('verticality.current') }}</h3>
      <div v-if="status.calibrated" class="readout mono">
        <div>{{ $t('verticality.angle') }}: {{ num(status.correction_angle_deg) }}°</div>
        <div>{{ $t('verticality.measuredAt') }}: {{ status.measured_at || '—' }}</div>
        <div>{{ $t('verticality.reference') }}: {{ status.reference?.waypoint || '—' }}</div>
      </div>
      <div v-if="status.calibrated" class="actions">
        <button class="danger" :disabled="busy" @click="deleteCorrection">{{ $t('verticality.deleteCorrection') }}</button>
      </div>
      <p v-else class="hint">{{ $t('verticality.uncalibrated') }}</p>
      <p class="hint">{{ $t('verticality.hint') }}</p>
      <p class="hint">{{ $t('verticality.flow') }}</p>
      <label class="confirm"><input v-model="sceneConfirmed" type="checkbox" /> {{ $t('verticality.sceneConfirmed') }}</label>
      <button class="primary" :disabled="busy || !sceneConfirmed" @click="start">{{ $t('verticality.start') }}</button>
    </section>

    <!-- 序列进行中（issue #672 期 3）：步骤条 + 通用步骤卡片（jogging 单步必需） -->
    <section v-else-if="stage === 'jogging'" class="panel manual">
      <h3>{{ $t('verticality.jogging') }}</h3>
      <!-- 会话运动面板（issue #667 期 4c）：内嵌 jog 排退役，ArmMovePanel 以会话模块接管——
           仅旋转点动（45° 硬边界在服务内），实时位姿/拍照预览一并就地可用 -->
      <ArmMovePanel compact module="verticality" />
      <CalibrationStepBar :sequence="sequence" :current="current" />
      <CalibrationStepCard
        :step="currentStep || { id: 'jogging', label: $t('verticality.jogging'), state: 'active' }"
        :confirm-text="$t('verticality.confirm')"
        :busy="busy"
        @confirm="confirm"
      >
        <template #controls>
          <div class="steps">
            <span class="mono">{{ $t('verticality.boundary') }}: {{ num(status.boundary_remaining_deg) }}°</span>
          </div>
        </template>
        <template #actions>
          <button class="danger" :disabled="busy" @click="cancel">{{ $t('verticality.cancel') }}</button>
        </template>
      </CalibrationStepCard>
    </section>

    <section v-else-if="stage === 'complete'" class="panel">
      <h3>{{ $t('verticality.complete') }}</h3>
      <CalibrationStepBar :sequence="sequence" :current="current" />
      <div class="readout mono">
        <div>{{ $t('verticality.angle') }}: {{ num(status.correction_angle_deg) }}°</div>
      </div>
      <div class="notice warn">{{ $t('verticality.invalidated') }}</div>
      <div class="actions">
        <button :disabled="busy" @click="end">{{ $t('verticality.end') }}</button>
      </div>
    </section>

    <!-- 恢复态渲染在步骤条之外（服务级阶段，不进序列） -->
    <section v-else class="panel">
      <h3>{{ $t('verticality.recovery') }}</h3>
      <p>{{ $t('verticality.recoveryHint') }}</p>
      <button class="danger" :disabled="busy" @click="resolveRecovery">{{ $t('verticality.recoveryConfirmed') }}</button>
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
  name: 'VerticalityView',
  components: { ArmMovePanel, CalibrationStepBar, CalibrationStepCard },
  data() {
    return {
      status: { stage: 'idle', sequence: [], current: null },
      sceneConfirmed: false,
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
  },
  watch: {
    // jogging 会话轮询跟随 stage 启停（issue #1079 统一 SerialPoller）：
    // 进入 jogging 启动，离开（确认/取消/恢复态）停止并中止在途请求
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
    async refresh() { await this.run(async () => { this.status = await api.verticalityStatus() }) },
    async start() {
      if (!window.confirm(this.$t('verticality.startConfirm'))) return
      await this.run(async () => { this.status = await api.verticalityStart(this.sceneConfirmed) })
    },
    // 点动经会话运动面板（ArmMovePanel module="verticality"）下发，视图不持有
    // jog 响应——边界余量等会话字段靠轮询刷新（单飞/页面隐藏暂停/失败退避）
    syncPolling() {
      const active = this.stage === 'jogging'
      if (active === !!this.poller) return
      if (active) {
        this.poller = new SerialPoller(
          (signal) => api.verticalityStatus({ signal }),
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
    async confirm() { await this.run(async () => { this.status = await api.verticalityStepConfirm('jogging') }) },
    async deleteCorrection() {
      if (!window.confirm(this.$t('verticality.deleteCorrectionConfirm'))) return
      await this.run(async () => { this.status = await api.verticalityDeleteCorrection() })
    },
    async cancel() { if (window.confirm(this.$t('verticality.cancelConfirm'))) await this.run(async () => { this.status = await api.verticalityCancel() }) },
    async end() { await this.run(async () => { this.status = await api.verticalityEnd(); this.sceneConfirmed = false }) },
    async resolveRecovery() { await this.run(async () => { this.status = await api.verticalityResolveRecovery() }) },
  },
}
</script>

<style scoped>
.page { max-width: 980px; margin: 0 auto; } h2 { font-size: 18px; margin-bottom: 12px; }
.panel { background: #fff; border-radius: 8px; padding: 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
.steps, .actions { display: flex; gap: 12px; flex-wrap: wrap; margin: 12px 0; align-items: center; }
select { padding: 5px 8px; } button { padding: 6px 12px; border: 0; border-radius: 4px; cursor: pointer; background: #e5e7eb; }
button:disabled { opacity: .5; cursor: not-allowed; } .primary { background: #2563eb; color: #fff; } .danger { background: #fee2e2; color: #b91c1c; }
.confirm { display: block; margin: 12px 0; }
.readout { background: #eef2ff; padding: 10px; border-radius: 6px; line-height: 1.8; margin: 12px 0; }
.notice { padding: 9px 12px; border-radius: 5px; margin: 10px 0; } .warn { background: #fef3c7; color: #92400e; } .error { background: #fee2e2; color: #991b1b; }
.hint { color: #6b7280; font-size: 13px; } .mono { font-family: monospace; }
</style>
