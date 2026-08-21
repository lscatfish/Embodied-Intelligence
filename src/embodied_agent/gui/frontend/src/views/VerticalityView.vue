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
      <CalibrationStepBar :sequence="sequence" :current="current" />
      <CalibrationStepCard
        :step="currentStep || { id: 'jogging', label: $t('verticality.jogging'), state: 'active' }"
        :confirm-text="$t('verticality.confirm')"
        :busy="busy"
        @confirm="confirm"
      >
        <template #controls>
          <div class="steps">
            <label>{{ $t('verticality.rotationStep') }}
              <select v-model.number="rotationStep"><option v-for="v in status.rotation_steps_deg" :key="v" :value="v">{{ v }}°</option></select>
            </label>
            <span class="mono">{{ $t('verticality.boundary') }}: {{ num(status.boundary_remaining_deg) }}°</span>
          </div>
          <div class="jog-grid">
            <div v-for="axis in axes" :key="axis.name" class="jog-row">
              <span>{{ axis.label }}</span>
              <button :disabled="busy" @click="jog(axis.name, -1)">− <kbd>{{ axis.minus }}</kbd></button>
              <button :disabled="busy" @click="jog(axis.name, 1)">+ <kbd>{{ axis.plus }}</kbd></button>
            </div>
          </div>
          <div class="readout mono">
            <div>{{ $t('verticality.livePose') }}: {{ rpyText }}</div>
          </div>
          <p class="hint">{{ $t('verticality.keyHint') }}</p>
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
import CalibrationStepBar from '../components/CalibrationStepBar.vue'
import CalibrationStepCard from '../components/CalibrationStepCard.vue'

const AXES = [
  { name: 'roll', label: 'Roll', minus: 'U', plus: 'O' },
  { name: 'pitch', label: 'Pitch', minus: 'K', plus: 'I' },
  { name: 'yaw', label: 'Yaw', minus: 'J', plus: 'L' },
]
// 键位映射由 AXES 派生，单一维护点
const KEYMAP = Object.fromEntries(
  AXES.flatMap((axis) => [
    [axis.minus.toLowerCase(), [axis.name, -1]],
    [axis.plus.toLowerCase(), [axis.name, 1]],
  ])
)

export default {
  name: 'VerticalityView',
  components: { CalibrationStepBar, CalibrationStepCard },
  data() {
    return {
      status: { stage: 'idle', sequence: [], current: null },
      sceneConfirmed: false,
      rotationStep: 0.5,
      busy: false,
      error: '',
      axes: AXES,
    }
  },
  computed: {
    stage() { return this.status.stage || 'idle' },
    sequence() { return this.status.sequence || [] },
    current() { return this.status.current || null },
    currentStep() {
      return this.sequence.find((step) => step.id === this.current) || null
    },
    rpyText() {
      const rpy = this.status.current_pose_rpy_deg
      if (!rpy) return '—'
      return rpy.map((v) => Number(v).toFixed(2) + '°').join(' / ')
    },
  },
  async mounted() {
    window.addEventListener('keydown', this.onKeydown)
    await this.refresh()
  },
  beforeUnmount() { window.removeEventListener('keydown', this.onKeydown) },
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
    async jog(axis, direction) { await this.run(async () => { this.status = await api.verticalityJog(axis, direction, this.rotationStep) }) },
    async confirm() { await this.run(async () => { this.status = await api.verticalityStepConfirm('jogging') }) },
    async deleteCorrection() {
      if (!window.confirm(this.$t('verticality.deleteCorrectionConfirm'))) return
      await this.run(async () => { this.status = await api.verticalityDeleteCorrection() })
    },
    async cancel() { if (window.confirm(this.$t('verticality.cancelConfirm'))) await this.run(async () => { this.status = await api.verticalityCancel() }) },
    async end() { await this.run(async () => { this.status = await api.verticalityEnd(); this.sceneConfirmed = false }) },
    async resolveRecovery() { await this.run(async () => { this.status = await api.verticalityResolveRecovery() }) },
    onKeydown(event) {
      const editable = ['INPUT', 'SELECT', 'TEXTAREA'].includes(document.activeElement?.tagName) || document.activeElement?.isContentEditable
      const command = KEYMAP[event.key.toLowerCase()]
      if (event.repeat || editable || this.stage !== 'jogging' || this.busy || !command) return
      event.preventDefault(); this.jog(command[0], command[1])
    },
  },
}
</script>

<style scoped>
.page { max-width: 980px; margin: 0 auto; } h2 { font-size: 18px; margin-bottom: 12px; }
.panel { background: #fff; border-radius: 8px; padding: 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
.steps, .actions { display: flex; gap: 12px; flex-wrap: wrap; margin: 12px 0; align-items: center; }
select { padding: 5px 8px; } button { padding: 6px 12px; border: 0; border-radius: 4px; cursor: pointer; background: #e5e7eb; }
button:disabled { opacity: .5; cursor: not-allowed; } .primary { background: #2563eb; color: #fff; } .danger { background: #fee2e2; color: #b91c1c; }
.confirm { display: block; margin: 12px 0; } .jog-grid { display: grid; grid-template-columns: repeat(2, minmax(240px, 1fr)); gap: 8px; }
.jog-row { display: grid; grid-template-columns: 70px 1fr 1fr; gap: 6px; align-items: center; } kbd { font-size: 11px; }
.readout { background: #eef2ff; padding: 10px; border-radius: 6px; line-height: 1.8; margin: 12px 0; }
.notice { padding: 9px 12px; border-radius: 5px; margin: 10px 0; } .warn { background: #fef3c7; color: #92400e; } .error { background: #fee2e2; color: #991b1b; }
.hint { color: #6b7280; font-size: 13px; } .mono { font-family: monospace; }
@media (max-width: 640px) { .jog-grid { grid-template-columns: 1fr; } }
</style>
