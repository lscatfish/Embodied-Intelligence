<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="page">
    <h2>{{ $t('placement.title') }}</h2>
    <div v-if="error" class="notice error">{{ error }}</div>
    <div v-if="status.uncalibrated_warning" class="notice warn">{{ $t('placement.uncalibrated') }}</div>

    <section v-if="stage === 'idle'" class="panel">
      <h3>{{ $t('placement.ready') }}</h3>
      <div class="layers">
        <div v-for="(fingerprint, scope) in status.layer_fingerprints" :key="scope">
          <strong>{{ scope }}</strong><span class="mono">{{ short(fingerprint) }}</span>
        </div>
      </div>
      <label>{{ $t('placement.margin') }}
        <select v-model.number="margin" @change="saveMargin">
          <option v-for="value in marginOptions" :key="value" :value="value">{{ value }} mm</option>
        </select>
      </label>
      <div class="selectors">
        <label>{{ $t('placement.blockColor') }} <select v-model="blockColor"><option v-for="c in colors" :key="c" :value="c">{{ colorName(c) }}</option></select></label>
        <label>{{ $t('placement.trayColor') }} <select v-model="trayColor"><option v-for="c in colors" :key="c" :value="c">{{ colorName(c) }}</option></select></label>
      </div>
      <label class="confirm"><input v-model="sceneConfirmed" type="checkbox" /> {{ $t('placement.sceneConfirmed') }}</label>
      <button class="primary" :disabled="busy || !sceneConfirmed" @click="start">{{ $t('placement.start') }}</button>
    </section>

    <!-- 序列进行中（issue #672 期 3）：步骤条 + 通用步骤卡片（automatic → manual） -->
    <section v-else-if="stage === 'automatic'" class="panel">
      <h3>{{ $t('placement.automatic') }}</h3>
      <CalibrationStepBar :sequence="sequence" :current="current" />
      <CalibrationStepCard
        :step="currentStep || { id: 'automatic', label: $t('placement.automatic'), state: 'active' }"
        :busy="busy"
      >
        <template #controls>
          <p>{{ session.step || $t('placement.working') }}</p>
        </template>
        <template #actions>
          <button class="danger" :disabled="busy" @click="cancel">{{ $t('placement.safeCancel') }}</button>
        </template>
      </CalibrationStepCard>
    </section>

    <section v-else-if="stage === 'manual'" class="panel manual">
      <h3>{{ $t('placement.manual') }}</h3>
      <!-- 会话运动面板（issue #667 期 4c）：内嵌 jog 排退役，ArmMovePanel 以会话模块接管——
           manual 步六自由度微调（30mm/15° 硬边界在服务内），位姿/拍照预览/点位快捷一并就地可用 -->
      <ArmMovePanel compact module="placement" />
      <CalibrationStepBar :sequence="sequence" :current="current" />
      <CalibrationStepCard
        :step="currentStep || { id: 'manual', label: $t('placement.manual'), state: 'active' }"
        :confirm-text="$t('placement.confirmSave')"
        :busy="busy"
        @confirm="confirmSample"
      >
        <template #controls>
          <div class="readout mono">
            <div>Δx {{ mm(live.translation_m?.[0]) }} / Δy {{ mm(live.translation_m?.[1]) }} / Δz {{ mm(live.translation_m?.[2]) }}</div>
            <div>Roll {{ deg(live.rpy_deg?.[0]) }} / Pitch {{ deg(live.rpy_deg?.[1]) }} / Yaw {{ deg(live.rpy_deg?.[2]) }}</div>
            <div>{{ $t('placement.remaining') }} {{ num(session.boundary_remaining?.translation_mm) }} mm / {{ num(session.boundary_remaining?.rotation_deg) }}°</div>
          </div>
          <div v-if="session.abnormal_now" class="notice warn">{{ $t('placement.abnormalNow') }}</div>
          <h4>{{ $t('placement.predicted') }}</h4>
          <CorrectionReadout :correction="session.predicted_correction" />
        </template>
        <template #actions>
          <button class="danger" :disabled="busy" @click="cancel">{{ $t('placement.safeCancel') }}</button>
        </template>
      </CalibrationStepCard>
    </section>

    <section v-else-if="stage === 'complete'" class="panel">
      <h3>{{ $t('placement.complete') }}</h3>
      <CalibrationStepBar :sequence="sequence" :current="current" />
      <p class="mono">{{ session.sample?.id }}</p>
      <CorrectionReadout :correction="status.current_correction" />
      <div class="actions">
        <button class="primary" :disabled="busy" @click="continueSession">{{ $t('placement.continue') }}</button>
        <button :disabled="busy" @click="endSession(false)">{{ $t('placement.end') }}</button>
      </div>
    </section>

    <!-- 恢复态渲染在步骤条之外（服务级阶段，不进序列） -->
    <section v-else class="panel">
      <h3>{{ $t('placement.recovery') }}</h3>
      <p>{{ $t('placement.recoveryHint') }}</p>
      <button class="danger" :disabled="busy" @click="endSession(true)">{{ $t('placement.recoveryConfirmed') }}</button>
    </section>

    <details class="panel" :open="!held">
      <summary>{{ $t('placement.history') }}（{{ status.samples?.length || 0 }}）</summary>
      <table v-if="status.samples?.length">
        <thead><tr><th>{{ $t('placement.time') }}</th><th>{{ $t('placement.colors') }}</th><th>{{ $t('placement.state') }}</th><th></th></tr></thead>
        <tbody>
          <tr v-for="sample in status.samples" :key="sample.id" :class="{ stale: !sample.calibration_valid }">
            <td class="mono">{{ sample.timestamp }}</td>
            <td>{{ sample.block_color }} → {{ sample.tray_color }}</td>
            <td>{{ sampleState(sample) }}</td>
            <td class="actions">
              <button :disabled="held || busy || !sample.calibration_valid" @click="toggleSample(sample)">{{ sample.status.active ? $t('placement.disable') : $t('placement.enable') }}</button>
              <button class="danger" :disabled="held || busy" @click="deleteSample(sample)">{{ $t('placement.delete') }}</button>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-else class="hint">{{ $t('placement.noSamples') }}</p>
    </details>
  </div>
</template>

<script>
import { h } from 'vue'
import { api } from '../api.js'
import ArmMovePanel from '../components/ArmMovePanel.vue'
import CalibrationStepBar from '../components/CalibrationStepBar.vue'
import CalibrationStepCard from '../components/CalibrationStepCard.vue'
import { SerialPoller } from '../serial_poller.js'

const COLORS = ['RED', 'ORANGE', 'YELLOW', 'GREEN', 'BLUE', 'PURPLE']
// 会话进行中的 stage 词表（automatic → manual 两步）
const ACTIVE_SESSION_STAGES = ['automatic', 'manual']

const CorrectionReadout = {
  props: { correction: { type: Object, default: () => ({}) } },
  render() {
    const t = this.correction.translation_m || [0, 0, 0]
    const r = this.correction.rpy_deg || [0, 0, 0]
    return h('div', { class: 'readout mono' }, [
      h('div', `Δx ${(t[0] * 1000).toFixed(2)} mm / Δy ${(t[1] * 1000).toFixed(2)} mm / Δz ${(t[2] * 1000).toFixed(2)} mm`),
      h('div', `Roll ${r[0].toFixed(2)}° / Pitch ${r[1].toFixed(2)}° / Yaw ${r[2].toFixed(2)}°`),
    ])
  },
}

export default {
  name: 'PlacementCorrectionView',
  components: { ArmMovePanel, CalibrationStepBar, CalibrationStepCard, CorrectionReadout },
  data() {
    return {
      status: { session: { stage: 'idle', sequence: [], current: null }, samples: [], settings: {}, layer_fingerprints: {} },
      blockColor: 'RED', trayColor: 'BLUE', sceneConfirmed: false,
      margin: 2.0, busy: false, error: '', colors: COLORS,
      poller: null, startInFlight: false,
      marginOptions: Array.from({ length: 20 }, (_, index) => (index + 1) * 0.5),
    }
  },
  computed: {
    session() { return this.status.session || { stage: 'idle' } },
    stage() { return this.session.stage || 'idle' },
    sequence() { return this.session.sequence || [] },
    current() { return this.session.current || null },
    currentStep() {
      return this.sequence.find((step) => step.id === this.current) || null
    },
    held() { return !!this.session.held },
    live() { return this.session.live_correction || {} },
  },
  watch: {
    // 会话轮询跟随 stage 启停（issue #1079 统一 SerialPoller）：进入 automatic/manual
    // 启动，离开（完成/取消/恢复态）停止并中止在途请求
    stage() { this.syncPolling() },
  },
  async mounted() {
    await this.refresh()
  },
  beforeUnmount() { this.poller?.stop() },
  methods: {
    short(value) { return value ? value.slice(0, 12) + '…' : '—' },
    num(value) { return Number(value || 0).toFixed(2) },
    mm(value) { return `${(Number(value || 0) * 1000).toFixed(2)} mm` },
    deg(value) { return `${Number(value || 0).toFixed(2)}°` },
    colorName(value) { return this.$t(`placement.color.${value}`) },
    sampleState(sample) {
      if (!sample.calibration_valid) return this.$t('placement.stale')
      if (sample.status.active) return sample.status.abnormal ? this.$t('placement.abnormalActive') : this.$t('placement.active')
      return sample.status.abnormal ? this.$t('placement.abnormalDisabled') : this.$t('placement.disabled')
    },
    async run(action) {
      this.busy = true; this.error = ''
      try { await action() } catch (error) { this.error = String(error.message || error) } finally { this.busy = false }
    },
    async refresh() {
      await this.run(async () => {
        this.status = await api.placementCorrectionStatus()
        this.margin = this.status.settings.approach_margin_mm
        if (this.session.block_color) this.blockColor = this.session.block_color
        if (this.session.tray_color) this.trayColor = this.session.tray_color
      })
    },
    async saveMargin() { await this.run(async () => { this.status = await api.placementCorrectionSettings(this.margin) }) },
    async start() {
      if (!window.confirm(this.$t('placement.startConfirm'))) return
      this.error = ''
      // 乐观置 automatic：start POST 内部驱动完整 automatic 步（长阻塞），期间靠轮询刷 step 进度
      this.status.session = { stage: 'automatic', step: this.$t('placement.working'), held: false, sequence: [], current: 'automatic' }
      this.startInFlight = true
      try {
        try { await api.placementCorrectionStart(this.blockColor, this.trayColor, this.sceneConfirmed) }
        finally {
          this.startInFlight = false
          this.status = await api.placementCorrectionStatus()
        }
      } catch (error) { this.error = String(error.message || error) }
    },
    // 会话轮询（issue #1079 统一 SerialPoller）：automatic 期轮全量状态（step 进度），
    // manual 步微调经会话运动面板（ArmMovePanel module="placement"）下发、只轮 /session
    // （服务内存投影，无样本盘读）——live 校正/边界余量等会话字段靠轮询刷新
    syncPolling() {
      const active = ACTIVE_SESSION_STAGES.includes(this.stage)
      if (active === !!this.poller) return
      if (active) {
        this.poller = new SerialPoller(
          (signal) => (this.stage === 'manual'
            ? api.placementCorrectionSession({ signal })
            : api.placementCorrectionStatus({ signal })),
          {
            intervalMs: 500,
            onResult: (result) => {
              // start 在途时丢弃早于后端建会话的「无会话」旧响应，防乐观 automatic 态被回滚
              if (this.startInFlight && !this.sessionActiveResult(result)) return
              this.error = ''
              if (result.session === undefined) this.status.session = result
              else this.status = result
            },
            onError: (error) => { this.error = String(error.message || error) },
          },
        )
        this.poller.start()
      } else {
        this.poller.stop()
        this.poller = null
      }
    },
    // 轮询结果是否为进行中的会话（兼容 /session 投影与全量状态两种载荷形状）
    sessionActiveResult(result) {
      const stage = result.session !== undefined ? result.session?.stage : result.stage
      return ACTIVE_SESSION_STAGES.includes(stage)
    },
    async confirmSample() {
      // manual 步无载荷 confirm（issue #672 期 3）：指纹防护 + 样本落盘 + 释放 + 完成
      await this.run(async () => { await api.placementCorrectionStepConfirm('manual'); this.status = await api.placementCorrectionStatus() })
    },
    async cancel() { if (window.confirm(this.$t('placement.cancelConfirm'))) await this.run(async () => { await api.placementCorrectionCancel(); this.status = await api.placementCorrectionStatus() }) },
    async continueSession() { await this.run(async () => { this.status = await api.placementCorrectionContinue(); this.sceneConfirmed = false }) },
    async endSession(recovery) { await this.run(async () => { this.status = await api.placementCorrectionEnd(recovery) }) },
    async toggleSample(sample) {
      const active = !sample.status.active
      await this.run(async () => { await api.placementCorrectionActivate(sample.id, active); this.status = await api.placementCorrectionStatus() })
    },
    async deleteSample(sample) {
      if (!window.confirm(this.$t('placement.deleteConfirm'))) return
      await this.run(async () => { await api.placementCorrectionDelete(sample.id); this.status = await api.placementCorrectionStatus() })
    },
  },
}
</script>

<style scoped>
.page { max-width: 980px; margin: 0 auto; } h2 { font-size: 18px; margin-bottom: 12px; }
.panel { background: #fff; border-radius: 8px; padding: 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
.layers, .selectors, .steps, .actions { display: flex; gap: 12px; flex-wrap: wrap; margin: 12px 0; }
.layers > div { display: flex; flex-direction: column; padding: 8px; background: #f3f4f6; border-radius: 5px; }
select { padding: 5px 8px; } button { padding: 6px 12px; border: 0; border-radius: 4px; cursor: pointer; background: #e5e7eb; }
button:disabled { opacity: .5; cursor: not-allowed; } .primary { background: #2563eb; color: #fff; } .danger { background: #fee2e2; color: #b91c1c; }
.confirm { display: block; margin: 12px 0; }
.readout { background: #eef2ff; padding: 10px; border-radius: 6px; line-height: 1.8; margin: 12px 0; }
.notice { padding: 9px 12px; border-radius: 5px; margin: 10px 0; } .warn { background: #fef3c7; color: #92400e; } .error { background: #fee2e2; color: #991b1b; }
.hint { color: #6b7280; font-size: 13px; } .mono { font-family: monospace; } table { width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 13px; }
th, td { padding: 6px; border-bottom: 1px solid #eee; text-align: left; } tr.stale { color: #9ca3af; }
</style>
