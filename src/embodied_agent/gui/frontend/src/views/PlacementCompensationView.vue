<template>
  <div class="page">
    <h2>{{ $t('compensation.title') }}</h2>
    <p class="hint">{{ $t('compensation.hint') }}</p>
    <div v-if="error" class="notice error">{{ error }}</div>

    <section v-if="stage === 'idle'" class="panel">
      <h3>{{ $t('compensation.ready') }}</h3>
      <p v-if="view.delta_t_mean">{{ $t('compensation.deltaTMean') }}：<span class="mono">{{ fmt([...view.delta_t_mean.translation_mm, view.delta_t_mean.angle_deg]) }}</span></p>
      <ul v-if="precheck.length" class="precheck">
        <li v-for="(item, index) in precheck" :key="index" :class="item.ok ? 'ok' : 'fail'">
          {{ item.kind }}{{ item.scope ? '/' + item.scope : '' }}：{{ item.ok ? '✓' : (item.reason || '✗') }}
        </li>
      </ul>
      <div class="selectors">
        <label>{{ $t('compensation.mode') }}
          <select v-model="mode">
            <option value="learn">{{ $t('compensation.learn') }}</option>
            <option value="verify">{{ $t('compensation.verify') }}</option>
          </select>
        </label>
        <label>{{ $t('compensation.rounds') }}
          <select v-model.number="rounds">
            <option v-for="n in 5" :key="n" :value="n">{{ n }}</option>
          </select>
        </label>
      </div>
      <button class="primary" :disabled="busy || !precheckAllOk" @click="start">{{ $t('compensation.start') }}</button>
    </section>

    <section v-else-if="stage === 'running'" class="panel">
      <h3>{{ $t('compensation.running') }}</h3>
      <p>{{ $t('compensation.progress', { round: view.round_index, total: view.rounds_total, samples: view.sample_count }) }}</p>
      <p v-if="mappingText" class="mono">{{ mappingText }}</p>
      <button class="danger" :disabled="busy" @click="cancel">{{ $t('compensation.cancel') }}</button>
    </section>

    <section v-else-if="stage === 'waiting_reset'" class="panel">
      <h3>{{ $t('compensation.waitingReset') }}</h3>
      <p>{{ $t('compensation.waitingResetHint') }}</p>
      <button class="primary" :disabled="busy" @click="confirmReset">{{ $t('compensation.confirmReset') }}</button>
      <button class="danger" :disabled="busy" @click="cancel">{{ $t('compensation.cancel') }}</button>
    </section>

    <section v-else-if="stage === 'complete'" class="panel">
      <h3>{{ $t('compensation.complete') }}</h3>
      <p>{{ $t('compensation.completeHint') }}</p>
      <p v-if="view.verify_verdict" :class="view.verify_verdict.passed ? 'verdict pass' : 'verdict fail'">
        {{ view.verify_verdict.passed ? $t('compensation.verdictPass') : $t('compensation.verdictFail') }}
        （{{ $t('compensation.verdictDetail', { max: view.verify_verdict.max_mm.toFixed(2), mean: view.verify_verdict.mean_mm.toFixed(2) }) }}）
      </p>
      <p v-if="view.session_dir" class="mono">{{ view.session_dir }}</p>
      <button :disabled="busy" @click="refresh">{{ $t('compensation.back') }}</button>
    </section>

    <section v-else-if="stage === 'recovery_required'" class="panel">
      <h3>{{ $t('compensation.recovery') }}</h3>
      <p>{{ $t('compensation.recoveryHint') }}</p>
      <button class="primary" :disabled="busy" @click="resolveRecovery">{{ $t('compensation.recoveryConfirmed') }}</button>
    </section>

    <section class="panel">
      <h3>{{ $t('compensation.experience') }}</h3>
      <p v-if="!experience.fingerprints_match" class="notice warn">{{ $t('compensation.fingerprintStale') }}</p>
      <div class="layers">
        <label><input type="checkbox" :checked="experience.global_active" :disabled="busy" @change="toggleGlobal($event.target.checked)" /> {{ $t('compensation.globalLayer') }}</label>
        <label><input type="checkbox" :checked="experience.tray_active" :disabled="busy" @change="toggleTray($event.target.checked)" /> {{ $t('compensation.trayLayer') }}</label>
      </div>
      <p>{{ $t('compensation.globalValue') }}：<span class="mono">{{ fmt(experience.global_mm) }}</span></p>
      <table v-if="trayRows.length">
        <thead><tr><th>{{ $t('compensation.tray') }}</th><th>{{ $t('compensation.residual') }}</th></tr></thead>
        <tbody>
          <tr v-for="row in trayRows" :key="row.key"><td>{{ colorName(row.key) }}</td><td class="mono">{{ fmt(row.value) }}</td></tr>
        </tbody>
      </table>
      <button class="danger" :disabled="busy" @click="resetExperience">{{ $t('compensation.resetExperience') }}</button>
    </section>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api.js'

const { t } = useI18n()
const view = reactive({ stage: 'idle', sample_count: 0, round_index: 0, rounds_total: 0, mapping: {}, experience: {}, delta_t_mean: null, verify_verdict: null, session_dir: '' })
const precheck = ref([])
const mode = ref('learn')
const rounds = ref(3)
const busy = ref(false)
const error = ref('')
let timer = null

const stage = computed(() => view.stage)
const experience = computed(() => view.experience || {})
const precheckAllOk = computed(() => precheck.value.length > 0 && precheck.value.every((item) => item.ok))
const trayRows = computed(() => Object.entries(experience.value.trays || {}).map(([key, value]) => ({ key, value })))
const mappingText = computed(() => Object.entries(view.mapping || {}).map(([block, tray]) => `${colorName(block)}→${colorName(tray)}`).join('、'))

function colorName(key) {
  const color = String(key).replace(/^T_/, '')
  return t(`placement.color.${color}`) !== `placement.color.${color}` ? t(`placement.color.${color}`) : color
}

function fmt(mm) {
  if (!Array.isArray(mm)) return '—'
  return `x ${mm[0].toFixed(2)} / y ${mm[1].toFixed(2)} mm, yaw ${mm[2].toFixed(2)}°`
}

async function refresh() {
  try {
    Object.assign(view, await api.placementCompensationStatus())
    error.value = view.error && view.stage !== 'idle' ? view.error : ''
    if (view.stage === 'idle') {
      precheck.value = await api.placementCompensationPrecheck()
    }
  } catch (exc) {
    error.value = String(exc.message || exc)
  }
}

async function run(action) {
  busy.value = true
  error.value = ''
  try {
    Object.assign(view, await action())
  } catch (exc) {
    error.value = exc.detail?.message || String(exc.message || exc)
  } finally {
    busy.value = false
  }
}

const start = () => run(() => api.placementCompensationStart(mode.value, rounds.value))
const confirmReset = () => run(() => api.placementCompensationConfirmReset())
const cancel = () => run(() => api.placementCompensationCancel())
const resolveRecovery = () => run(() => api.placementCompensationResolveRecovery())
const resetExperience = () => run(() => api.placementCompensationResetExperience())
const toggleGlobal = (checked) => run(() => api.placementCompensationLayers(checked, null))
const toggleTray = (checked) => run(() => api.placementCompensationLayers(null, checked))

onMounted(() => {
  refresh()
  timer = setInterval(refresh, 2000)
})
onUnmounted(() => clearInterval(timer))
</script>

<style scoped>
.page { padding: 16px; max-width: 860px; }
.panel { border: 1px solid var(--border, #ccc); border-radius: 8px; padding: 12px 16px; margin-bottom: 14px; }
.selectors { display: flex; gap: 16px; margin-bottom: 10px; }
.layers { display: flex; gap: 16px; margin-bottom: 8px; }
.hint { color: #666; }
.mono { font-family: monospace; }
.notice { padding: 8px 12px; border-radius: 6px; margin-bottom: 10px; }
.notice.error { background: #fde8e8; color: #b91c1c; }
.notice.warn { background: #fef3c7; color: #92400e; }
button { margin-right: 8px; }
table { border-collapse: collapse; margin: 8px 0; }
td, th { border: 1px solid var(--border, #ccc); padding: 4px 10px; }
.precheck { list-style: none; padding: 0; margin: 8px 0; }
.precheck li.ok { color: #15803d; }
.precheck li.fail { color: #b91c1c; }
.verdict.pass { color: #15803d; font-weight: bold; }
.verdict.fail { color: #b91c1c; font-weight: bold; }
</style>
