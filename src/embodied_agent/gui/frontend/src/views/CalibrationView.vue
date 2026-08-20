<template>
  <div class="calib-page">
    <h2>{{ $t('calib.title') }}</h2>

    <!-- 机械臂移动（精简模式，issue #107）：就地 jog + 拍照确认视野，免于切调试页 -->
    <ArmMovePanel compact />

    <!-- ① 点位管理（全部机器人点位统一入口） -->
    <div class="panel">
      <h3>{{ $t('calib.wpTitle') }}</h3>

      <!-- 拍照区组 -->
      <h4 class="group-title">{{ $t('calib.zoneGroup') }}</h4>
      <table>
        <thead>
          <tr>
            <th>{{ $t('calib.colName') }}</th><th>{{ $t('calib.colKey') }}</th>
            <th>X</th><th>Y</th><th>Z</th>
            <th>{{ $t('calib.colCalib') }}</th><th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="z in zones" :key="z.key">
            <td>
              <span v-if="editingNote !== z.key">{{ z.label }}</span>
              <input v-else v-model="editingNoteValue" class="note-input" @keyup.enter="onSaveNote(z.key)" />
            </td>
            <td class="mono dim">{{ z.key }}</td>
            <template v-if="z.pose && (z.pose.x || z.pose.y || z.pose.z)">
              <td class="mono">{{ fmt(z.pose.x) }}</td>
              <td class="mono">{{ fmt(z.pose.y) }}</td>
              <td class="mono">{{ fmt(z.pose.z) }}</td>
            </template>
            <td v-else colspan="3" class="dim">{{ $t('calib.unset') }}</td>
            <td>
              <span v-if="!z.needs_calibration" class="dim">{{ $t('calib.noCalibNeeded') }}</span>
              <a v-else class="calib-link" :class="{ bad: !calibState(z.key).calibrated, warn: calibState(z.key).error_excessive }"
                 @click="goHomography(z.key)">
                <template v-if="calibState(z.key).calibrated">
                  ✅ {{ calibState(z.key).layer_count }}{{ $t('calib.layerCount') }}
                  <template v-if="calibState(z.key).reprojection_error_px !== null">
                    ({{ calibState(z.key).reprojection_error_px.toFixed(1) }}px)
                  </template>
                </template>
                <template v-else>❌ {{ $t('calib.uncalibrated') }}</template>
              </a>
            </td>
            <td class="actions">
              <button :disabled="busy" @click="onTogglePin(z.key, z.pinned)">{{ z.pinned ? $t('calib.unpin') : $t('calib.pin') }}</button>
              <button :disabled="busy" @click="onGotoZone(z.key)">{{ $t('calib.goto') }}</button>
              <button :disabled="busy" @click="onSaveZone(z.key)">{{ $t('calib.save') }}</button>
              <button v-if="editingNote !== z.key" :disabled="busy" @click="startEditNote(z.key, z.label)">{{ $t('calib.rename') }}</button>
              <template v-else>
                <button class="primary" :disabled="busy" @click="onSaveNote(z.key)">✓</button>
                <button :disabled="busy" @click="editingNote = null">✕</button>
              </template>
              <button :disabled="busy" @click="onClearWp(z.key)">{{ $t('calib.clear') }}</button>
            </td>
          </tr>
        </tbody>
      </table>

      <!-- 任务二观测站位组（issue #550）：主观察位 + 补充观察点，展开/收起为页面级简单实现 -->
      <h4 class="group-title">{{ $t('calib.stationGroup') }}</h4>
      <div v-for="area in stationsView" :key="area.key" class="station-area">
        <div class="station-header">
          <button class="expand-btn" :disabled="busy" @click="toggleArea(area.key)">
            {{ isAreaExpanded(area.key) ? '▼' : '▶' }}
          </button>
          <span class="station-title">
            {{ area.label }}（{{ $t('calib.mainStation') }} {{ area.main.waypoint }} ·
            {{ area.main.taught ? $t('calib.taught') : $t('calib.unset') }}）
          </span>
          <button :disabled="busy" @click="onAddSub(area.key)">{{ $t('calib.addSub') }}</button>
        </div>
        <table v-if="isAreaExpanded(area.key)">
          <thead>
            <tr>
              <th>{{ $t('calib.colName') }}</th><th>{{ $t('calib.colKey') }}</th>
              <th>X</th><th>Y</th><th>Z</th><th></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="s in area.subs" :key="s.name">
              <td>
                <span v-if="editingNote !== s.name">{{ s.note || '—' }}</span>
                <input v-else v-model="editingNoteValue" class="note-input" @keyup.enter="onSaveNote(s.name)" />
              </td>
              <td class="mono dim">{{ s.name }}</td>
              <template v-if="s.taught">
                <td class="mono">{{ fmt(s.x) }}</td>
                <td class="mono">{{ fmt(s.y) }}</td>
                <td class="mono">{{ fmt(s.z) }}</td>
              </template>
              <td v-else colspan="3" class="dim">{{ $t('calib.unset') }}</td>
              <td class="actions">
                <button :disabled="busy" @click="onGotoWp(s.name)">{{ $t('calib.goto') }}</button>
                <button :disabled="busy" @click="onCaptureWp(s.name)">{{ $t('calib.save') }}</button>
                <button v-if="editingNote !== s.name" :disabled="busy" @click="startEditNote(s.name, s.note)">{{ $t('calib.rename') }}</button>
                <template v-else>
                  <button class="primary" :disabled="busy" @click="onSaveNote(s.name)">✓</button>
                  <button :disabled="busy" @click="editingNote = null">✕</button>
                </template>
                <button class="danger" :disabled="busy" @click="onRemoveSub(s.name)">{{ $t('calib.delete') }}</button>
              </td>
            </tr>
            <tr v-if="!area.subs.length">
              <td colspan="6" class="warn-row">{{ $t('calib.noSubWarning') }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 其他点位组 -->
      <h4 class="group-title">{{ $t('calib.otherGroup') }}</h4>
      <table>
        <thead>
          <tr>
            <th>{{ $t('calib.colName') }}</th><th>{{ $t('calib.colKey') }}</th>
            <th>X</th><th>Y</th><th>Z</th><th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="wp in otherWaypoints" :key="wp.name">
            <td>
              <span v-if="editingNote !== wp.name">{{ wp.note || '—' }}</span>
              <input v-else v-model="editingNoteValue" class="note-input" @keyup.enter="onSaveNote(wp.name)" />
            </td>
            <td class="mono dim">{{ wp.name }}</td>
            <template v-if="wp.x || wp.y || wp.z">
              <td class="mono">{{ fmt(wp.x) }}</td>
              <td class="mono">{{ fmt(wp.y) }}</td>
              <td class="mono">{{ fmt(wp.z) }}</td>
            </template>
            <td v-else colspan="3" class="dim">{{ $t('calib.unset') }}</td>
            <td class="actions">
              <button :disabled="busy" @click="onTogglePin(wp.name, wp.pinned)">{{ wp.pinned ? $t('calib.unpin') : $t('calib.pin') }}</button>
              <button :disabled="busy" @click="onGotoWp(wp.name)">{{ $t('calib.goto') }}</button>
              <button :disabled="busy" @click="onCaptureWp(wp.name)">{{ $t('calib.save') }}</button>
              <button v-if="editingNote !== wp.name" :disabled="busy" @click="startEditNote(wp.name, wp.note)">{{ $t('calib.rename') }}</button>
              <template v-else>
                <button class="primary" :disabled="busy" @click="onSaveNote(wp.name)">✓</button>
                <button :disabled="busy" @click="editingNote = null">✕</button>
              </template>
              <button v-if="wp.builtin" :disabled="busy" @click="onClearWp(wp.name)">{{ $t('calib.clear') }}</button>
              <button v-else class="danger" :disabled="busy" @click="onDeleteWp(wp.name)">{{ $t('calib.delete') }}</button>
            </td>
          </tr>
        </tbody>
      </table>
      <div class="row new-wp">
        <input v-model="newWpName" class="note-input" :placeholder="$t('calib.newWpName')" />
        <input v-model="newWpNote" class="note-input" :placeholder="$t('calib.newWpNote')" />
        <button :disabled="busy || !newWpName" @click="onCreateWp">{{ $t('calib.create') }}</button>
      </div>
    </div>

    <!-- ② 放置校正入口：操作位于独立页面 -->
    <div class="panel">
      <h3>{{ $t('placement.title') }}</h3>
      <div class="dim hint">{{ $t('placement.entryHint') }}</div>
      <div v-if="placementStatus" class="row">
        <span :class="placementStatus.uncalibrated_warning ? 'placement-warn' : 'placement-ok'">
          {{ placementStatus.uncalibrated_warning ? $t('placement.uncalibrated') : $t('placement.effectiveCount', { count: effectivePlacementSamples }) }}
        </span>
        <span class="mono">{{ $t('placement.sessionStage') }}: {{ placementStatus.session.stage }}</span>
      </div>
      <div class="row">
        <router-link class="placement-link" to="/placement-correction">{{ $t('placement.open') }}</router-link>
      </div>
    </div>

    <div v-if="message" class="toast" :class="{ error: messageIsError }">{{ message }}</div>
  </div>
</template>

<script>
import { api } from '../api.js'
import ArmMovePanel from '../components/ArmMovePanel.vue'

export default {
  name: 'CalibrationView',
  components: { ArmMovePanel },
  data() {
    return {
      // 点位管理
      zones: [],
      waypoints: {},
      // 任务二观测站位（issue #550）
      stations: { areas: [] },
      expandedAreas: {},
      homoStatus: {},
      placementStatus: null,
      editingNote: null,
      editingNoteValue: '',
      newWpName: '',
      newWpNote: '',
      busy: false,
      message: '',
      messageIsError: false,
    }
  },
  computed: {
    otherWaypoints() {
      const zoneKeys = new Set(this.zones.map((z) => z.key))
      // 子点位已在「任务二观测站位」分组展示，本组排除，避免重复
      const subNames = new Set((this.stations.areas || []).flatMap((a) => a.sub_stations.map((s) => s.name)))
      return Object.entries(this.waypoints)
        .filter(([name]) => !zoneKeys.has(name) && !subNames.has(name))
        .map(([name, wp]) => ({ name, ...wp }))
    },
    stationsView() {
      // 站位分组视图：子点位坐标从 waypoints 数据带出（stations 接口只给 taught/note/pinned）
      return (this.stations.areas || []).map((area) => ({
        ...area,
        subs: area.sub_stations.map((s) => {
          const wp = this.waypoints[s.name] || {}
          return { ...s, x: wp.x, y: wp.y, z: wp.z }
        }),
      }))
    },
    effectivePlacementSamples() {
      return (this.placementStatus?.samples || []).filter((sample) => sample.effective).length
    },
  },
  async mounted() {
    await Promise.all([
      this.loadZones(), this.loadWaypoints(), this.loadStations(), this.loadHomoStatus(), this.loadPlacementStatus(),
    ])
  },
  methods: {
    fmt(v) { return Number(v).toFixed(4) },
    async run(fn) {
      this.busy = true
      this.message = ''
      try {
        await fn()
      } catch (e) {
        this.notify(String(e.message || e), true)
      } finally {
        this.busy = false
      }
    },
    notify(msg, isError = false) {
      this.message = msg
      this.messageIsError = isError
      setTimeout(() => { this.message = '' }, 4000)
    },
    calibState(key) {
      const s = this.homoStatus[key]
      if (!s) return { calibrated: false, layer_count: 0, reprojection_error_px: null, error_excessive: false }
      // 有用途观察位（issue #159）：按用途文件夹分别汇报，校核页聚合展示
      if (s.purposes) {
        const scopes = Object.values(s.purposes)
        const errors = scopes.map((p) => p.reprojection_error_px).filter((e) => e !== null && e !== undefined)
        return {
          calibrated: !!s.calibrated,
          layer_count: scopes.reduce((n, p) => n + (p.layer_count || 0), 0),
          reprojection_error_px: errors.length ? Math.max(...errors) : null,
          error_excessive: scopes.some((p) => p.error_excessive),
        }
      }
      return s
    },
    goHomography(waypoint) {
      this.$router.push({ path: '/homography', query: { waypoint } })
    },

    // ─── 点位管理 ───
    async loadZones() {
      const res = await api.getZones()
      this.zones = res.zones || []
    },
    async loadWaypoints() {
      this.waypoints = await api.getWaypoints()
    },
    async loadStations() {
      try { this.stations = await api.getObservationStations() } catch { this.stations = { areas: [] } }
    },
    isAreaExpanded(key) {
      return this.expandedAreas[key] !== false
    },
    toggleArea(key) {
      this.expandedAreas[key] = !this.isAreaExpanded(key)
    },
    async onAddSub(area) {
      await this.run(async () => {
        await api.addSubStation(area)
        await this.loadWaypoints()
        await this.loadStations()
      })
    },
    async onRemoveSub(name) {
      if (!window.confirm(this.$t('calib.confirmDelete', { name }))) return
      await this.run(async () => {
        await api.removeSubStation(name)
        await this.loadWaypoints()
        await this.loadStations()
      })
    },
    async onClearWp(name) {
      if (!window.confirm(this.$t('calib.confirmClear', { name }))) return
      await this.run(async () => {
        await api.clearWaypoint(name)
        await this.loadWaypoints()
        await this.loadZones()
        await this.loadStations()
      })
    },
    async loadHomoStatus() {
      try { this.homoStatus = await api.homographyStatus() } catch { this.homoStatus = {} }
    },
    async loadPlacementStatus() {
      try { this.placementStatus = await api.placementCorrectionStatus() } catch { this.placementStatus = null }
    },
    async onGotoZone(key) {
      if (!window.confirm(this.$t('calib.confirmGoto'))) return
      await this.run(async () => { await api.gotoZone(key) })
    },
    async onSaveZone(key) {
      await this.run(async () => {
        const resp = await api.saveZone(key)
        if (resp.warning) this.notify(resp.warning, true)
        await this.loadZones()
        await this.loadWaypoints()
      })
    },
    async onGotoWp(name) {
      if (!window.confirm(this.$t('calib.confirmGoto'))) return
      await this.run(async () => { await api.gotoWaypoint(name) })
      await this.loadStations()
    },
    async onTogglePin(name, pinned) {
      await this.run(async () => {
        await api.pinWaypoint(name, !pinned)
        await this.loadWaypoints()
        await this.loadZones()
      })
    },
    async onCaptureWp(name) {
      await this.run(async () => {
        await api.captureWaypoint(name, '')
        await this.loadWaypoints()
        await this.loadZones()
        await this.loadStations()
      })
    },
    startEditNote(name, current) {
      this.editingNote = name
      this.editingNoteValue = current || ''
    },
    async onSaveNote(name) {
      await this.run(async () => {
        await api.updateWaypointNote(name, this.editingNoteValue)
        this.editingNote = null
        await this.loadWaypoints()
        await this.loadZones()
        await this.loadStations()
      })
    },
    async onCreateWp() {
      await this.run(async () => {
        await api.createWaypoint(this.newWpName, this.newWpNote)
        this.newWpName = ''
        this.newWpNote = ''
        await this.loadWaypoints()
      })
    },
    async onDeleteWp(name) {
      if (!window.confirm(this.$t('calib.confirmDelete', { name }))) return
      await this.run(async () => {
        await api.deleteWaypoint(name)
        await this.loadWaypoints()
      })
    },
  },
}
</script>

<style scoped>
.calib-page { max-width: 1000px; margin: 0 auto; }
h2 { font-size: 18px; margin-bottom: 12px; }
h3 { font-size: 14px; margin-bottom: 8px; }
.group-title { font-size: 13px; color: #6b7280; margin: 12px 0 4px; }
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 8px; }
th, td { padding: 4px 8px; border-bottom: 1px solid #eee; text-align: left; }
.mono { font-family: monospace; }
.dim { color: #9ca3af; font-size: 13px; }
.hint { margin-bottom: 8px; }
.row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 8px 0; }
.station-area { margin-top: 6px; }
.station-header { display: flex; align-items: center; gap: 8px; margin: 4px 0; }
.station-title { font-size: 13px; }
.expand-btn { padding: 2px 8px; font-size: 12px; }
.warn-row { color: #92400e; font-size: 13px; }
.actions button { margin-right: 6px; }
button { padding: 4px 12px; font-size: 13px; border: none; border-radius: 4px; background: #e5e7eb; cursor: pointer; }
button:hover { background: #d1d5db; }
button:disabled { opacity: .5; cursor: not-allowed; }
button.primary { background: #2563eb; color: #fff; }
button.primary:hover { background: #1d4ed8; }
button.danger { background: #fee2e2; color: #b91c1c; padding: 2px 8px; }
select { padding: 4px 8px; font-size: 13px; }
.note-input { padding: 3px 8px; font-size: 13px; border: 1px solid #d1d5db; border-radius: 4px; width: 140px; }
.new-wp { margin-top: 8px; }
.calib-link { color: #2563eb; cursor: pointer; font-size: 13px; text-decoration: none; }
.calib-link:hover { text-decoration: underline; }
.calib-link.bad { color: #b91c1c; }
.calib-link.warn { color: #d97706; }
.pending { display: flex; align-items: center; gap: 12px; margin-top: 8px; padding: 8px; background: #fef9c3; border-radius: 6px; }
.placement-link { display: inline-block; padding: 6px 12px; border-radius: 4px; background: #2563eb; color: #fff; text-decoration: none; }
.placement-ok { color: #166534; } .placement-warn { color: #92400e; }
.toast { position: fixed; bottom: 24px; right: 24px; padding: 10px 18px; border-radius: 6px; background: #dcfce7; color: #166534; box-shadow: 0 2px 8px rgba(0,0,0,.15); }
.toast.error { background: #fee2e2; color: #b91c1c; }
</style>
