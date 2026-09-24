<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="cc-page">
    <h2>{{ $t('colorCalib.title') }}</h2>

    <!-- 机械臂移动（精简模式，issue #107）：就地 jog + 拍照确认视野，免于切调试页 -->
    <!-- 机械臂移动（精简模式，issue #107）：就地 jog + 拍照确认视野，免于切调试页；
         module="debug" 挂统一运动控制（issue #667 期 4a：调试语义面板，4b/4c 换各自模块） -->
    <ArmMovePanel compact module="debug" />

    <!-- 控制区 -->
    <div class="panel">
      <div class="row">
        <span class="dim">{{ $t('colorCalib.zone') }}:</span>
        <select v-model="waypoint" @change="onWaypointChange">
          <option v-for="z in zones" :key="z.key" :value="z.key">{{ z.label }}</option>
        </select>
        <span class="badge" :class="profileState === 'calibrated' ? 'ok' : 'warn'">
          {{ profileState === 'calibrated' ? $t('colorCalib.profileCalibrated') : $t('colorCalib.profileDefault') }}
        </span>
      </div>
      <div class="row">
        <button class="primary" :disabled="busy || !waypoint" @click="onCapture">{{ $t('colorCalib.capture') }}</button>
        <button :disabled="busy || !imageFilename" @click="onToggleManual">
          {{ manualMode ? $t('colorCalib.autoMode') : $t('colorCalib.manualMode') }}
        </button>
        <span class="dim hint">{{ manualMode ? $t('colorCalib.manualHint') : $t('colorCalib.autoHint') }}</span>
      </div>
      <div v-if="selection || quad" class="row assign-row">
        <span>{{ selectionLabel }} → {{ $t('colorCalib.assignColorHint') }}</span>
        <button
          v-for="c in colors" :key="c.en"
          class="color-btn" :style="{ background: c.display_hex }"
          :disabled="busy"
          @click="onAssignColor(c.en)"
        >{{ c.zh }}</button>
        <button :disabled="busy" @click="clearSelection">✕</button>
      </div>
      <div v-if="catalogError" class="row catalog-error">{{ $t('colorCalib.catalogError') }}</div>
      <div v-else-if="catalogLoading" class="row dim">{{ $t('colorCalib.catalogLoading') }}</div>
    </div>

    <!-- 成像基准（#1926 需求 A）：现场一次性标定并锁定，全机位共用，免于逐帧跟白平衡较劲 -->
    <div v-if="basisAvailable" class="panel basis-panel">
      <div class="row">
        <span class="dim">{{ $t('colorCalib.basisTitle') }}:</span>
        <span class="badge" :class="basisMode === 'locked' ? 'ok' : 'warn'">
          {{ basisMode === 'locked' ? $t('colorCalib.basisLocked', basisLabel) : $t('colorCalib.basisAuto') }}
        </span>
      </div>
      <div class="row">
        <button class="primary" :disabled="busy" @click="onCalibrateBasis">{{ $t('colorCalib.basisCalibrate') }}</button>
        <button :disabled="busy || basisMode !== 'locked'" @click="onClearBasis">{{ $t('colorCalib.basisClear') }}</button>
        <span class="dim hint">{{ $t('colorCalib.basisHint') }}</span>
      </div>
    </div>

    <!-- 图像区 -->
    <div class="panel image-panel">
      <h3>{{ $t('colorCalib.imageTitle') }}</h3>
      <div class="image-container">
        <template v-if="imageFilename">
          <img ref="imgEl" :src="imageUrl" @load="onImageLoad" class="capture-img" />
          <canvas
            ref="canvasEl" class="overlay-canvas"
            @mousedown="onMouseDown" @mousemove="onMouseMove" @mouseup="onMouseUp" @mouseleave="onMouseUp" @click="onCanvasClick"
          ></canvas>
        </template>
        <div v-else class="image-placeholder">{{ $t('colorCalib.noImage') }}</div>
      </div>
      <div v-if="imageFilename && !candidates.length && !manualMode" class="dim">{{ $t('colorCalib.noCandidates') }}</div>
    </div>

    <!-- 样本管理 -->
    <div class="panel">
      <h3>{{ $t('colorCalib.samplesTitle') }}</h3>
      <table v-if="hasAnySample">
        <thead>
          <tr><th>{{ $t('homography.color') }}</th><th>#</th><th>{{ $t('colorCalib.area') }}</th><th>HSV</th><th></th></tr>
        </thead>
        <tbody>
          <template v-for="c in colors" :key="c.en">
            <tr v-for="(s, i) in samplesOf(c.en)" :key="c.en + i" :class="{ 'flag-row': s.flags && s.flags.length }">
              <td><span class="color-dot" :style="{ background: c.display_hex }"></span>{{ c.zh }}</td>
              <td class="mono">{{ i + 1 }}</td>
              <td class="mono">{{ s.area.toFixed(0) }}px²</td>
              <td class="mono dim">
                {{ hsvSummary(s) }}
                <span v-if="s.flags && s.flags.includes('low_saturation')" class="flag-tag">{{ $t('colorCalib.flagLowSat') }}</span>
              </td>
              <td><button class="danger" :disabled="busy" @click="onDeleteSample(c.en, i)">{{ $t('colorCalib.deleteSample') }}</button></td>
            </tr>
          </template>
        </tbody>
      </table>
      <div v-else class="dim">{{ $t('colorCalib.noSamples') }}</div>
    </div>

    <div v-if="message" class="toast" :class="{ error: messageKind === 'error', warning: messageKind === 'warning' }">{{ message }}</div>
  </div>
</template>

<script>
import { api } from '../api.js'
import ArmMovePanel from '../components/ArmMovePanel.vue'
import { drawDetectionPolygon, drawOutlinedLabel } from '../utils/canvasOverlay.js'
import { colorCatalogState, displayHexByEn, loadColorCatalog } from '../stores/colorCatalog.js'

export default {
  name: 'ColorCalibView',
  components: { ArmMovePanel },
  data() {
    return {
      colors: [], // 九色目录（#1812）：来自 catalog store，不复制业务色表
      zones: [],
      waypoint: 'source_area_obs',
      busy: false,
      message: '',
      messageKind: 'info', // info | warning | error
      imageFilename: '',
      candidates: [],
      profileState: 'default',
      profile: null, // GET profile 响应（colors.{EN}.samples）
      manualMode: false,
      selection: null, // { kind: 'candidate', index }（自动框选点选）
      // 手动斜框：可编辑四边形（4 个角手柄可拖，框内按住整体平移，点空白重放）
      quad: null, // [[x,y]×4]（像素坐标系），非 null 即当前手动选区
      activeHandle: null, // 正在拖动的角索引 0-3
      grabOffset: null, // 整体平移时的抓取点
      basisAvailable: false, // 当前采图后端是否支持成像基准标定（仅 MVS 直连）
      basisMode: 'auto', // auto（相机自动档 + 每拍先收敛）| locked（已标定锁定）
      basis: null, // GET 响应里的 basis
    }
  },
  computed: {
    catalogState() {
      return colorCatalogState()
    },
    catalogLoading() {
      return this.catalogState.loading
    },
    catalogError() {
      return this.catalogState.error !== null
    },
    imageUrl() {
      return this.imageFilename ? `/api/images/${this.imageFilename}` : ''
    },
    hasAnySample() {
      if (!this.profile) return false
      return Object.values(this.profile.colors || {}).some((c) => c.count > 0)
    },
    basisLabel() {
      const b = this.basis || {}
      const wb = b.white_balance || {}
      return {
        exposure: Math.round(b.exposure_us || 0),
        gain: Number(b.gain_db || 0).toFixed(2),
        r: wb.Red,
        g: wb.Green,
        b: wb.Blue,
      }
    },
    selectionLabel() {
      if (this.selection) {
        const cand = this.candidates[this.selection.index]
        return `${this.$t('colorCalib.selectedCandidate')} #${this.selection.index + 1}（${this.$t('colorCalib.guessedColor')}: ${cand.guessed_color}）`
      }
      return this.$t('colorCalib.manualMode')
    },
  },
  async mounted() {
    await Promise.all([this.loadZones(), this.loadProfile(), this.loadCatalog(), this.loadBasis()])
  },
  methods: {
    async loadCatalog() {
      const state = await loadColorCatalog()
      this.colors = state.colors
    },
    notify(text, kind = 'info') {
      this.message = text
      this.messageKind = kind
      clearTimeout(this._toastTimer)
      // 警告需要阅读时间，比成功/错误提示多停留一倍
      this._toastTimer = setTimeout(() => { this.message = '' }, kind === 'warning' ? 8000 : 4000)
    },
    async run(fn) {
      this.busy = true
      try {
        await fn()
      } catch (e) {
        this.notify(String(e.message || e), 'error')
      } finally {
        this.busy = false
      }
    },
    async loadZones() {
      try {
        const res = await api.getZones()
        // 颜色标定只对需要九点标定的拍照区（物块源区/托盘区）开放
        this.zones = (res.zones || []).filter((z) => z.needs_calibration)
        if (this.zones.length && !this.zones.some((z) => z.key === this.waypoint)) {
          this.waypoint = this.zones[0].key
        }
      } catch { this.zones = [] }
    },
    async loadProfile() {
      if (!this.waypoint) return
      try {
        this.profile = await api.colorCalibProfile(this.waypoint)
        this.profileState = this.profile.color_profile
      } catch { this.profile = null }
    },
    onWaypointChange() {
      this.imageFilename = ''
      this.candidates = []
      this.clearSelection()
      this.loadProfile()
    },
    async loadBasis() {
      try {
        const res = await api.imagingBasisGet()
        this.basisAvailable = res.available !== false
        this.basisMode = res.mode
        this.basis = res.basis
      } catch {
        // 不支持（VM 采图）或 Agent 未启动：这条面板整体隐藏，不打扰颜色标定主流程
        this.basisAvailable = false
      }
    },
    async onCalibrateBasis() {
      await this.run(async () => {
        const res = await api.imagingBasisCalibrate()
        this.basisMode = res.mode
        this.basis = res.basis
        this.notify(this.$t('colorCalib.basisOk'))
      })
    },
    async onClearBasis() {
      await this.run(async () => {
        const res = await api.imagingBasisClear()
        this.basisMode = res.mode
        this.basis = null
        this.notify(this.$t('colorCalib.basisCleared'))
      })
    },
    async onCapture() {
      await this.run(async () => {
        const res = await api.colorCalibCapture(this.waypoint)
        this.imageFilename = res.image_filename
        this.candidates = res.candidates || []
        this.profileState = res.color_profile
        this.clearSelection()
      })
    },
    async onAssignColor(colorEn) {
      if (!this.selection && !this.quad) return
      const payload = { waypoint: this.waypoint, color: colorEn, image_filename: this.imageFilename }
      payload.corners_px = this.selection ? this.candidates[this.selection.index].corners_px : this.quad
      await this.run(async () => {
        const res = await api.colorCalibSample(payload)
        // 样本已入库；后端 warning（低饱和疑似框错）降级为警告提示，不打断流程（issue #141）
        if (res.warning) {
          this.notify(res.warning, 'warning')
        } else {
          this.notify(this.$t('colorCalib.sampleOk', { color: colorEn, count: res.count }))
        }
        this.clearSelection()
        await this.loadProfile()
      })
    },
    async onDeleteSample(colorEn, index) {
      if (!window.confirm(this.$t('colorCalib.confirmDelete', { color: colorEn, index: index + 1 }))) return
      await this.run(async () => {
        await api.colorCalibDeleteSample(this.waypoint, colorEn, index)
        this.notify(this.$t('colorCalib.deleted'))
        await this.loadProfile()
      })
    },
    clearSelection() {
      this.selection = null
      this.quad = null
      this.activeHandle = null
      this.grabOffset = null
      this.drawOverlay()
    },
    onToggleManual() {
      this.manualMode = !this.manualMode
      this.selection = null
      if (this.manualMode && !this.quad) {
        // 进入手动模式：图中央预置一个可拖四边形，用户直接拖角上手
        const img = this.$refs.imgEl
        if (img && img.naturalWidth) {
          const cx = img.naturalWidth / 2
          const cy = img.naturalHeight / 2
          const s = Math.min(img.naturalWidth, img.naturalHeight) / 5
          this.quad = [
            [cx - s, cy - s],
            [cx + s, cy - s],
            [cx + s, cy + s],
            [cx - s, cy + s],
          ]
        }
      }
      this.drawOverlay()
    },
    samplesOf(colorEn) {
      return (this.profile && this.profile.colors[colorEn] && this.profile.colors[colorEn].samples) || []
    },
    hsvSummary(sample) {
      return sample.ranges
        .map((r) => `H${r.H[0]}-${r.H[1]} S${r.S[0]}-${r.S[1]} V${r.V[0]}-${r.V[1]}`)
        .join(' | ')
    },

    // ─── Canvas 交互 ───

    onImageLoad() {
      this.$nextTick(() => this.drawOverlay())
    },
    _scale() {
      const img = this.$refs.imgEl
      if (!img || !img.naturalWidth) return { sx: 1, sy: 1 }
      const rect = img.getBoundingClientRect()
      return { sx: rect.width / img.naturalWidth, sy: rect.height / img.naturalHeight }
    },
    _canvasPos(evt) {
      // 事件坐标 → 原图像素坐标
      const canvas = this.$refs.canvasEl
      const rect = canvas.getBoundingClientRect()
      const { sx, sy } = this._scale()
      return [(evt.clientX - rect.left) / sx, (evt.clientY - rect.top) / sy]
    },
    onCanvasClick(evt) {
      if (this.manualMode) return // 手动模式的放置/拖动全在 down/move/up 里处理
      const [x, y] = this._canvasPos(evt)
      // 点中候选框（点在四边形内）→ 选中；再点空白 → 取消
      for (let i = this.candidates.length - 1; i >= 0; i--) {
        if (this._pointInQuad(x, y, this.candidates[i].corners_px)) {
          this.selection = { kind: 'candidate', index: i }
          this.quad = null
          this.drawOverlay()
          return
        }
      }
      this.clearSelection()
    },
    _handleAt(evt) {
      // 命中检测：事件点是否落在某个角手柄上（画布坐标 12px 内）
      if (!this.quad) return null
      const canvas = this.$refs.canvasEl
      const rect = canvas.getBoundingClientRect()
      const { sx, sy } = this._scale()
      const ex = evt.clientX - rect.left
      const ey = evt.clientY - rect.top
      for (let i = 0; i < 4; i++) {
        const hx = this.quad[i][0] * sx
        const hy = this.quad[i][1] * sy
        if (Math.hypot(ex - hx, ey - hy) <= 12) return i
      }
      return null
    },
    onMouseDown(evt) {
      if (!this.manualMode) return
      const pos = this._canvasPos(evt)
      const handle = this._handleAt(evt)
      if (handle !== null) {
        this.activeHandle = handle
        return
      }
      if (this.quad && this._pointInQuad(pos[0], pos[1], this.quad)) {
        this.grabOffset = pos // 按住框内部：整体平移
        return
      }
      // 点空白：以点击处为中心重新放置（尺寸继承旧框或取默认值）
      const img = this.$refs.imgEl
      const s = this.quad
        ? Math.hypot(this.quad[1][0] - this.quad[0][0], this.quad[1][1] - this.quad[0][1]) / 2
        : Math.min(img.naturalWidth, img.naturalHeight) / 10
      this.quad = [
        [pos[0] - s, pos[1] - s],
        [pos[0] + s, pos[1] - s],
        [pos[0] + s, pos[1] + s],
        [pos[0] - s, pos[1] + s],
      ]
      this.drawOverlay()
    },
    onMouseMove(evt) {
      if (!this.manualMode) return
      const pos = this._canvasPos(evt)
      if (this.activeHandle !== null) {
        this.quad.splice(this.activeHandle, 1, pos) // splice 保证响应式
        this.drawOverlay()
      } else if (this.grabOffset) {
        const dx = pos[0] - this.grabOffset[0]
        const dy = pos[1] - this.grabOffset[1]
        this.quad = this.quad.map(([x, y]) => [x + dx, y + dy])
        this.grabOffset = pos
        this.drawOverlay()
      }
    },
    onMouseUp() {
      this.activeHandle = null
      this.grabOffset = null
    },
    _pointInQuad(x, y, corners) {
      // 叉积同号法（corners 为 minAreaRect 顺序四点）
      let sign = 0
      for (let i = 0; i < 4; i++) {
        const [x1, y1] = corners[i]
        const [x2, y2] = corners[(i + 1) % 4]
        const cross = (x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)
        if (cross !== 0) {
          const s = cross > 0 ? 1 : -1
          if (sign === 0) sign = s
          else if (s !== sign) return false
        }
      }
      return true
    },
    drawOverlay() {
      const img = this.$refs.imgEl
      const canvas = this.$refs.canvasEl
      if (!img || !canvas) return
      const rect = img.getBoundingClientRect()
      canvas.width = rect.width
      canvas.height = rect.height
      const ctx = canvas.getContext('2d')
      ctx.clearRect(0, 0, canvas.width, canvas.height)
      const { sx, sy } = this._scale()

      // 候选框
      const colorHex = displayHexByEn()
      this.candidates.forEach((cand, i) => {
        const selected = this.selection && this.selection.kind === 'candidate' && this.selection.index === i
        const color = colorHex[cand.guessed_color] || '#ffffff'
        drawDetectionPolygon(ctx, cand.corners_px, {
          scaleX: sx,
          scaleY: sy,
          strokeStyle: color,
          lineWidth: selected ? 4 : 2,
          fillStyle: color + (selected ? '55' : '22'),
        })
        // 标签：黑字白描边（亮底照片上白字看不见）
        drawOutlinedLabel(ctx, `#${i + 1} ${cand.guessed_color}`, cand.corners_px[0][0] * sx + 4, cand.corners_px[0][1] * sy + 14)
      })

      // 手动斜框：四边形 + 4 个角手柄
      if (this.quad) {
        ctx.beginPath()
        this.quad.forEach(([x, y], j) => {
          if (j === 0) ctx.moveTo(x * sx, y * sy)
          else ctx.lineTo(x * sx, y * sy)
        })
        ctx.closePath()
        ctx.strokeStyle = '#ffffff'
        ctx.lineWidth = 2
        ctx.stroke()
        ctx.fillStyle = '#ffffff22'
        ctx.fill()
        // 角手柄（当前拖动的加粗）
        this.quad.forEach(([x, y], i) => {
          ctx.beginPath()
          ctx.arc(x * sx, y * sy, this.activeHandle === i ? 8 : 6, 0, Math.PI * 2)
          ctx.fillStyle = this.activeHandle === i ? '#facc15' : '#ffffff'
          ctx.fill()
          ctx.strokeStyle = '#1f2937'
          ctx.lineWidth = 1.5
          ctx.stroke()
        })
      }
    },
  },
}
</script>

<style scoped>
.cc-page { max-width: 1100px; margin: 0 auto; }
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 12px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 10px; }
.row { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; flex-wrap: wrap; }
.dim { color: #6b7280; font-size: 13px; }
.catalog-error { color: #991b1b; font-size: 13px; }
.hint { font-size: 12px; }
.mono { font-family: monospace; }
.badge { font-size: 12px; padding: 2px 10px; border-radius: 999px; }
.badge.ok { background: #dcfce7; color: #166534; }
.badge.warn { background: #fef3c7; color: #92400e; }
button { padding: 5px 14px; background: #3b82f6; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
button.primary { background: #16a34a; }
button.danger { background: #dc2626; }
button:disabled { opacity: .5; cursor: not-allowed; }
select { padding: 4px 8px; font-size: 13px; }
.assign-row { align-items: center; }
.color-btn { padding: 5px 16px; }
.image-container { position: relative; display: inline-block; max-width: 100%; }
.capture-img { max-width: 100%; display: block; border-radius: 4px; }
.overlay-canvas { position: absolute; left: 0; top: 0; cursor: crosshair; }
.image-placeholder { padding: 60px; text-align: center; color: #9ca3af; background: #f3f4f6; border-radius: 4px; }
table { border-collapse: collapse; font-size: 13px; width: 100%; }
th, td { border: 1px solid #e5e7eb; padding: 4px 10px; text-align: left; }
th { background: #f9fafb; }
.color-dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 6px; }
.flag-row { background: #fef9c3; }
.flag-tag { font-size: 11px; background: #facc15; color: #713f12; padding: 1px 6px; border-radius: 4px; margin-left: 6px; }
.toast { position: fixed; bottom: 20px; right: 20px; background: #166534; color: #fff; padding: 10px 16px; border-radius: 6px; font-size: 13px; max-width: 420px; }
.toast.warning { background: #b45309; }
.toast.error { background: #991b1b; }
</style>
