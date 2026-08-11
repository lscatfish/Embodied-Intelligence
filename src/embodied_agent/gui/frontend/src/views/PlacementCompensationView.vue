<template>
  <div class="page">
    <h2>{{ $t('compensation.title') }}</h2>
    <p class="hint">{{ $t('compensation.hint') }}</p>
    <div v-if="error" class="notice error">{{ error }}</div>

    <section v-if="stage === 'idle'" class="panel">
      <h3>{{ $t('compensation.ready') }}</h3>
      <p v-if="view.delta_t_mean" class="hint">
        {{ $t('compensation.deltaTMean') }}：<span class="mono">{{ fmt([...view.delta_t_mean.translation_mm, view.delta_t_mean.angle_deg]) }}</span>
      </p>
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
      <p class="hint">{{ $t('compensation.resumeHint') }}</p>
    </section>

    <section v-else-if="stage === 'running'" class="panel">
      <h3>{{ $t('compensation.running') }}</h3>
      <p>{{ $t('compensation.progress', { round: view.round_index, total: view.rounds_total, samples: view.sample_count }) }}</p>
      <p v-if="mappingText" class="mono">{{ mappingText }}</p>
      <button class="danger" :disabled="busy" @click="cancel">{{ $t('compensation.cancel') }}</button>
    </section>

    <section v-else-if="stage === 'waiting_reset'" class="panel">
      <h3>{{ $t('compensation.waitingReset') }}</h3>
      <p v-if="zeroSampleRound" class="notice error">
        {{ $t('compensation.zeroSampleRound', { round: view.last_round.round, total: view.last_round.total }) }}
      </p>
      <p>{{ $t('compensation.waitingResetHint') }}</p>
      <button class="primary" :disabled="busy" @click="confirmReset">{{ $t('compensation.confirmReset') }}</button>
      <button class="danger" :disabled="busy" @click="cancel">{{ $t('compensation.cancel') }}</button>
    </section>

    <section v-else-if="stage === 'complete'" class="panel">
      <h3>{{ $t('compensation.complete') }}</h3>
      <p v-if="view.verify_verdict" :class="view.verify_verdict.passed ? 'badge pass' : 'badge fail'">
        {{ view.verify_verdict.passed ? $t('compensation.verdictPass') : $t('compensation.verdictFail') }}
        （{{ $t('compensation.verdictDetail', { max: view.verify_verdict.max_mm.toFixed(2), mean: view.verify_verdict.mean_mm.toFixed(2) }) }}）
      </p>
      <p>{{ $t('compensation.completeHint') }}</p>
      <button class="primary" :disabled="busy" @click="dismiss">{{ $t('compensation.dismiss') }}</button>
    </section>

    <section v-else-if="stage === 'recovery_required'" class="panel">
      <h3>{{ $t('compensation.recovery') }}</h3>
      <p>{{ $t('compensation.recoveryHint') }}</p>
      <button class="primary" :disabled="busy" @click="resolveRecovery">{{ $t('compensation.recoveryConfirmed') }}</button>
    </section>

    <section v-if="report" class="panel">
      <h3>
        {{ $t('compensation.reportTitle') }}
        <span class="badge mode">{{ report.mode === 'learn' ? $t('compensation.learnBadge') : $t('compensation.verifyBadge') }}</span>
      </h3>
      <p class="hint">{{ $t('compensation.reportMeta', { rounds: report.rounds, time: fmtTime(report.finished_at) }) }}
        <span v-if="report.session_dir" class="mono">{{ report.session_dir }}</span>
      </p>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>{{ $t('compensation.colRound') }}</th>
              <th>{{ $t('compensation.colPair') }}</th>
              <th>dx</th>
              <th>dy</th>
              <th>{{ $t('compensation.colMag') }}</th>
              <th>{{ $t('compensation.colYaw') }}</th>
              <th>{{ $t('compensation.colTransport') }}</th>
              <th>{{ $t('compensation.colStatus') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(row, index) in report.samples" :key="index" :class="rowClass(row)">
              <td>{{ row.round }}</td>
              <td>{{ colorName(row.block_color) }}→{{ colorName(row.tray_color) }}</td>
              <template v-if="row.status === 'ok'">
                <td class="mono">{{ signed(row.dx_mm) }}</td>
                <td class="mono">{{ signed(row.dy_mm) }}</td>
                <td class="mono">{{ row.magnitude_mm.toFixed(2) }}</td>
                <td class="mono">{{ signed(row.yaw_err_deg, '°') }}</td>
                <td class="mono">{{ signed(row.transport_rotation_deg, '°') }}</td>
                <td>{{ sampleStatus(row) }}</td>
              </template>
              <template v-else>
                <td colspan="5" class="fail-reason">{{ row.fail_reason }}</td>
                <td>{{ $t('compensation.statusFailed') }}</td>
              </template>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="report.axis_spread && report.axis_spread.std_dx_mm !== null" class="hint">
        {{ $t('compensation.axisSpread', { dx: report.axis_spread.std_dx_mm.toFixed(2), dy: report.axis_spread.std_dy_mm.toFixed(2) }) }}
      </p>
      <p v-if="regressionText" class="hint">{{ regressionText }}</p>
      <p v-if="report.verify_verdict" :class="report.verify_verdict.passed ? 'badge pass' : 'badge fail'">
        {{ report.verify_verdict.passed ? $t('compensation.verdictPass') : $t('compensation.verdictFail') }}
        （{{ $t('compensation.verdictDetail', { max: report.verify_verdict.max_mm.toFixed(2), mean: report.verify_verdict.mean_mm.toFixed(2) }) }}）
      </p>
      <p v-for="(warning, index) in report.warnings || []" :key="index" class="notice warn">{{ warning }}</p>
      <p v-if="report.learn_note" class="hint">{{ report.learn_note }}</p>
    </section>

    <section v-if="verdictHistory.length" class="panel">
      <h3>{{ $t('compensation.verdictHistory') }}</h3>
      <p class="hint">{{ $t('compensation.verdictHistoryHint') }}</p>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>{{ $t('compensation.colTime') }}</th>
              <th>{{ $t('compensation.colResult') }}</th>
              <th>{{ $t('compensation.colMax') }}</th>
              <th>{{ $t('compensation.colMean') }}</th>
              <th>{{ $t('compensation.colLayers') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(entry, index) in [...verdictHistory].reverse()" :key="index">
              <td class="mono">{{ fmtTime(entry.finished_at) }}</td>
              <td><span :class="entry.verdict.passed ? 'badge pass' : 'badge fail'">{{ entry.verdict.passed ? $t('compensation.verdictPass') : $t('compensation.verdictFail') }}</span></td>
              <td class="mono">{{ entry.verdict.max_mm.toFixed(2) }}</td>
              <td class="mono">{{ entry.verdict.mean_mm.toFixed(2) }}</td>
              <td>{{ layerSnapshot(entry.layers) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section class="panel">
      <h3>{{ $t('compensation.experience') }}</h3>
      <p v-if="!experience.fingerprints_match" class="notice warn">{{ $t('compensation.fingerprintStale') }}</p>
      <div class="layers">
        <label><input type="checkbox" :checked="experience.global_active" :disabled="busy" @change="toggle('global_active', $event.target.checked)" /> {{ $t('compensation.globalLayer') }}</label>
        <label><input type="checkbox" :checked="experience.tray_active" :disabled="busy" @change="toggle('tray_active', $event.target.checked)" /> {{ $t('compensation.trayLayer') }}</label>
        <label><input type="checkbox" :checked="experience.xy_active" :disabled="busy" @change="toggle('xy_active', $event.target.checked)" /> {{ $t('compensation.channelXy') }}</label>
        <label><input type="checkbox" :checked="experience.yaw_active" :disabled="busy" @change="toggle('yaw_active', $event.target.checked)" /> {{ $t('compensation.channelYaw') }}</label>
      </div>
      <p>{{ $t('compensation.globalValue') }}：<span class="mono">{{ fmt(experience.global_mm) }}</span></p>
      <p>{{ $t('compensation.toolPushValue') }}：<span class="mono">{{ fmtTool(experience.tool_push_mm) }}</span></p>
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
import { SerialPoller } from '../serial_poller.js'

const { t } = useI18n()
const view = reactive({
  stage: 'idle', sample_count: 0, round_index: 0, rounds_total: 0, mapping: {},
  experience: {}, delta_t_mean: null, verify_verdict: null, session_dir: '',
  report: null, verdict_history: [], last_round: null,
})
const precheck = ref([])
const mode = ref('learn')
const rounds = ref(3)
const busy = ref(false)
const error = ref('')
let poller = null

const stage = computed(() => view.stage)
const experience = computed(() => view.experience || {})
const report = computed(() => view.report)
const verdictHistory = computed(() => view.verdict_history || [])
const precheckAllOk = computed(() => precheck.value.length > 0 && precheck.value.every((item) => item.ok))
const zeroSampleRound = computed(() => view.last_round && view.last_round.accepted === 0 && view.last_round.total > 0)
const trayRows = computed(() => Object.entries(experience.value.trays || {}).map(([key, value]) => ({ key, value })))
const mappingText = computed(() => Object.entries(view.mapping || {}).map(([block, tray]) => `${colorName(block)}→${colorName(tray)}`).join('、'))

const regressionText = computed(() => {
  const regression = report.value && report.value.regression
  if (!regression) return ''
  if (!regression.sufficient) {
    return t('compensation.regressionInsufficient', { n: regression.n, span: regression.span_deg.toFixed(0) })
  }
  if (regression.significant) {
    return t('compensation.regressionSignificant', { amp: regression.amplitude_mm.toFixed(2), n: regression.n, span: regression.span_deg.toFixed(0) })
  }
  return t('compensation.regressionNotSignificant', { amp: regression.amplitude_mm.toFixed(2), n: regression.n, span: regression.span_deg.toFixed(0) })
})

function colorName(key) {
  const color = String(key).replace(/^T_/, '')
  return t(`placement.color.${color}`) !== `placement.color.${color}` ? t(`placement.color.${color}`) : color
}

function fmt(mm) {
  if (!Array.isArray(mm)) return '—'
  return `x ${mm[0].toFixed(2)} / y ${mm[1].toFixed(2)} mm, yaw ${mm[2].toFixed(2)}°`
}

function fmtTool(mm) {
  if (!mm || typeof mm.forward_mm !== 'number' || typeof mm.left_mm !== 'number') return '—'
  return `forward ${mm.forward_mm.toFixed(2)} / left ${mm.left_mm.toFixed(2)} mm`
}

function signed(value, unit = '') {
  if (value === null || value === undefined) return '—'
  return `${value >= 0 ? '+' : ''}${value.toFixed(2)}${unit}`
}

function fmtTime(iso) {
  if (!iso) return '—'
  return String(iso).replace('T', ' ').slice(5, 19)
}

function rowClass(row) {
  if (row.status !== 'ok') return 'stale'
  if (row.accepted === false) return 'rejected'
  return ''
}

function sampleStatus(row) {
  if (row.accepted === false) return t('compensation.statusRejected')
  if (row.yaw_status === 'skipped_outlier') return t('compensation.yawSkippedOutlier')
  if (row.yaw_status === 'skipped_frame_guard') return t('compensation.yawSkippedGuard')
  if (row.accepted === true) return t('compensation.statusLearned')
  return t('compensation.statusOk')
}

function layerSnapshot(layers) {
  if (!layers) return '—'
  const items = [
    [t('compensation.snapGlobal'), layers.global_active],
    [t('compensation.snapTray'), layers.tray_active],
    ['XY', layers.xy_active],
    ['yaw', layers.yaw_active],
  ]
  return items.map(([name, on]) => `${name}${on ? '✓' : '✗'}`).join(' ')
}

async function refresh(signal) {
  const status = await api.placementCompensationStatus({ signal })
  const nextPrecheck = status.stage === 'idle'
    ? await api.placementCompensationPrecheck({ signal })
    : precheck.value
  return { status, nextPrecheck }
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
const dismiss = () => run(() => api.placementCompensationDismiss())
const resetExperience = () => run(() => api.placementCompensationResetExperience())
const toggle = (flag, checked) => run(() => api.placementCompensationLayers({ [flag]: checked }))

onMounted(() => {
  poller = new SerialPoller(refresh, {
    intervalMs: 2000,
    onResult: ({ status, nextPrecheck }) => {
      Object.assign(view, status)
      error.value = view.error && view.stage !== 'idle' ? view.error : ''
      precheck.value = nextPrecheck
    },
    onError: (exc) => { error.value = String(exc.message || exc) },
  })
  poller.start()
})
onUnmounted(() => poller?.stop())
</script>

<style scoped>
.page { max-width: 980px; margin: 0 auto; padding: 16px; }
h2 { font-size: 18px; margin-bottom: 8px; }
h3 { font-size: 15px; margin: 0 0 10px; }
.panel { background: #fff; border-radius: 8px; padding: 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
.selectors, .layers { display: flex; gap: 16px; flex-wrap: wrap; margin: 12px 0; }
select { padding: 5px 8px; }
button { padding: 6px 12px; border: 0; border-radius: 4px; cursor: pointer; background: #e5e7eb; margin-right: 8px; }
button:disabled { opacity: .5; cursor: not-allowed; }
.primary { background: #2563eb; color: #fff; }
.danger { background: #fee2e2; color: #b91c1c; }
.hint { color: #6b7280; font-size: 13px; }
.mono { font-family: monospace; font-size: 12px; }
.notice { padding: 9px 12px; border-radius: 5px; margin: 10px 0; }
.notice.error { background: #fee2e2; color: #991b1b; }
.notice.warn { background: #fef3c7; color: #92400e; }
.badge { display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; }
.badge.pass { background: #dcfce7; color: #15803d; }
.badge.fail { background: #fee2e2; color: #b91c1c; }
.badge.mode { background: #eef2ff; color: #3730a3; margin-left: 8px; }
.precheck { list-style: none; padding: 0; margin: 8px 0; column-count: 2; }
.precheck li.ok { color: #15803d; }
.precheck li.fail { color: #b91c1c; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 13px; }
th, td { padding: 6px 8px; border-bottom: 1px solid #eee; text-align: left; white-space: nowrap; }
tr.stale { color: #9ca3af; }
tr.rejected { color: #b91c1c; }
.fail-reason { color: #b91c1c; }
@media (max-width: 640px) { .precheck { column-count: 1; } }
</style>
