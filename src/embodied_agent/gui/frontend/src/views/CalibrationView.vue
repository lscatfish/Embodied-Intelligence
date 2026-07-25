<template>
  <div class="calib-page">
    <h2>{{ $t('calib.title') }}</h2>

    <!-- 拍照区点位 -->
    <div class="panel">
      <h3>{{ $t('calib.zonesTitle') }}</h3>
      <table>
        <thead>
          <tr><th></th><th>X</th><th>Y</th><th>Z</th><th></th></tr>
        </thead>
        <tbody>
          <tr v-for="z in zones" :key="z.key">
            <td>{{ z.label }}</td>
            <template v-if="z.pose && (z.pose.x || z.pose.y || z.pose.z)">
              <td class="mono">{{ fmt(z.pose.x) }}</td>
              <td class="mono">{{ fmt(z.pose.y) }}</td>
              <td class="mono">{{ fmt(z.pose.z) }}</td>
            </template>
            <td v-else colspan="3" class="dim">{{ $t('calib.unset') }}</td>
            <td class="actions">
              <button :disabled="busy" @click="onGotoZone(z.key)">{{ $t('calib.goto') }}</button>
              <button :disabled="busy" @click="onSaveZone(z.key)">{{ $t('calib.save') }}</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 识别测试 -->
    <div class="panel">
      <h3>{{ $t('calib.detectTitle') }}</h3>
      <div class="row">
        <select v-model="detectZone">
          <option value="source">{{ $t('calib.zoneSource') }}</option>
          <option value="target">{{ $t('calib.zoneTarget') }}</option>
        </select>
        <button v-for="c in colors" :key="c.en" class="color-btn" :style="{ background: c.hex }"
                :disabled="busy" @click="onDetect(c.en)">{{ c.zh }}</button>
      </div>
      <table v-if="detectResults.length">
        <thead>
          <tr><th>{{ $t('calib.cameraCoord') }}</th><th>∠</th><th>{{ $t('calib.baseCoord') }}</th></tr>
        </thead>
        <tbody>
          <tr v-for="(o, i) in detectResults" :key="i">
            <td class="mono">({{ o.x.toFixed(1) }}, {{ o.y.toFixed(1) }})</td>
            <td class="mono">{{ o.angle.toFixed(1) }}°</td>
            <td class="mono">({{ o.base[0].toFixed(4) }}, {{ o.base[1].toFixed(4) }})</td>
          </tr>
        </tbody>
      </table>
      <div v-else-if="detected" class="dim">{{ $t('calib.noObject') }}</div>
    </div>

    <!-- 校核流程 -->
    <div class="panel">
      <h3>{{ $t('calib.checkTitle') }}</h3>
      <div class="dim hint">{{ $t('calib.checkHint') }}</div>
      <div class="row">
        <select v-model="checkColor">
          <option v-for="c in colors" :key="c.en" :value="c.en">{{ c.zh }}</option>
        </select>
        <button :disabled="busy" @click="onCheckStart('pick')">{{ $t('calib.startPick') }}</button>
        <button :disabled="busy" @click="onCheckStart('place')">{{ $t('calib.startPlace') }}</button>
      </div>
      <div v-if="pending" class="pending">
        <span>{{ $t('calib.theoretical') }}: <span class="mono">({{ fmt(pending.x) }}, {{ fmt(pending.y) }}, {{ fmt(pending.z) }})</span></span>
        <span class="dim">{{ $t('calib.pendingHint') }}</span>
        <button class="primary" :disabled="busy" @click="onSaveSample">{{ $t('calib.saveSample') }}</button>
      </div>
    </div>

    <!-- 样本与偏移 -->
    <div class="panel">
      <h3>{{ $t('calib.samplesTitle') }}</h3>
      <table v-if="samples.length">
        <thead>
          <tr>
            <th>#</th><th>{{ $t('calib.time') }}</th><th>{{ $t('calib.kind') }}</th>
            <th>dx</th><th>dy</th><th>dz</th><th>dr</th><th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="s in samples" :key="s.id">
            <td>{{ s.id }}</td>
            <td class="mono">{{ s.timestamp }}</td>
            <td>{{ $t('calib.kind' + (s.kind === 'pick' ? 'Pick' : 'Place')) }}</td>
            <td class="mono">{{ fmtMm(s.dx) }}</td>
            <td class="mono">{{ fmtMm(s.dy) }}</td>
            <td class="mono">{{ fmtMm(s.dz) }}</td>
            <td class="mono">{{ s.dr.toFixed(2) }}°</td>
            <td><button class="danger" @click="onDeleteSample(s.id)">{{ $t('calib.delete') }}</button></td>
          </tr>
        </tbody>
      </table>
      <div v-else class="dim">{{ $t('calib.empty') }}</div>

      <h3 class="offset-title">{{ $t('calib.offsetTitle') }}</h3>
      <div class="row">
        <span>{{ $t('calib.currentOffset') }}:</span>
        <span class="mono" v-if="offset">
          dx={{ fmtMm(offset.dx) }} dy={{ fmtMm(offset.dy) }} dz={{ fmtMm(offset.dz) }} dr={{ offset.dr.toFixed(2) }}°
        </span>
        <button class="primary" :disabled="busy || !samples.length" @click="onApply">{{ $t('calib.apply') }}</button>
      </div>
    </div>

    <div v-if="message" class="toast" :class="{ error: messageIsError }">{{ message }}</div>
  </div>
</template>

<script>
import { api } from '../api.js'

const COLORS = [
  { zh: '红', en: 'RED', hex: '#ef4444' },
  { zh: '橙', en: 'ORANGE', hex: '#f97316' },
  { zh: '黄', en: 'YELLOW', hex: '#eab308' },
  { zh: '绿', en: 'GREEN', hex: '#22c55e' },
  { zh: '蓝', en: 'BLUE', hex: '#3b82f6' },
  { zh: '紫', en: 'PURPLE', hex: '#a855f7' },
]

export default {
  name: 'CalibrationView',
  data() {
    return {
      colors: COLORS,
      zones: [],
      detectZone: 'source',
      detectResults: [],
      detected: false,
      checkColor: 'RED',
      pending: null,
      samples: [],
      offset: null,
      busy: false,
      message: '',
      messageIsError: false,
    }
  },
  async mounted() {
    await Promise.all([this.loadZones(), this.loadSamples(), this.loadOffset()])
  },
  methods: {
    fmt(v) { return Number(v).toFixed(4) },
    fmtMm(v) { return (v * 1000).toFixed(1) + 'mm' },
    async run(fn) {
      this.busy = true
      this.message = ''
      try {
        await fn()
      } catch (e) {
        this.notify(String(e), true)
      } finally {
        this.busy = false
      }
    },
    notify(msg, isError = false) {
      this.message = msg
      this.messageIsError = isError
      setTimeout(() => { this.message = '' }, 4000)
    },
    async loadZones() {
      const res = await api.getZones()
      this.zones = res.zones || []
    },
    async loadSamples() {
      const res = await api.getCalibSamples()
      this.samples = res.samples || []
    },
    async loadOffset() {
      const res = await api.getCalibOffset()
      this.offset = res.offset || null
    },
    async onGotoZone(key) {
      if (!window.confirm(this.$t('calib.confirmGoto'))) return
      await this.run(async () => {
        await api.gotoZone(key)
      })
    },
    async onSaveZone(key) {
      await this.run(async () => {
        await api.saveZone(key)
        await this.loadZones()
      })
    },
    async onDetect(color) {
      await this.run(async () => {
        const res = await api.calibDetect(this.detectZone, color)
        this.detectResults = res.objects || []
        this.detected = true
      })
    },
    async onCheckStart(kind) {
      if (!window.confirm(this.$t('calib.confirmGoto'))) return
      await this.run(async () => {
        const res = await api.calibCheckStart(kind, this.checkColor)
        if (!res.ok) throw new Error(res.detail || 'failed')
        this.pending = res.theoretical
      })
    },
    async onSaveSample() {
      await this.run(async () => {
        const res = await api.calibSample()
        if (!res.ok) throw new Error(res.detail || 'failed')
        this.pending = null
        await this.loadSamples()
      })
    },
    async onDeleteSample(id) {
      await api.deleteCalibSample(id)
      await this.loadSamples()
    },
    async onApply() {
      if (!window.confirm(this.$t('calib.confirmApply'))) return
      await this.run(async () => {
        const res = await api.calibApply()
        if (!res.ok) throw new Error(res.detail || 'failed')
        this.offset = res.offset
        this.notify(this.$t('calib.applied'))
      })
    },
  },
}
</script>

<style scoped>
.calib-page { max-width: 900px; margin: 0 auto; }
h2 { font-size: 18px; margin-bottom: 12px; }
h3 { font-size: 14px; margin-bottom: 8px; }
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 8px; }
th, td { padding: 4px 8px; border-bottom: 1px solid #eee; text-align: left; }
.mono { font-family: monospace; }
.dim { color: #9ca3af; font-size: 13px; }
.hint { margin-bottom: 8px; }
.row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 8px 0; }
.actions button { margin-right: 6px; }
button { padding: 4px 12px; font-size: 13px; border: none; border-radius: 4px; background: #e5e7eb; cursor: pointer; }
button:hover { background: #d1d5db; }
button:disabled { opacity: .5; cursor: not-allowed; }
button.primary { background: #2563eb; color: #fff; }
button.primary:hover { background: #1d4ed8; }
button.danger { background: #fee2e2; color: #b91c1c; padding: 2px 8px; }
.color-btn { color: #fff; width: 40px; }
select { padding: 4px 8px; font-size: 13px; }
.pending { display: flex; align-items: center; gap: 12px; margin-top: 8px; padding: 8px; background: #fef9c3; border-radius: 6px; }
.offset-title { margin-top: 16px; }
.toast { position: fixed; bottom: 24px; right: 24px; padding: 10px 18px; border-radius: 6px; background: #dcfce7; color: #166534; box-shadow: 0 2px 8px rgba(0,0,0,.15); }
.toast.error { background: #fee2e2; color: #b91c1c; }
</style>
