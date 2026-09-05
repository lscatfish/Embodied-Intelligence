<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="calib-page">
    <h2>{{ $t('calib.title') }}</h2>

    <!-- 机械臂移动（精简模式，issue #107）：就地 jog + 拍照确认视野，免于切调试页 -->
    <!-- 机械臂移动（精简模式，issue #107）：就地 jog + 拍照确认视野，免于切调试页；
         module="debug" 挂统一运动控制（issue #667 期 4a：调试语义面板，4b/4c 换各自模块） -->
    <ArmMovePanel compact module="debug" />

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
            <th></th>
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

      <!-- 任务二观察点组（issue #1333 sites 口径）：主观察位 + 补充观察位，展开/收起为页面级简单实现 -->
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

    <!-- ③ 静态托盘构型档案建档（issue #1401：仅调试阶段，正式评审任务运行中拒绝） -->
    <div class="panel">
      <h3>{{ $t('trayProfile.title') }}</h3>
      <div class="dim hint">{{ $t('trayProfile.hint') }}</div>
      <div class="dim hint">{{ $t('trayProfile.flowHint') }}</div>

      <div v-if="trayProfile.profile" class="readout mono">
        <div>{{ $t('trayProfile.revision') }}: {{ trayProfile.profile.revision }}</div>
        <div>{{ $t('trayProfile.modelId') }}: {{ trayProfile.profile.model_id }}</div>
        <div>{{ $t('trayProfile.createdAt') }}: {{ trayProfile.profile.created_at }}</div>
        <div>{{ $t('trayProfile.evidence') }}: {{ trayProfile.profile.evidence_ids.length }}</div>
        <div>{{ $t('trayProfile.slotsTitle') }}: {{ trayProfile.profile.slots.map(s => s.slot_id).join(' · ') }}</div>
      </div>
      <p v-else class="hint">{{ $t('trayProfile.noProfile') }}</p>

      <template v-if="traySession.stage === 'idle'">
        <div class="row">
          <button class="primary" :disabled="busy" @click="onTrayStart">{{ $t('trayProfile.start') }}</button>
        </div>
      </template>
      <template v-else>
        <div class="row">
          <span>{{ $t('trayProfile.lastCapture') }}: {{ traySession.last_capture_waypoint || '—' }}</span>
          <span class="mono dim">{{ $t('trayProfile.evidenceCount', { count: traySession.evidence_ids.length }) }}</span>
        </div>
        <div class="row">
          <select v-model="trayCaptureWaypoint">
            <option v-for="wp in trayWaypoints" :key="wp" :value="wp">{{ wp }}</option>
          </select>
          <button :disabled="busy || !trayCaptureWaypoint || !trayWaypoints.length" @click="onTrayCapture">
            {{ $t('trayProfile.capture') }}
          </button>
        </div>
        <div v-if="!trayWaypoints.length" class="hint warn">{{ $t('trayProfile.waypointMissingHint') }}</div>
        <div class="readout">
          <div class="row">
            <span class="mono">{{ $t('trayProfile.captureProgress', { count: traySession.collected_slots.length }) }}</span>
          </div>
          <div class="row">
            <span v-for="slot in traySession.collected_slots" :key="slot.slot_id" class="mono tray-slot">
              {{ slot.slot_id }} (x={{ fmt(slot.x_m) }}, y={{ fmt(slot.y_m) }})
            </span>
          </div>
          <div v-if="traySession.missing_slots.length" class="dim">
            {{ $t('trayProfile.missingHint', { slots: traySession.missing_slots.join('、') }) }}
          </div>
        </div>
        <div class="row">
          <input v-model="trayModelId" class="note-input" :placeholder="$t('trayProfile.modelIdPlaceholder')" />
          <button class="primary" :disabled="busy || traySession.missing_slots.length > 0 || !trayModelId" @click="onTrayCommit">
            {{ $t('trayProfile.commit') }}
          </button>
          <button class="danger" :disabled="busy" @click="onTrayCancel">{{ $t('trayProfile.cancel') }}</button>
        </div>
        <p v-if="traySession.missing_slots.length > 0" class="hint">{{ $t('trayProfile.partialHint') }}</p>
      </template>
      <div v-if="trayFailure" class="notice warn">{{ trayFailure }}（{{ $t('trayProfile.archiveIntact') }}）</div>
    </div>

    <div v-if="message" class="toast" :class="{ error: messageIsError }">{{ message }}</div>
  </div>
</template>

<script>
import { api } from '../api.js'
import ArmMovePanel from '../components/ArmMovePanel.vue'
import { motionBusyMessage } from '../utils/motionErrors.js'

// 六色槽键（与后端 TRAY_PROFILE_SLOT_IDS 一致）：空态视图按后端契约补全缺失槽
const TRAY_PROFILE_SLOT_IDS = ['T_RED', 'T_ORANGE', 'T_YELLOW', 'T_GREEN', 'T_BLUE', 'T_PURPLE']

// 空建档会话视图（与后端 TrayProfileSessionView 字段一致）
function emptyTraySession() {
  return {
    stage: 'idle',
    collected_slots: [],
    missing_slots: [...TRAY_PROFILE_SLOT_IDS],
    evidence_ids: [],
    captured_waypoints: [],
    last_capture_waypoint: null,
  }
}

export default {
  name: 'CalibrationView',
  components: { ArmMovePanel },
  data() {
    return {
      // 点位管理
      zones: [],
      waypoints: {},
      // 任务二观察点（issue #1333 sites 口径，平铺站点列表）
      sites: { sites: [] },
      expandedAreas: {},
      placementStatus: null,
      // 静态托盘构型档案建档（issue #1401）
      trayProfile: { profile: null, session: emptyTraySession() },
      trayCaptureWaypoint: 'target_area_obs',
      trayModelId: '',
      trayFailure: '',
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
      // 子观察位已在「任务二观察点」分组展示，本组排除，避免重复
      const subNames = new Set((this.sites.sites || []).filter((s) => s.base_site_id).map((s) => s.waypoint))
      return Object.entries(this.waypoints)
        .filter(([name]) => !zoneKeys.has(name) && !subNames.has(name))
        .map(([name, wp]) => ({ name, ...wp }))
    },
    stationsView() {
      // 观察点分组视图：平铺站点按 base_site_id 归组到主观察位（source_main/target_main）；
      // 子位坐标从 waypoints 数据带出（sites 接口只给 taught/note/pinned）
      const all = this.sites.sites || []
      return all
        .filter((site) => !site.base_site_id && site.site_id.endsWith('_main'))
        .map((main) => ({
          key: main.site_id,
          label: main.label,
          main,
          subs: all
            .filter((site) => site.base_site_id === main.site_id)
            .map((s) => {
              const wp = this.waypoints[s.waypoint] || {}
              return { ...s, name: s.waypoint, x: wp.x, y: wp.y, z: wp.z }
            }),
        }))
    },
    effectivePlacementSamples() {
      return (this.placementStatus?.samples || []).filter((sample) => sample.effective).length
    },
    traySession() {
      return this.trayProfile.session || emptyTraySession()
    },
    // 采帧观察位候选：已示教点位（含任务二观察点），target_area_obs（托盘区主观察位）优先
    trayWaypoints() {
      const names = Object.keys(this.waypoints || {}).filter((name) => {
        const wp = this.waypoints[name]
        return wp && (wp.x || wp.y || wp.z)
      })
      return [...names.filter((n) => n === 'target_area_obs'), ...names.filter((n) => n !== 'target_area_obs')]
    },
  },
  watch: {
    // 无已示教候选（或选中项已不再可采帧）时清空 v-model，避免默认选中未示教点
    trayWaypoints(candidates) {
      if (!candidates.includes(this.trayCaptureWaypoint)) this.trayCaptureWaypoint = ''
    },
  },
  async mounted() {
    await Promise.all([
      this.loadZones(), this.loadWaypoints(), this.loadSites(), this.loadPlacementStatus(), this.loadTrayProfile(),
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

    // ─── 点位管理 ───
    async loadZones() {
      const res = await api.getZones()
      this.zones = res.zones || []
    },
    async loadWaypoints() {
      this.waypoints = await api.getWaypoints()
    },
    async loadSites() {
      try { this.sites = await api.getObservationSites() } catch { this.sites = { sites: [] } }
    },
    isAreaExpanded(key) {
      return this.expandedAreas[key] !== false
    },
    toggleArea(key) {
      this.expandedAreas[key] = !this.isAreaExpanded(key)
    },
    async onAddSub(siteId) {
      await this.run(async () => {
        await api.addSubSite(siteId)
        await this.loadWaypoints()
        await this.loadSites()
      })
    },
    async onRemoveSub(name) {
      if (!window.confirm(this.$t('calib.confirmDelete', { name }))) return
      await this.run(async () => {
        await api.removeSubSite(name)
        await this.loadWaypoints()
        await this.loadSites()
      })
    },
    async onClearWp(name) {
      if (!window.confirm(this.$t('calib.confirmClear', { name }))) return
      await this.run(async () => {
        await api.clearWaypoint(name)
        await this.loadWaypoints()
        await this.loadZones()
        await this.loadSites()
      })
    },
    async loadPlacementStatus() {
      try { this.placementStatus = await api.placementCorrectionStatus() } catch { this.placementStatus = null }
    },
    // 前往被统一运动控制闸拒（409，issue #1062）：渲染占用/未激活本地化提示
    async onGotoZone(key) {
      if (!window.confirm(this.$t('calib.confirmGoto'))) return
      await this.run(async () => {
        try { await api.gotoZone(key) }
        catch (e) { throw new Error(motionBusyMessage(e) || String(e.message || e)) }
      })
    },
    async onSaveZone(key) {
      await this.run(async () => {
        const resp = await api.saveZone(key)
        if (resp.warning) this.notify(resp.warning, true)
        await this.loadZones()
        await this.loadWaypoints()
        // 主观察位 taught 随点位落盘翻转（issue #1087）：保存后刷新观测站位，避免分组头部展示陈旧
        await this.loadSites()
      })
    },
    async onGotoWp(name) {
      if (!window.confirm(this.$t('calib.confirmGoto'))) return
      await this.run(async () => {
        try { await api.gotoWaypoint(name) }
        catch (e) { throw new Error(motionBusyMessage(e) || String(e.message || e)) }
      })
      await this.loadSites()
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
        await this.loadSites()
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
        await this.loadSites()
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

    // ─── 静态托盘构型档案建档（issue #1401） ───
    async loadTrayProfile() {
      try { this.trayProfile = await api.getTrayProfile() }
      catch (e) {
        // 失败回退空态并落控制台线索：面板提示「未建档」需区别于请求失败
        console.error('加载托盘档案失败', e)
        this.trayProfile = { profile: null, session: emptyTraySession() }
      }
    },
    async onTrayStart() {
      if (!window.confirm(this.$t('trayProfile.startConfirm'))) return
      await this.run(async () => {
        this.trayProfile = await api.trayProfileStart()
        this.trayFailure = ''
      })
    },
    async onTrayCapture() {
      await this.run(async () => {
        this.trayProfile = await api.trayProfileCapture(this.trayCaptureWaypoint)
        this.trayFailure = ''
      })
    },
    async onTrayCommit() {
      if (!window.confirm(this.$t('trayProfile.commitConfirm'))) return
      await this.run(async () => {
        try {
          this.trayProfile = await api.trayProfileCommit(this.trayModelId)
        } catch (e) {
          // 失败在面板内明确展示（含旧档案未受影响提示），不再叠加 toast
          this.trayFailure = String(e.message || e)
          return
        }
        this.trayFailure = ''
        this.trayModelId = ''
        this.notify(this.$t('trayProfile.commitSuccess', { revision: this.trayProfile.profile.revision }))
      })
    },
    async onTrayCancel() {
      if (!window.confirm(this.$t('trayProfile.cancelConfirm'))) return
      await this.run(async () => {
        this.trayProfile = await api.trayProfileCancel()
        this.trayFailure = ''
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
.pending { display: flex; align-items: center; gap: 12px; margin-top: 8px; padding: 8px; background: #fef9c3; border-radius: 6px; }
.placement-link { display: inline-block; padding: 6px 12px; border-radius: 4px; background: #2563eb; color: #fff; text-decoration: none; }
.placement-ok { color: #166534; } .placement-warn { color: #92400e; }
.readout { background: #eef2ff; padding: 8px 10px; border-radius: 6px; margin: 8px 0; }
.notice { padding: 8px 12px; border-radius: 6px; margin: 8px 0; font-size: 13px; }
.notice.warn { background: #fef3c7; color: #92400e; }
.hint.warn { color: #92400e; }
.tray-slot { color: #166534; }
.toast { position: fixed; bottom: 24px; right: 24px; padding: 10px 18px; border-radius: 6px; background: #dcfce7; color: #166534; box-shadow: 0 2px 8px rgba(0,0,0,.15); }
.toast.error { background: #fee2e2; color: #b91c1c; }
</style>
