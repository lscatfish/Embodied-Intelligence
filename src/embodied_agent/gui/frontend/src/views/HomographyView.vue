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
        <select v-model="homoWaypoint" @change="onWaypointChange">
          <option v-for="z in zones" :key="z.key" :value="z.key">{{ z.label }}</option>
        </select>
      </div>
      <table v-if="layers.length">
        <thead>
          <tr>
            <th>{{ $t('homography.layerName') }}</th>
            <th>{{ $t('homography.layerHeight') }}</th>
            <th>{{ $t('homography.layerError') }}</th>
            <th>{{ $t('homography.layerTime') }}</th>
            <th>{{ $t('homography.layerDefault') }}</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="l in layers" :key="l.layer" :class="{ 'error-row': l.error_excessive }">
            <td>{{ l.layer }}</td>
            <td class="mono">{{ (l.height * 1000).toFixed(0) }}mm</td>
            <td class="mono">
              {{ l.reprojection_error_px.toFixed(2) }}px
              <span v-if="l.error_excessive" class="warn-tag">{{ $t('homography.errorLargeTag') }}</span>
            </td>
            <td class="mono dim">{{ l.calibrated_at || '—' }}</td>
            <td>
              <span v-if="l.is_default" class="default-tag">✓ {{ $t('homography.isDefault') }}</span>
              <button v-else :disabled="busy" @click="onSetDefault(l.layer)">{{ $t('homography.setDefault') }}</button>
            </td>
            <td>
              <button class="danger" :disabled="busy" @click="onDeleteLayer(l.layer)">{{ $t('homography.deleteLayer') }}</button>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-else class="dim">{{ $t('homography.noLayers') }}</div>
    </div>

    <!-- 标定采集 -->
    <div class="panel">
      <h3>{{ $t('homography.controlTitle') }}</h3>

      <!-- 未开始：建层表单 -->
      <template v-if="!homoActive">
        <div class="row">
          <span class="dim">{{ $t('homography.layerName') }}:</span>
          <input v-model="newLayerName" class="text-input" :placeholder="$t('homography.layerNamePlaceholder')" />
          <span class="dim">{{ $t('homography.heightMm') }}:</span>
          <input v-model.number="newLayerHeightMm" type="number" class="num-input" min="1" max="2000" />
        </div>
        <div class="row dim hint">{{ $t('homography.heightHint') }}</div>
        <div class="row">
          <button class="primary" :disabled="busy || !newLayerName || !newLayerHeightMm" @click="onHomoStart">
            {{ layers.length ? $t('homography.startNew') : $t('homography.start') }}
          </button>
        </div>
      </template>

      <!-- 进行中：采集控制 -->
      <div v-else class="homo-progress">
        <div class="row">
          <span>{{ $t('homography.progress') }}: {{ homoCollected }}/9</span>
          <div class="progress-bar"><div class="progress-fill" :style="{ width: (homoCollected / 9 * 100) + '%' }"></div></div>
          <span class="dim mono">{{ sessionLayerName }} @ {{ (sessionHeight * 1000).toFixed(0) }}mm</span>
        </div>
        <div v-if="homoHint" class="pending">
          <span>{{ homoHint }}</span>
          <span v-if="homoPixel" class="mono">{{ $t('homography.pixel') }}: ({{ homoPixel[0].toFixed(1) }}, {{ homoPixel[1].toFixed(1) }})</span>
          <span v-if="homoColorProfile" class="dim">{{ $t(homoColorProfile === 'calibrated' ? 'homography.profileCalibrated' : 'homography.profileDefault') }}</span>
        </div>
        <!-- Z 微调：collect 后 confirm 前可用 -->
        <div v-if="homoPixel" class="row nudge-row">
          <span class="dim">{{ $t('homography.nudgeTitle') }}:</span>
          <button :disabled="busy" @click="onNudge(-0.005)">-5mm</button>
          <button :disabled="busy" @click="onNudge(-0.001)">-1mm</button>
          <button :disabled="busy" @click="onNudge(0.001)">+1mm</button>
          <button :disabled="busy" @click="onNudge(0.005)">+5mm</button>
          <span v-if="currentZ !== null" class="mono dim">Z = {{ (currentZ * 1000).toFixed(0) }}mm</span>
        </div>
        <div class="row">
          <button :disabled="busy || homoCollected >= 9" @click="onHomoCollect">{{ $t('homography.collect') }}</button>
          <button class="primary" :disabled="busy || !homoPixel || homoCollected >= 9" @click="onHomoConfirm">{{ $t('homography.confirm') }}</button>
          <button :disabled="busy || homoCollected >= 9" @click="onHomoSkip">{{ $t('homography.skip') }}</button>
          <button :disabled="busy" @click="onHomoFinish">{{ $t('homography.finish') }}</button>
          <button @click="onCancel">{{ $t('homography.cancel') }}</button>
        </div>
        <div class="row">
          <span class="dim">{{ $t('homography.color') }}:</span>
          <select v-model="homoColor">
            <option v-for="c in colors" :key="c.en" :value="c.en">{{ c.zh }}</option>
          </select>
        </div>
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

    <!-- 历史采集点表格 -->
    <div v-if="history.length && homoActive" class="panel">
      <h3>{{ $t('homography.historyTitle') }}</h3>
      <table>
        <thead>
          <tr>
            <th>#</th>
            <th>{{ $t('homography.pixelCoord') }}</th>
            <th>{{ $t('homography.worldCoord') }} (mm)</th>
            <th>{{ $t('homography.status') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(h, i) in history" :key="i" :class="{ skipped: h.status === 'skipped' }">
            <td>{{ i + 1 }}</td>
            <td class="mono" v-if="h.pixel_xy">({{ h.pixel_xy[0].toFixed(1) }}, {{ h.pixel_xy[1].toFixed(1) }})</td>
            <td class="mono dim" v-else>—</td>
            <td class="mono" v-if="h.world_xy">({{ h.world_xy[0].toFixed(1) }}, {{ h.world_xy[1].toFixed(1) }})</td>
            <td class="mono dim" v-else>—</td>
            <td>
              <span v-if="h.status === 'confirmed'">✅ {{ $t('homography.confirmed') }}</span>
              <span v-else-if="h.status === 'skipped'">⏭ {{ $t('homography.skipped') }}</span>
              <span v-else class="dim">⏳ {{ $t('homography.pending') }}</span>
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

export default {
  name: 'HomographyView',
  components: { ArmMovePanel },
  data() {
    return {
      colors: COLORS,
      zones: [],
      homoWaypoint: 'source_area_obs',
      layers: [],
      // 建层表单（高度 UI 用 mm，提交转米）
      newLayerName: 'default',
      newLayerHeightMm: 100,
      // 会话
      homoActive: false,
      sessionLayerName: '',
      sessionHeight: 0,
      homoCollected: 0,
      currentPointIndex: 0,
      homoPixel: null,
      homoColorProfile: '',  // 本次采集的档案状态："calibrated" | "default"
      homoHint: '',
      homoColor: 'RED',
      currentZ: null,
      // 图像与检测
      currentImageFilename: '',
      currentDetection: null,
      imageTimestamp: 0,
      // 历史与结果
      history: [],
      finishResult: null,
      // UI
      busy: false,
      message: '',
      messageIsError: false,
    }
  },
  computed: {
    imageUrl() {
      if (!this.currentImageFilename) return ''
      return `/api/images/${this.currentImageFilename}?t=${this.imageTimestamp}`
    },
  },
  async mounted() {
    // 支持 ?waypoint= 预选中（校核页"未标定"引导跳转带参）
    const q = this.$route.query.waypoint
    if (q) this.homoWaypoint = q
    await Promise.all([this.loadZones(), this.loadWorkZ()])
    await this.loadLayers()
    await this.restoreSession()
  },
  methods: {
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
    async loadZones() {
      try {
        const res = await api.getZones()
        this.zones = res.zones || []
      } catch { this.zones = [] }
    },
    async loadWorkZ() {
      // 全局吸盘工作高度（work_z，米）作为建层高度默认值
      try {
        const groups = await api.getConfig()
        const wz = groups['坐标解算'] && groups['坐标解算'].work_z
        if (wz) this.newLayerHeightMm = Math.round(wz * 1000)
      } catch { /* 保留默认 100mm */ }
    },
    async loadLayers() {
      try {
        const res = await api.homographyLayers(this.homoWaypoint)
        this.layers = res.layers || []
      } catch { this.layers = [] }
    },
    onWaypointChange() {
      this.loadLayers()
    },

    // ─── 会话恢复 ───
    async restoreSession() {
      try {
        const s = await api.homographySession()
        if (!s.active) return
        this.homoActive = true
        this.homoWaypoint = s.waypoint
        this.sessionLayerName = s.layer_name
        this.sessionHeight = s.height
        this.currentPointIndex = s.point_index
        this.homoCollected = s.point_index
        this.history = s.records.map((r) => ({
          pixel_xy: r.pixel_xy,
          world_xy: r.world_xy,
          status: r.status,
        }))
        this.homoPixel = s.last_pixel_xy
        this.homoHint = s.point_index >= 9
          ? this.$t('homography.hintDone')
          : this.$t('homography.hintResume', { n: s.point_index })
        await this.loadLayers()
      } catch { /* 无会话或后端不支持——按未开始处理 */ }
    },

    // ─── 层管理 ───
    async onSetDefault(layer) {
      await this.run(async () => {
        await api.homographySetDefault(this.homoWaypoint, layer)
        this.notify(this.$t('homography.defaultSet', { layer }))
        await this.loadLayers()
      })
    },
    async onDeleteLayer(layer) {
      if (!window.confirm(this.$t('homography.confirmDeleteLayer', { layer }))) return
      await this.run(async () => {
        await api.homographyDeleteLayer(this.homoWaypoint, layer)
        this.notify(this.$t('homography.deleted'))
        await this.loadLayers()
      })
    },

    // ─── 标定操作 ───
    async onHomoStart() {
      const height = this.newLayerHeightMm / 1000.0
      try {
        this.busy = true
        this.message = ''
        await api.homographyStart(this.homoWaypoint, this.newLayerName, height)
      } catch (e) {
        if (e.status === 409 && e.detail && e.detail.session) {
          const s = e.detail.session
          const ok = window.confirm(
            this.$t('homography.conflictConfirm', { n: s.point_index, waypoint: s.waypoint, layer: s.layer_name })
          )
          if (!ok) { this.busy = false; return }
          await api.homographyStart(this.homoWaypoint, this.newLayerName, height, true)
        } else {
          this.notify(String(e.message || e), true)
          this.busy = false
          return
        }
      } finally {
        this.busy = false
      }
      this.homoActive = true
      this.sessionLayerName = this.newLayerName
      this.sessionHeight = height
      this.homoCollected = 0
      this.currentPointIndex = 0
      this.homoPixel = null
      this.homoColorProfile = ''
      this.currentZ = null
      this.homoHint = this.$t('homography.hintStart')
      this.currentImageFilename = ''
      this.currentDetection = null
      this.history = Array.from({ length: 9 }, () => ({ pixel_xy: null, world_xy: null, status: 'pending' }))
      this.finishResult = null
    },
    async onHomoCollect() {
      await this.run(async () => {
        const res = await api.homographyCollect(this.homoColor)
        if (!res.ok) throw new Error(res.detail || '采集失败')
        this.homoPixel = res.pixel_xy
        this.homoColorProfile = res.color_profile || ''
        this.homoHint = res.hint || this.$t('homography.hintConfirm')
        this.currentImageFilename = res.image_filename || ''
        this.currentDetection = res.detection || null
        this.imageTimestamp = Date.now()
      })
    },
    async onNudge(dz) {
      await this.run(async () => {
        const res = await api.homographyNudge(dz)
        this.currentZ = res.z
      })
    },
    async onHomoConfirm() {
      await this.run(async () => {
        const res = await api.homographyConfirm()
        if (!res.ok) throw new Error(res.detail || '确认失败')
        const slot = this.history[this.currentPointIndex]
        if (slot) {
          slot.status = 'confirmed'
          if (res.world_xy) slot.world_xy = res.world_xy
          if (this.homoPixel) slot.pixel_xy = [...this.homoPixel]
        }
        this.currentPointIndex = res.collected
        this.homoCollected = res.collected
        this.homoPixel = null
        this.currentImageFilename = ''
        this.currentDetection = null
        this.homoHint = this.homoCollected >= 9
          ? this.$t('homography.hintDone')
          : this.$t('homography.hintNext')
      })
    },
    async onHomoFinish() {
      await this.run(async () => {
        const res = await api.homographyFinish()
        if (!res.ok) throw new Error(res.detail || '标定失败')
        this.homoActive = false
        this.finishResult = res
        if (res.error_excessive) {
          this.notify(this.$t('homography.errorLarge', { error: res.reprojection_error_px }), true)
        } else {
          this.notify(this.$t('homography.done', { error: res.reprojection_error_px }))
        }
        await this.loadLayers()
      })
    },
    async onHomoSkip() {
      await this.run(async () => {
        const res = await api.homographySkip()
        if (!res.ok) throw new Error(res.detail || '跳过失败')
        const slot = this.history[this.currentPointIndex]
        if (slot) {
          slot.status = 'skipped'
        }
        this.currentPointIndex = res.collected
        this.homoCollected = res.collected
        this.homoPixel = null
        this.currentImageFilename = ''
        this.currentDetection = null
        this.homoHint = this.homoCollected >= 9
          ? this.$t('homography.hintDone')
          : this.$t('homography.hintSkip')
      })
    },
    onCancel() {
      // 仅退出页面侧采集态；后端会话保留，下次进入可从 session 恢复
      this.homoActive = false
      this.homoPixel = null
      this.homoHint = ''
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
.nudge-row { padding: 6px 8px; background: #f8fafc; border-radius: 6px; }
.default-tag { color: #166534; font-size: 12px; }
.warn-tag { color: #b91c1c; font-size: 12px; margin-left: 4px; }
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
