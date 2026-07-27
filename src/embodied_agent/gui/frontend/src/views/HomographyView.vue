<template>
  <div class="homo-page">
    <h2>{{ $t('homography.title') }}</h2>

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

    <!-- 控制区 -->
    <div class="panel">
      <h3>{{ $t('homography.controlTitle') }}</h3>
      <div class="row">
        <select v-model="homoWaypoint">
          <option value="source_area_obs">{{ $t('homography.zoneSource') }}</option>
          <option value="target_area_obs">{{ $t('homography.zoneTarget') }}</option>
        </select>
        <select v-model="homoColor">
          <option v-for="c in colors" :key="c.en" :value="c.en">{{ c.zh }}</option>
        </select>
        <span v-if="homoStatus && homoStatus[homoWaypoint]" class="mono dim">
          <template v-if="homoStatus[homoWaypoint].calibrated">
            ✅ {{ $t('homography.calibrated') }} ({{ homoStatus[homoWaypoint].reprojection_error_px }}px)
          </template>
          <template v-else>❌ {{ $t('homography.notCalibrated') }}</template>
        </span>
      </div>
      <div class="row">
        <button class="primary" :disabled="busy || homoActive" @click="onHomoStart">{{ $t('homography.start') }}</button>
        <button v-if="homoStatus && homoStatus[homoWaypoint] && homoStatus[homoWaypoint].calibrated"
                :disabled="busy || homoActive" @click="onHomoStart">{{ $t('homography.recalibrate') }}</button>
        <button v-if="homoStatus && homoStatus[homoWaypoint] && homoStatus[homoWaypoint].calibrated"
                class="danger" :disabled="busy" @click="onHomoDelete">{{ $t('homography.delete') }}</button>
      </div>

      <div v-if="homoActive" class="homo-progress">
        <div class="row">
          <span>{{ $t('homography.progress') }}: {{ homoCollected }}/9</span>
          <div class="progress-bar"><div class="progress-fill" :style="{ width: (homoCollected / 9 * 100) + '%' }"></div></div>
        </div>
        <div v-if="homoHint" class="pending">
          <span>{{ homoHint }}</span>
          <span v-if="homoPixel" class="mono">{{ $t('homography.pixel') }}: ({{ homoPixel[0].toFixed(1) }}, {{ homoPixel[1].toFixed(1) }})</span>
        </div>
        <div class="row">
          <button :disabled="busy || homoCollected >= 9" @click="onHomoCollect">{{ $t('homography.collect') }}</button>
          <button class="primary" :disabled="busy || !homoPixel || homoCollected >= 9" @click="onHomoConfirm">{{ $t('homography.confirm') }}</button>
          <button :disabled="busy || homoCollected >= 9" @click="onHomoSkip">{{ $t('homography.skip') }}</button>
          <button :disabled="busy" @click="onHomoFinish">{{ $t('homography.finish') }}</button>
          <button @click="onCancel">{{ $t('homography.cancel') }}</button>
        </div>
      </div>
    </div>

    <!-- 历史采集点表格 -->
    <div v-if="history.length" class="panel">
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
        <span class="mono" :class="{ 'error-warn': finishResult.reprojection_error_px > 3 }">
          {{ finishResult.reprojection_error_px.toFixed(3) }}px
        </span>
        <span class="dim">({{ finishResult.point_count }} {{ $t('homography.points') }})</span>
      </div>
      <div v-if="finishResult.reprojection_error_px > 3" class="error-alert">
        ⚠️ {{ $t('homography.errorWarning') }}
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
  data() {
    return {
      colors: COLORS,
      homoWaypoint: 'source_area_obs',
      homoColor: 'RED',
      homoStatus: null,
      homoActive: false,
      homoCollected: 0,
      currentPointIndex: 0,
      homoPixel: null,
      homoHint: '',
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
    await this.loadHomoStatus()
  },
  methods: {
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
    async loadHomoStatus() {
      try { this.homoStatus = await api.homographyStatus() } catch { this.homoStatus = {} }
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

      // 旋转矩形（四角连线）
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

        // 半透明填充
        ctx.fillStyle = color + '33'
        ctx.fill()
      }

      // 中心十字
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

      // 颜色标签 + 坐标文字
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

    // ─── 标定操作 ───
    async onHomoStart() {
      await this.run(async () => {
        const res = await api.homographyStart(this.homoWaypoint)
        if (!res.ok) throw new Error(res.detail || '启动失败')
        this.homoActive = true
        this.homoCollected = 0
        this.currentPointIndex = 0
        this.homoPixel = null
        this.homoHint = this.$t('homography.hintStart')
        this.currentImageFilename = ''
        this.currentDetection = null
        // 固定 9 行，初始全部待采集
        this.history = Array.from({ length: 9 }, () => ({
          pixel_xy: null,
          world_xy: null,
          detection: null,
          status: 'pending',
        }))
        this.finishResult = null
      })
    },
    async onHomoCollect() {
      await this.run(async () => {
        const res = await api.homographyCollect(this.homoColor)
        if (!res.ok) throw new Error(res.detail || '采集失败')
        this.homoPixel = res.pixel_xy
        this.homoHint = res.hint || this.$t('homography.hintConfirm')
        // 只刷新当前帧图像和检测数据，不写 history
        // 反复采集只是重拍，直到用户确认或跳过后才推进点序号
        this.currentImageFilename = res.image_filename || ''
        this.currentDetection = res.detection || null
        this.imageTimestamp = Date.now()
      })
    },
    async onHomoConfirm() {
      await this.run(async () => {
        const res = await api.homographyConfirm()
        if (!res.ok) throw new Error(res.detail || '确认失败')
        // 写入当前点序号，推进到下一个点
        const slot = this.history[this.currentPointIndex]
        if (slot) {
          slot.status = 'confirmed'
          if (res.world_xy) slot.world_xy = res.world_xy
          if (this.homoPixel) slot.pixel_xy = [...this.homoPixel]
          if (this.currentDetection) slot.detection = { ...this.currentDetection }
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
        const err = res.reprojection_error_px
        if (err > 3) {
          this.notify(this.$t('homography.errorLarge', { error: err }), true)
        } else {
          this.notify(this.$t('homography.done', { error: err }))
        }
        await this.loadHomoStatus()
      })
    },
    async onHomoDelete() {
      if (!window.confirm(this.$t('homography.confirmDelete'))) return
      await this.run(async () => {
        await api.homographyDelete(this.homoWaypoint)
        this.notify(this.$t('homography.deleted'))
        await this.loadHomoStatus()
      })
    },
    async onHomoSkip() {
      await this.run(async () => {
        const res = await api.homographySkip()
        if (!res.ok) throw new Error(res.detail || '跳过失败')
        // 写入当前点序号为跳过，推进到下一个点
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
      this.homoActive = false
      this.homoPixel = null
      this.homoHint = ''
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
.row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 8px 0; }
button { padding: 4px 12px; font-size: 13px; border: none; border-radius: 4px; background: #e5e7eb; cursor: pointer; }
button:hover { background: #d1d5db; }
button:disabled { opacity: .5; cursor: not-allowed; }
button.primary { background: #2563eb; color: #fff; }
button.primary:hover { background: #1d4ed8; }
button.danger { background: #fee2e2; color: #b91c1c; padding: 2px 8px; }
select { padding: 4px 8px; font-size: 13px; }
.pending { display: flex; align-items: center; gap: 12px; margin-top: 8px; padding: 8px; background: #fef9c3; border-radius: 6px; }
.toast { position: fixed; bottom: 24px; right: 24px; padding: 10px 18px; border-radius: 6px; background: #dcfce7; color: #166534; box-shadow: 0 2px 8px rgba(0,0,0,.15); }
.toast.error { background: #fee2e2; color: #b91c1c; }
.homo-progress { margin-top: 12px; padding: 12px; background: #f0f9ff; border-radius: 6px; }
.progress-bar { flex: 1; height: 8px; background: #e5e7eb; border-radius: 4px; overflow: hidden; }
.progress-fill { height: 100%; background: #2563eb; transition: width 0.3s; }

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
