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
      <div v-if="status.tool_tip" class="readout mono">
        <div>{{ $t('verticality.toolTip') }}: {{ $t('verticality.toolTipOffset') }} {{ tipOffsetText }}</div>
        <div>{{ $t('verticality.tipResidual') }}: {{ num(status.tool_tip.residual_rms_mm) }}mm · {{ status.tool_tip.measured_at || '—' }}</div>
      </div>
      <div v-if="status.tool_tip" class="actions">
        <button class="danger" :disabled="busy" @click="deleteToolTip">{{ $t('verticality.deleteToolTip') }}</button>
      </div>
      <p v-else class="hint">{{ $t('verticality.toolTipUncalibrated') }}</p>
      <p class="hint">{{ $t('verticality.hint') }}</p>
      <p class="hint">{{ $t('verticality.flow') }}</p>
      <label class="confirm"><input v-model="sceneConfirmed" type="checkbox" /> {{ $t('verticality.sceneConfirmed') }}</label>
      <button class="primary" :disabled="busy || !sceneConfirmed" @click="start">{{ $t('verticality.start') }}</button>
    </section>

    <section v-else-if="stage === 'jogging'" class="panel manual">
      <h3>{{ $t('verticality.jogging') }}</h3>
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
      <div class="actions">
        <button class="primary" :disabled="busy" @click="confirm">{{ $t('verticality.confirm') }}</button>
        <button class="danger" :disabled="busy" @click="cancel">{{ $t('verticality.cancel') }}</button>
      </div>
    </section>

    <section v-else-if="stage === 'tip_calibration'" class="panel manual">
      <h3>{{ $t('verticality.tipStage') }}</h3>
      <p class="hint">{{ $t('verticality.tipHint') }}</p>
      <div class="steps">
        <label>{{ $t('verticality.translationStep') }}
          <select v-model.number="translationStep"><option v-for="v in status.tip_translation_steps_mm" :key="v" :value="v">{{ v }}mm</option></select>
        </label>
        <label>{{ $t('verticality.rotationStep') }}
          <select v-model.number="rotationStep"><option v-for="v in status.rotation_steps_deg" :key="v" :value="v">{{ v }}°</option></select>
        </label>
        <span class="mono">{{ $t('verticality.boundary') }}: {{ num(status.boundary_remaining_deg) }}°</span>
      </div>
      <div class="jog-grid">
        <div v-for="axis in tipTranslationAxes" :key="axis" class="jog-row">
          <span>{{ axis.toUpperCase() }}</span>
          <button :disabled="busy" @click="tipJog(axis, -1)">−</button>
          <button :disabled="busy" @click="tipJog(axis, 1)">+</button>
        </div>
        <div v-for="axis in axes" :key="axis.name" class="jog-row">
          <span>{{ axis.label }}</span>
          <button :disabled="busy" @click="tipJog(axis.name, -1)">− <kbd>{{ axis.minus }}</kbd></button>
          <button :disabled="busy" @click="tipJog(axis.name, 1)">+ <kbd>{{ axis.plus }}</kbd></button>
        </div>
      </div>
      <div class="readout mono">
        <div>{{ $t('verticality.livePoseXyz') }}: {{ xyzText }}</div>
        <div>{{ $t('verticality.livePose') }}: {{ rpyText }}</div>
        <div>{{ $t('verticality.tipPressCount') }}: {{ status.tip_press_count || 0 }}</div>
      </div>
      <div class="actions">
        <button class="primary" :disabled="busy" @click="tipPress">{{ $t('verticality.tipPress') }}</button>
        <button :disabled="busy || (status.tip_press_count || 0) === 0" @click="tipPressUndo">{{ $t('verticality.tipPressUndo') }}</button>
        <button class="primary" :disabled="busy || (status.tip_press_count || 0) < 3" @click="tipConfirm">{{ $t('verticality.tipConfirm') }}</button>
        <button class="danger" :disabled="busy" @click="cancel">{{ $t('verticality.cancel') }}</button>
      </div>
    </section>

    <section v-else-if="stage === 'complete'" class="panel">
      <h3>{{ $t('verticality.complete') }}</h3>
      <div class="readout mono">
        <div>{{ $t('verticality.angle') }}: {{ num(status.correction_angle_deg) }}°</div>
        <div v-if="status.tool_tip">{{ $t('verticality.toolTip') }}: {{ $t('verticality.toolTipOffset') }} {{ tipOffsetText }}</div>
      </div>
      <div class="notice warn">{{ $t('verticality.invalidated') }}</div>
      <label class="confirm"><input v-model="tipSceneConfirmed" type="checkbox" /> {{ $t('verticality.tipSceneConfirmed') }}</label>
      <div class="actions">
        <button class="primary" :disabled="busy || !tipSceneConfirmed" @click="tipStart">{{ $t('verticality.tipStart') }}</button>
        <button :disabled="busy" @click="end">{{ $t('verticality.tipEnd') }}</button>
      </div>
    </section>

    <section v-else class="panel">
      <h3>{{ $t('verticality.recovery') }}</h3>
      <p>{{ $t('verticality.recoveryHint') }}</p>
      <button class="danger" :disabled="busy" @click="resolveRecovery">{{ $t('verticality.recoveryConfirmed') }}</button>
    </section>
  </div>
</template>

<script>
import { api } from '../api.js'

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
  data() {
    return {
      status: { stage: 'idle' },
      sceneConfirmed: false,
      tipSceneConfirmed: false,
      rotationStep: 0.5,
      translationStep: 1.0,
      busy: false,
      error: '',
      axes: AXES,
      tipTranslationAxes: ['x', 'y', 'z'],
    }
  },
  computed: {
    stage() { return this.status.stage || 'idle' },
    rpyText() {
      const rpy = this.status.current_pose_rpy_deg
      if (!rpy) return '—'
      return rpy.map((v) => Number(v).toFixed(2) + '°').join(' / ')
    },
    xyzText() {
      const xyz = this.status.current_pose_xyz_mm
      if (!xyz) return '—'
      return xyz.map((v) => Number(v).toFixed(1)).join(' / ')
    },
    tipOffsetText() {
      const tip = this.status.tool_tip?.tool_tip_mm
      if (!tip) return '—'
      return `${Math.hypot(tip[0], tip[1]).toFixed(1)}mm (${tip.map((v) => Number(v).toFixed(1)).join(', ')})`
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
    async confirm() { await this.run(async () => { this.status = await api.verticalityConfirm() }) },
    async tipStart() { await this.run(async () => { this.status = await api.verticalityTipStart(this.tipSceneConfirmed) }) },
    async tipJog(axis, direction) { await this.run(async () => { this.status = await api.verticalityTipJog(axis, direction, this.translationStep, this.rotationStep) }) },
    async tipPress() { await this.run(async () => { this.status = await api.verticalityTipPress() }) },
    async tipPressUndo() { await this.run(async () => { this.status = await api.verticalityTipUndo() }) },
    async tipConfirm() { await this.run(async () => { this.status = await api.verticalityTipConfirm(); this.tipSceneConfirmed = false }) },
    async deleteCorrection() {
      if (!window.confirm(this.$t('verticality.deleteCorrectionConfirm'))) return
      await this.run(async () => { this.status = await api.verticalityDeleteCorrection() })
    },
    async deleteToolTip() {
      if (!window.confirm(this.$t('verticality.deleteToolTipConfirm'))) return
      await this.run(async () => { this.status = await api.verticalityDeleteToolTip() })
    },
    async cancel() { if (window.confirm(this.$t('verticality.cancelConfirm'))) await this.run(async () => { this.status = await api.verticalityCancel() }) },
    async end() { await this.run(async () => { this.status = await api.verticalityEnd(); this.sceneConfirmed = false; this.tipSceneConfirmed = false }) },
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
