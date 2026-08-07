<template>
  <div class="homo-page">
    <h2>{{ $t('homography.title') }}</h2>

    <!-- 机械臂移动（精简模式，issue #107）：就地 jog + 拍照确认视野，免于切调试页 -->
    <ArmMovePanel compact />

    <!-- 标定层管理 -->
    <div class="panel">
      <h3>{{ $t('homography.layersTitle') }}</h3>
      <div class="row">
        <span class="dim">{{ $t('homography.zone') }}:</span>
        <select v-model="homoTarget" @change="onTargetChange">
          <option v-for="t in targets" :key="t.key" :value="t.key">{{ t.label }}</option>
        </select>
      </div>
      <div v-for="g in layerGroups" :key="g.purpose || 'flat'" class="layer-group">
        <h4 v-if="g.purpose_label" class="group-title">{{ g.purpose_label }}</h4>
        <table v-if="g.layers.length">
          <thead>
            <tr>
              <th>{{ $t('homography.layerName') }}</th>
              <th>{{ $t('homography.layerAnchorZ') }}</th>
              <th>{{ $t('homography.layerError') }}</th>
              <th>{{ $t('homography.layerTime') }}</th>
              <th>{{ $t('homography.layerDefault') }}</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="l in g.layers" :key="l.layer" :class="{ 'error-row': l.error_excessive }">
              <td>{{ l.layer }}</td>
              <td class="mono">{{ (l.anchor_z * 1000).toFixed(0) }}mm</td>
              <td class="mono">
                {{ l.reprojection_error_px.toFixed(2) }}px
                <span v-if="l.error_excessive" class="warn-tag">{{ $t('homography.errorLargeTag') }}</span>
              </td>
              <td class="mono dim">{{ l.calibrated_at || '—' }}</td>
              <td>
                <span v-if="l.is_default" class="default-tag">✓ {{ $t('homography.isDefault') }}</span>
                <button v-else :disabled="busy" @click="onSetDefault(l, g.purpose)">{{ $t('homography.setDefault') }}</button>
              </td>
              <td>
                <button class="danger" :disabled="busy" @click="onDeleteLayer(l.layer, g.purpose)">{{ $t('homography.deleteLayer') }}</button>
              </td>
            </tr>
          </tbody>
        </table>
        <div v-else class="dim">{{ $t('homography.noLayers') }}</div>
      </div>
    </div>

    <!-- 标定采集 -->
    <div class="panel">
      <h3>{{ $t('homography.controlTitle') }}</h3>

      <!-- 未开始：建层表单 -->
      <template v-if="!homoActive">
        <div class="row">
          <span class="dim">{{ $t('homography.layerName') }}:</span>
          <input v-model="newLayerName" class="text-input" :placeholder="$t('homography.layerNamePlaceholder')" />
          <span class="dim">{{ $t('homography.color') }}:</span>
          <select v-model="homoColor">
            <option v-for="c in colors" :key="c.en" :value="c.en">{{ c.zh }}</option>
          </select>
          <span class="dim">{{ $t('homography.gridShape') }}:</span>
          <select v-model="gridShape">
            <option v-for="s in shapes" :key="s.name" :value="s.name">{{ s.label }}（{{ s.total_points }}{{ $t('homography.points') }}）</option>
          </select>
          <span class="dim">{{ $t('homography.gridStepMm') }}:</span>
          <input v-model.number="gridStepMm" type="number" class="num-input" min="10" max="200" step="5" />
        </div>
        <div class="row dim hint">{{ $t('homography.startHint') }}</div>
        <div class="row">
          <button class="primary" :disabled="busy || !newLayerName" @click="onHomoStart">
            {{ hasLayers ? $t('homography.startNew') : $t('homography.start') }}
          </button>
        </div>
      </template>

      <!-- 进行中：anchor → 自动扫点 → 复核 -->
      <div v-else class="homo-progress">
        <div class="row">
          <span>{{ $t('homography.progress') }}: {{ homoCollected }}/{{ totalPoints }}</span>
          <div class="progress-bar"><div class="progress-fill" :style="{ width: (homoCollected / totalPoints * 100) + '%' }"></div></div>
          <span class="dim mono">{{ sessionLayerName }}</span>
          <template v-if="sessionAnchor">
            <span class="dim">anchor Z:</span>
            <input v-model.number="anchorZMm" type="number" class="num-input" min="1" max="2000" :disabled="sweeping" />
            <span class="dim">mm</span>
          </template>
          <span class="phase-tag">{{ $t('homography.phase_' + phase) }}</span>
        </div>

        <!-- anchor 阶段：等待用户确认对齐（正常流程在 start 时弹窗一次到位，此处兜底会话恢复） -->
        <template v-if="phase === 'anchor'">
          <div class="pending"><span>{{ $t('homography.hintAnchor') }}</span></div>
          <div class="row">
            <button class="primary" :disabled="busy" @click="onAnchor">{{ $t('homography.anchorConfirm') }}</button>
            <button class="danger" :disabled="busy || cancelling" @click="onCancel">
              {{ cancelling ? $t('homography.cancelling') : $t('homography.cancel') }}
            </button>
          </div>
        </template>

        <!-- sweep / review 阶段 -->
        <template v-else>
          <div v-if="sweeping" class="pending">
            <span>{{ $t('homography.sweeping', { n: homoCollected, total: totalPoints }) }}</span>
            <span v-if="homoColorProfile" class="dim">{{ $t(homoColorProfile === 'calibrated' ? 'homography.profileCalibrated' : homoColorProfile === 'fallback' ? 'homography.profileFallback' : 'homography.profileDefault') }}</span>
          </div>
          <div v-else-if="phase === 'review'" class="pending"><span>{{ $t('homography.reviewHint') }}</span></div>
          <div class="row">
            <button v-if="phase === 'sweep'" class="primary" :disabled="busy || sweeping" @click="runSweepLoop">
              {{ $t('homography.sweepContinue') }}
            </button>
            <button v-if="phase === 'review'" :disabled="busy || sweeping || !hasSweepFailures" @click="onResweepFailed">
              {{ $t('homography.resweepFailed') }}
            </button>
            <button :disabled="busy || sweeping" @click="onHomoFinish">{{ $t('homography.finish') }}</button>
            <button class="danger" :disabled="busy || cancelling" @click="onCancel">
              {{ cancelling ? $t('homography.cancelling') : $t('homography.cancel') }}
            </button>
          </div>
          <div class="row">
            <span class="dim">{{ $t('homography.color') }}: {{ homoColor }}</span>
            <span class="dim">{{ $t('homography.gridShape') }}: {{ gridShapeLabel }}</span>
          </div>
        </template>
      </div>
    </div>

    <!-- 图像区 -->
    <div class="panel image-panel">
      <h3>{{ $t('homography.imageTitle') }}</h3>
      <div class="image-container" ref="imageContainer">
        <template v-if="currentImageFilename">
          <img
            ref="imgEl"
            :src="imageUrl"
            @load="onImageLoad"
            class="capture-img"
          />
          <canvas ref="canvasEl" class="overlay-canvas"></canvas>
        </template>
        <div v-else class="image-placeholder">{{ $t('homography.noImage') }}</div>
      </div>
      <div v-if="currentDetection" class="detection-info">
        <span class="dim">{{ $t('homography.pixelCoord') }}:</span>
        <span class="mono">({{ currentDetection.center_u.toFixed(1) }}, {{ currentDetection.center_v.toFixed(1) }})</span>
        <span class="dim">{{ $t('homography.area') }}:</span>
        <span class="mono">{{ currentDetection.area.toFixed(0) }}px²</span>
        <span class="dim">{{ $t('homography.angle') }}:</span>
        <span class="mono">{{ currentDetection.angle_deg.toFixed(1) }}°</span>
        <span class="dim">{{ $t('homography.color') }}:</span>
        <span class="mono">{{ currentDetection.color }}</span>
      </div>
    </div>

    <!-- 采集点复核表格（点击行预览该点图像与识别框） -->
    <div v-if="history.length && homoActive" class="panel">
      <h3>{{ $t('homography.historyTitle') }}</h3>
      <table>
        <thead>
          <tr>
            <th>#</th>
            <th>{{ $t('homography.pixelCoord') }}</th>
            <th>{{ $t('homography.worldCoord') }} (mm)</th>
            <th>{{ $t('homography.status') }}</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="(h, i) in history"
            :key="i"
            :class="{ skipped: h.status === 'skipped', clickable: !!h.image_filename }"
            @click="onPreview(i)"
          >
            <td>{{ i + 1 }}</td>
            <td class="mono" v-if="h.pixel_xy">({{ h.pixel_xy[0].toFixed(1) }}, {{ h.pixel_xy[1].toFixed(1) }})</td>
            <td class="mono dim" v-else>—</td>
            <td class="mono" v-if="h.world_xy">({{ h.world_xy[0].toFixed(1) }}, {{ h.world_xy[1].toFixed(1) }})</td>
            <td class="mono dim" v-else>—</td>
            <td>
              <span v-if="h.status === 'confirmed'">✅ {{ $t('homography.confirmed') }}</span>
              <span v-else-if="h.status === 'skipped'">⏭ {{ h.fail_reason || $t('homography.skipped') }}</span>
              <span v-else class="dim">⏳ {{ $t('homography.pending') }}</span>
            </td>
            <td>
              <button
                v-if="h.status === 'confirmed' && phase === 'review'"
                class="danger"
                :disabled="busy || sweeping"
                @click.stop="onExclude(i)"
              >{{ $t('homography.exclude') }}</button>
              <button
                v-if="h.status === 'skipped' && phase === 'review'"
                :disabled="busy || sweeping"
                @click.stop="onResweep(i)"
              >{{ $t('homography.resweep') }}</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 重投影误差 -->
    <div v-if="finishResult" class="panel">
      <h3>{{ $t('homography.errorTitle') }}</h3>
      <div class="row">
        <span>{{ $t('homography.avgError') }}:</span>
        <span class="mono" :class="{ 'error-warn': finishResult.error_excessive }">
          {{ finishResult.reprojection_error_px.toFixed(3) }}px
        </span>
        <span class="dim">({{ finishResult.point_count }} {{ $t('homography.points') }})</span>
      </div>
      <div v-if="finishResult.error_excessive" class="error-alert">
        ⚠️ {{ $t('homography.errorWarning') }}
      </div>
      <!-- 质量门警告（issue #190）：疑似观察位 anchor / confirmed 覆盖率偏低，不阻断但须提示复核 -->
      <div v-if="finishResult.warnings && finishResult.warnings.length" class="error-alert">
        <div v-for="(w, i) in finishResult.warnings" :key="i">⚠️ {{ w }}</div>
      </div>
    </div>

    <div v-if="message" class="toast" :class="{ error: messageIsError }">{{ message }}</div>
  </div>
</template>

<script>
import { api } from '../api.js'
import ArmMovePanel from '../components/ArmMovePanel.vue'

const COLORS = [
  { zh: '红', en: 'RED', hex: '#ef4444' },
  { zh: '橙', en: 'ORANGE', hex: '#f97316' },
  { zh: '黄', en: 'YELLOW', hex: '#eab308' },
  { zh: '绿', en: 'GREEN', hex: '#22c55e' },
  { zh: '蓝', en: 'BLUE', hex: '#3b82f6' },
  { zh: '紫', en: 'PURPLE', hex: '#a855f7' },
]

const COLOR_HEX = {
  RED: '#ef4444',
  ORANGE: '#f97316',
  YELLOW: '#eab308',
  GREEN: '#22c55e',
  BLUE: '#3b82f6',
  PURPLE: '#a855f7',
}

function emptyRecords(n) {
  return Array.from({ length: n }, () => ({
    pixel_xy: null,
    world_xy: null,
    status: 'pending',
    image_filename: null,
    detection: null,
    fail_reason: null,
    excluded: false,
  }))
}

export default {
  name: 'HomographyView',
  components: { ArmMovePanel },
  data() {
    return {
      colors: COLORS,
      targets: [],  // 建层标定目标（issue #159）：标准层入口（无用途观察位）+ 用途层入口，后端下发
      homoTarget: 'source_area_obs',  // 选中的标定目标 key（"{waypoint}" 或 "{waypoint}:{purpose}"）
      homoWaypoint: 'source_area_obs',  // 由 homoTarget 同步（层列表/标定 API 用）
      homoPurpose: null,  // 由 homoTarget 同步（start 时随参数上送）
      layerGroups: [],  // 层列表分组（issue #159）：[{purpose, purpose_label, default_layer, layers}]
      // 建层表单
      newLayerName: 'default',
      homoColor: 'RED',
      gridStepMm: 40,
      gridShape: 'grid3x3',  // 网格形状（issue #128）：注册名，选项由后端 /shapes 下发
      shapes: [],
      // 会话（anchor → sweep → review，issue #125 自动扫点流程）
      homoActive: false,
      phase: '',
      sessionLayerName: '',
      sessionAnchor: null,  // {x, y, z}：anchor 时刻法兰位姿，xy=物块世界坐标，z=anchor_z
      anchorZMm: null,      // 层高度（mm，可编辑，finish 时提交覆盖）
      totalPoints: 9,
      homoCollected: 0,
      homoColorProfile: '',  // 最近一次扫点的档案状态："calibrated" | "default" | "fallback"（issue #129 两级降级兜底命中）
      sweeping: false,       // 自动扫点循环进行中
      cancelRequested: false, // 协作式取消：在途单点完成后不再发下一次 sweep
      // 图像与检测
      currentImageFilename: '',
      currentDetection: null,
      imageTimestamp: 0,
      // 历史与结果
      history: [],
      finishResult: null,
      // UI
      busy: false,
      cancelling: false,
      message: '',
      messageIsError: false,
    }
  },
  computed: {
    imageUrl() {
      if (!this.currentImageFilename) return ''
      return `/api/images/${this.currentImageFilename}?t=${this.imageTimestamp}`
    },
    hasSweepFailures() {
      // 检测失败的点（不含人工剔除）可一键重扫
      return this.history.some((h) => h.status === 'skipped' && !h.excluded)
    },
    hasLayers() {
      return this.layerGroups.some((g) => g.layers.length)
    },
    gridShapeLabel() {
      const s = this.shapes.find((x) => x.name === this.gridShape)
      return s ? s.label : this.gridShape
    },
  },
  async mounted() {
    // 支持 ?waypoint= 预选中（校核页"未标定"引导跳转带参）
    const q = this.$route.query.waypoint
    if (q) this.homoTarget = q
    await Promise.all([this.loadTargets()])
    this.syncTarget()
    await this.loadLayers()
    await this.loadShapes()
    await this.restoreSession()
  },
  methods: {
    async loadShapes() {
      try {
        const res = await api.homographyShapes()
        this.shapes = res.shapes || []
      } catch { this.shapes = [] }
      // 端点不可用（旧后端）时保底默认九宫格，表单仍可用
      if (!this.shapes.length) this.shapes = [{ name: 'grid3x3', label: '九点', total_points: 9 }]
    },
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
    async loadTargets() {
      try {
        const res = await api.homographyTargets()
        this.targets = res.targets || []
      } catch { this.targets = [] }
      // 端点不可用（旧后端）时保底三个入口，表单仍可用
      if (!this.targets.length) {
        this.targets = [
          { key: 'source_area_obs', waypoint: 'source_area_obs', purpose: null, label: '源区标定' },
          { key: 'target_area_obs:tray_floor', waypoint: 'target_area_obs', purpose: 'tray_floor', label: '目标区域标定·托盘底板层' },
          { key: 'target_area_obs:tray_block_top', waypoint: 'target_area_obs', purpose: 'tray_block_top', label: '目标区域标定·槽内物块层' },
        ]
      }
      // ?waypoint= 预选中兼容：query 给的是裸观察位时，落到该观察位的第一个入口
      // （issue #159 后有用途观察位不再有标准层入口，"target_area_obs" 匹配不到任何 key）
      const q = this.$route.query.waypoint
      if (q && !this.targets.some((t) => t.key === q)) {
        const byWaypoint = this.targets.find((t) => t.waypoint === q)
        if (byWaypoint) this.homoTarget = byWaypoint.key
      }
    },
    syncTarget() {
      // homoTarget → homoWaypoint/homoPurpose 同步（层列表与 start 参数的数据源）
      const t = this.targets.find((x) => x.key === this.homoTarget)
      if (!t) return
      this.homoWaypoint = t.waypoint
      this.homoPurpose = t.purpose
    },
    async loadLayers() {
      try {
        const res = await api.homographyLayers(this.homoWaypoint)
        this.layerGroups = res.groups || []
      } catch { this.layerGroups = [] }
    },
    onTargetChange() {
      this.syncTarget()
      this.loadLayers()
    },

    // ─── 会话恢复 ───
    async restoreSession() {
      try {
        const s = await api.homographySession()
        if (!s.active) return
        this.homoActive = true
        this.homoWaypoint = s.waypoint
        this.homoPurpose = s.purpose || null
        // 下拉回显：用途会话选 "{waypoint}:{purpose}" 入口，无该入口时回退标准入口
        const purposeKey = s.purpose ? `${s.waypoint}:${s.purpose}` : s.waypoint
        this.homoTarget = this.targets.some((t) => t.key === purposeKey) ? purposeKey : s.waypoint
        this.sessionLayerName = s.layer_name
        this.homoColor = s.color || 'RED'
        this.gridStepMm = s.grid_step_mm || 40
        this.gridShape = s.shape || 'grid3x3'
        this.phase = s.phase
        this.sessionAnchor = s.anchor
        this.anchorZMm = s.anchor ? Math.round(s.anchor.z * 1000) : null
        this.totalPoints = s.total_points || 9
        this.homoCollected = s.point_index
        this.history = s.records.map((r) => ({
          pixel_xy: r.pixel_xy,
          world_xy: r.world_xy,
          status: r.status,
          image_filename: r.image_filename,
          detection: r.detection,
          fail_reason: r.fail_reason,
          excluded: !!r.excluded,
        }))
        // 恢复后停在原阶段由用户继续（不自动驱动机械臂）
        await this.loadLayers()
      } catch { /* 无会话或后端不支持——按未开始处理 */ }
    },

    // ─── 层管理 ───
    async onSetDefault(item, purpose) {
      const layer = item.layer
      const force = Boolean(item.error_excessive)
      if (force && !window.confirm(this.$t('homography.confirmForceDefault', { layer }))) return
      await this.run(async () => {
        await api.homographySetDefault(this.homoWaypoint, layer, purpose, force)
        this.notify(this.$t('homography.defaultSet', { layer }))
        await this.loadLayers()
      })
    },
    async onDeleteLayer(layer, purpose) {
      if (!window.confirm(this.$t('homography.confirmDeleteLayer', { layer }))) return
      await this.run(async () => {
        await api.homographyDeleteLayer(this.homoWaypoint, layer, purpose)
        this.notify(this.$t('homography.deleted'))
        await this.loadLayers()
      })
    },

    // ─── 标定操作 ───
    async onHomoStart() {
      // 开始前用户已用示教器把吸盘对准物块顶面中心（anchor 预备位）
      if (!window.confirm(this.$t('homography.anchorPreconfirm'))) return
      this.cancelRequested = false
      try {
        this.busy = true
        this.message = ''
        var startRes = await api.homographyStart({
          waypoint: this.homoWaypoint,
          layerName: this.newLayerName,
          color: this.homoColor,
          gridStepMm: this.gridStepMm,
          shape: this.gridShape,
          purpose: this.homoPurpose,
        })
      } catch (e) {
        if (e.status === 409 && e.detail && e.detail.session) {
          const s = e.detail.session
          const ok = window.confirm(
            this.$t('homography.conflictConfirm', { n: s.point_index, waypoint: s.waypoint, layer: s.layer_name })
          )
          if (!ok) { this.busy = false; return }
          startRes = await api.homographyStart({
            waypoint: this.homoWaypoint,
            layerName: this.newLayerName,
            color: this.homoColor,
            gridStepMm: this.gridStepMm,
            shape: this.gridShape,
            force: true,
            purpose: this.homoPurpose,
          })
        } else {
          this.notify(String(e.message || e), true)
          this.busy = false
          return
        }
      } finally {
        this.busy = false
      }
      this.homoActive = true
      this.phase = 'anchor'
      this.sessionLayerName = this.newLayerName
      this.sessionAnchor = null
      this.anchorZMm = null
      this.totalPoints = (startRes && startRes.total_points) || 9
      this.homoCollected = 0
      this.homoColorProfile = ''
      this.currentImageFilename = ''
      this.currentDetection = null
      this.history = emptyRecords(this.totalPoints)
      this.finishResult = null
      // start 已在弹窗中确认过对齐，直接 anchor（记录物块位置并自动回观察位扫点）
      await this.onAnchor()
    },
    async onAnchor() {
      try {
        this.busy = true
        this.message = ''
        const res = await api.homographyAnchor()
        this.sessionAnchor = res.anchor
        this.anchorZMm = Math.round(res.anchor.z * 1000)
        this.phase = res.phase
        this.notify(this.$t('homography.anchorDone', {
          x: (res.anchor.x * 1000).toFixed(0),
          y: (res.anchor.y * 1000).toFixed(0),
        }))
      } catch (e) {
        this.notify(String(e.message || e), true)
        this.busy = false
        return
      } finally {
        this.busy = false
      }
      if (!this.cancelRequested) await this.runSweepLoop()
    },
    async runSweepLoop() {
      // 全自动扫点：逐点调 sweep（臂移动+拍照+检测在后端串行完成）；
      // 系统级错误（CAPTURE 失败等）中断循环，可从「继续扫点」断点恢复
      this.sweeping = true
      try {
        while (this.phase === 'sweep' && !this.cancelRequested) {
          const res = await api.homographySweep()
          this.applySweepResult(res)
        }
      } catch (e) {
        this.notify(this.$t('homography.sweepInterrupted', { msg: String(e.message || e) }), true)
      } finally {
        this.sweeping = false
      }
    },
    applySweepResult(res) {
      const slot = this.history[res.index]
      if (slot) {
        slot.status = res.status
        slot.pixel_xy = res.pixel_xy
        slot.world_xy = res.world_xy
        slot.image_filename = res.image_filename
        slot.detection = res.detection
        slot.fail_reason = res.fail_reason
        slot.excluded = false  // 重扫复位人工剔除标记（与后端一致）
      }
      this.homoCollected = res.collected
      this.homoColorProfile = res.color_profile || ''
      this.phase = res.phase
      // 兜底命中（issue #129）：档案失效/采错颜色时明确提醒，不掩盖档案仍不可信的事实
      if (res.color_profile === 'fallback') {
        this.notify(this.$t('homography.fallbackHint', { waypoint: this.homoWaypoint, color: this.homoColor }), true)
      }
      // 实时展示当前点图像与识别框（用户盯着确认识别是否正确）
      if (res.image_filename) {
        this.currentImageFilename = res.image_filename
        this.currentDetection = res.detection || null
        this.imageTimestamp = Date.now()
      }
    },
    async onResweep(i) {
      await this.run(async () => {
        const res = await api.homographySweep(i)
        this.applySweepResult(res)
      })
    },
    async onResweepFailed() {
      this.sweeping = true
      try {
        for (let i = 0; i < this.history.length && !this.cancelRequested; i++) {
          const h = this.history[i]
          if (h.status === 'skipped' && !h.excluded) {
            const res = await api.homographySweep(i)
            this.applySweepResult(res)
          }
        }
      } catch (e) {
        this.notify(String(e.message || e), true)
      } finally {
        this.sweeping = false
      }
    },
    async onExclude(i) {
      await this.run(async () => {
        await api.homographyExclude(i)
        const slot = this.history[i]
        if (slot) {
          slot.status = 'skipped'
          slot.fail_reason = this.$t('homography.excludedReason')
          slot.excluded = true
        }
        this.notify(this.$t('homography.excluded'))
      })
    },
    onPreview(i) {
      const h = this.history[i]
      if (!h || !h.image_filename) return
      this.currentImageFilename = h.image_filename
      this.currentDetection = h.detection || null
      this.imageTimestamp = Date.now()
    },
    async onHomoFinish() {
      await this.run(async () => {
        const res = await api.homographyFinish(this.anchorZMm != null ? this.anchorZMm / 1000 : null)
        if (!res.ok) throw new Error(res.detail || '标定失败')
        this.homoActive = false
        this.finishResult = res
        if (res.warnings && res.warnings.length) {
          // 质量门警告（issue #190）：疑似观察位 anchor / 覆盖率偏低，提示复核
          this.notify(res.warnings[0], true)
        } else if (res.error_excessive) {
          this.notify(this.$t('homography.errorLarge', { error: res.reprojection_error_px }), true)
        } else {
          this.notify(this.$t('homography.done', { error: res.reprojection_error_px }))
        }
        await this.loadLayers()
      })
    },
    async onCancel() {
      if (!window.confirm(this.$t('homography.cancelConfirm'))) return
      this.cancelRequested = true
      this.cancelling = true
      try {
        await api.homographyCancel()
        this.homoActive = false
        this.phase = ''
        this.notify(this.$t('homography.cancelled'))
      } catch (e) {
        this.cancelRequested = false
        this.notify(String(e.message || e), true)
      } finally {
        this.cancelling = false
      }
    },
    onImageLoad() {
      this.$nextTick(() => { this.drawOverlay() })
    },
    drawOverlay() {
      const img = this.$refs.imgEl
      const canvas = this.$refs.canvasEl
      if (!img || !canvas || !this.currentDetection) return

      const rect = img.getBoundingClientRect()
      canvas.width = rect.width
      canvas.height = rect.height
      canvas.style.width = rect.width + 'px'
      canvas.style.height = rect.height + 'px'

      const ctx = canvas.getContext('2d')
      ctx.clearRect(0, 0, canvas.width, canvas.height)

      const scaleX = rect.width / img.naturalWidth
      const scaleY = rect.height / img.naturalHeight
      const det = this.currentDetection
      const color = COLOR_HEX[det.color] || '#ff0000'

      const corners = det.corners_px
      if (corners && corners.length === 4) {
        ctx.beginPath()
        ctx.moveTo(corners[0][0] * scaleX, corners[0][1] * scaleY)
        for (let i = 1; i < 4; i++) {
          ctx.lineTo(corners[i][0] * scaleX, corners[i][1] * scaleY)
        }
        ctx.closePath()
        ctx.strokeStyle = color
        ctx.lineWidth = 2
        ctx.stroke()
        ctx.fillStyle = color + '33'
        ctx.fill()
      }

      const cx = det.center_u * scaleX
      const cy = det.center_v * scaleY
      const crossSize = 12
      ctx.strokeStyle = '#ffffff'
      ctx.lineWidth = 3
      ctx.beginPath()
      ctx.moveTo(cx - crossSize, cy)
      ctx.lineTo(cx + crossSize, cy)
      ctx.moveTo(cx, cy - crossSize)
      ctx.lineTo(cx, cy + crossSize)
      ctx.stroke()
      ctx.strokeStyle = '#000000'
      ctx.lineWidth = 1
      ctx.beginPath()
      ctx.moveTo(cx - crossSize, cy)
      ctx.lineTo(cx + crossSize, cy)
      ctx.moveTo(cx, cy - crossSize)
      ctx.lineTo(cx, cy + crossSize)
      ctx.stroke()

      const label = `${det.color} (${det.center_u.toFixed(0)}, ${det.center_v.toFixed(0)})`
      ctx.font = '14px monospace'
      const textWidth = ctx.measureText(label).width
      const labelX = Math.min(cx + 15, canvas.width - textWidth - 10)
      const labelY = Math.max(cy - 15, 20)
      ctx.fillStyle = 'rgba(0,0,0,0.7)'
      ctx.fillRect(labelX - 4, labelY - 14, textWidth + 8, 20)
      ctx.fillStyle = color
      ctx.fillText(label, labelX, labelY)
    },
  },
}
</script>

<style scoped>
.homo-page { max-width: 1000px; margin: 0 auto; }
h2 { font-size: 18px; margin-bottom: 12px; }
h3 { font-size: 14px; margin-bottom: 8px; }
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 8px; }
th, td { padding: 4px 8px; border-bottom: 1px solid #eee; text-align: left; }
.mono { font-family: monospace; }
.dim { color: #9ca3af; font-size: 13px; }
.hint { margin: 2px 0 6px; }
.row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 8px 0; }
button { padding: 4px 12px; font-size: 13px; border: none; border-radius: 4px; background: #e5e7eb; cursor: pointer; }
button:hover { background: #d1d5db; }
button:disabled { opacity: .5; cursor: not-allowed; }
button.primary { background: #2563eb; color: #fff; }
button.primary:hover { background: #1d4ed8; }
button.danger { background: #fee2e2; color: #b91c1c; padding: 2px 8px; }
select { padding: 4px 8px; font-size: 13px; }
.text-input { padding: 4px 8px; font-size: 13px; border: 1px solid #d1d5db; border-radius: 4px; width: 140px; }
.num-input { padding: 4px 8px; font-size: 13px; border: 1px solid #d1d5db; border-radius: 4px; width: 90px; }
.pending { display: flex; align-items: center; gap: 12px; margin-top: 8px; padding: 8px; background: #fef9c3; border-radius: 6px; }
.toast { position: fixed; bottom: 24px; right: 24px; padding: 10px 18px; border-radius: 6px; background: #dcfce7; color: #166534; box-shadow: 0 2px 8px rgba(0,0,0,.15); }
.toast.error { background: #fee2e2; color: #b91c1c; }
.homo-progress { margin-top: 12px; padding: 12px; background: #f0f9ff; border-radius: 6px; }
.progress-bar { flex: 1; height: 8px; background: #e5e7eb; border-radius: 4px; overflow: hidden; }
.progress-fill { height: 100%; background: #2563eb; transition: width 0.3s; }
.default-tag { color: #166534; font-size: 12px; }
.warn-tag { color: #b91c1c; font-size: 12px; margin-left: 4px; }
.layer-group { margin-top: 8px; }
.group-title { font-size: 13px; margin: 10px 0 2px; color: #374151; }
.phase-tag { padding: 2px 8px; background: #dbeafe; color: #1e40af; border-radius: 10px; font-size: 12px; }
tr.error-row { background: #fef2f2; }
tr.error-row td { color: #991b1b; }

/* 图像区 */
.image-container {
  position: relative;
  display: inline-block;
  max-width: 100%;
  min-height: 200px;
  background: #f9fafb;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  overflow: hidden;
}
.capture-img {
  display: block;
  max-width: 100%;
  height: auto;
}
.overlay-canvas {
  position: absolute;
  top: 0;
  left: 0;
  pointer-events: none;
}
.image-placeholder {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 200px;
  color: #9ca3af;
  font-size: 14px;
}
.detection-info {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-top: 8px;
  padding: 8px;
  background: #f8fafc;
  border-radius: 4px;
  font-size: 13px;
}
tr.skipped { opacity: 0.5; }
tr.clickable { cursor: pointer; }
tr.clickable:hover { background: #f0f9ff; }
.error-warn { color: #b91c1c; font-weight: 600; }
.error-alert {
  margin-top: 8px;
  padding: 8px 12px;
  background: #fef2f2;
  color: #b91c1c;
  border-radius: 6px;
  font-size: 13px;
}
</style>
