<template>
  <div class="recognition-page">
    <h2>{{ $t('colorRecognition.title') }}</h2>

    <div class="panel">
      <p class="hint">{{ $t('colorRecognition.hint') }}</p>
      <div class="controls">
        <label>
          <span>{{ $t('colorRecognition.zone') }}</span>
          <select v-model="waypoint" :disabled="busy" @change="onWaypointChange">
            <option v-for="z in zones" :key="z.key" :value="z.key">{{ z.label }}</option>
          </select>
        </label>
        <label>
          <span>{{ $t('colorRecognition.layer') }}</span>
          <select v-model="layer" :disabled="busy">
            <option value="">{{ $t('calib.defaultLayer') }}</option>
            <option v-for="item in layers" :key="item.layer" :value="item.layer">
              {{ item.layer }} ({{ (item.height * 1000).toFixed(0) }}mm)
            </option>
          </select>
        </label>
      </div>

      <div class="color-actions">
        <button
          v-for="c in colors"
          :key="c.en"
          class="color-btn"
          :class="{ selected: selectedColor === c.en }"
          :style="{ background: c.hex }"
          :disabled="busy || !waypoint"
          @click="onDetect(c)"
        >
          {{ c.zh }}
        </button>
      </div>
    </div>

    <div v-if="detectError" class="panel error-panel">
      <span>{{ detectError.message }}</span>
      <a class="calib-link" @click="goHomography(detectError.waypoint)">
        → {{ $t('calib.gotoHomography') }}
      </a>
    </div>

    <div class="panel">
      <h3>{{ $t('colorRecognition.resultTitle') }}</h3>
      <div v-if="worldUnavailable" class="world-unavailable">
        {{ $t('colorRecognition.worldUnavailable') }}
      </div>
      <table v-if="results.length">
        <thead>
          <tr>
            <th>#</th>
            <th>{{ $t('colorRecognition.color') }}</th>
            <th>{{ $t('colorRecognition.pixelCoord') }}</th>
            <th>{{ $t('colorRecognition.worldCoord') }}</th>
            <th>{{ $t('colorRecognition.worldAngle') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(item, index) in results" :key="index">
            <td>{{ index + 1 }}</td>
            <td>
              <span class="color-dot" :style="{ background: selectedColorHex }"></span>
              {{ selectedColorLabel }}
            </td>
            <td class="mono">({{ item.x.toFixed(1) }}, {{ item.y.toFixed(1) }})</td>
            <td class="mono">
              <template v-if="item.world_mm">
                ({{ item.world_mm.x.toFixed(1) }}, {{ item.world_mm.y.toFixed(1) }})
              </template>
              <template v-else>—</template>
            </td>
            <td class="mono">{{ item.world_angle == null ? '—' : `${item.world_angle.toFixed(1)}°` }}</td>
          </tr>
        </tbody>
      </table>
      <div v-else-if="detected" class="empty">{{ $t('calib.noObject') }}</div>
      <div v-else class="empty">—</div>
    </div>

    <div class="panel">
      <h3>{{ $t('colorRecognition.scanImage') }}</h3>
      <div class="image-container">
        <template v-if="imageFilename">
          <img ref="imageEl" :src="imageUrl" class="scan-image" @load="drawOverlay" />
          <canvas ref="overlayEl" class="overlay-canvas"></canvas>
        </template>
        <div v-else class="image-placeholder">{{ $t('colorRecognition.noScanImage') }}</div>
      </div>
      <div v-if="imageFilename" class="image-name mono">{{ imageFilename }}</div>
    </div>

    <div v-if="message" class="toast error">{{ message }}</div>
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
  name: 'ColorRecognitionView',
  data() {
    return {
      colors: COLORS,
      zones: [],
      waypoint: 'source_area_obs',
      layer: '',
      layers: [],
      selectedColor: '',
      results: [],
      detected: false,
      detectError: null,
      imageFilename: '',
      worldUnavailable: false,
      busy: false,
      message: '',
    }
  },
  computed: {
    selectedColorInfo() {
      return this.colors.find((c) => c.en === this.selectedColor) || null
    },
    selectedColorLabel() {
      return this.selectedColorInfo ? this.selectedColorInfo.zh : ''
    },
    selectedColorHex() {
      return this.selectedColorInfo ? this.selectedColorInfo.hex : '#9ca3af'
    },
    imageUrl() {
      return this.imageFilename ? `/api/images/${encodeURIComponent(this.imageFilename)}` : ''
    },
  },
  async mounted() {
    await this.loadZones()
  },
  methods: {
    async loadZones() {
      try {
        const res = await api.getZones()
        this.zones = (res.zones || []).filter((z) => z.needs_calibration)
        if (this.zones.length && !this.zones.some((z) => z.key === this.waypoint)) {
          this.waypoint = this.zones[0].key
        }
        await this.loadLayers()
      } catch (e) {
        this.message = String(e.message || e)
      }
    },
    async loadLayers() {
      if (!this.waypoint) {
        this.layers = []
        return
      }
      try {
        const res = await api.homographyLayers(this.waypoint)
        this.layers = res.layers || []
      } catch {
        this.layers = []
      }
    },
    async onWaypointChange() {
      this.layer = ''
      this.results = []
      this.detected = false
      this.detectError = null
      this.imageFilename = ''
      this.worldUnavailable = false
      await this.loadLayers()
    },
    async onDetect(color) {
      this.selectedColor = color.en
      this.results = []
      this.detected = false
      this.detectError = null
      this.imageFilename = ''
      this.worldUnavailable = false
      this.message = ''
      this.busy = true
      try {
        try {
          const res = await api.calibDetect(this.waypoint, color.en, this.layer || null)
          if (!res.image_filename || (res.objects || []).some((item) => !item.pixel)) {
            throw new Error(this.$t('colorRecognition.restartBackend'))
          }
          this.results = (res.objects || []).map((item) => ({
            ...item,
            x: item.pixel.x,
            y: item.pixel.y,
          }))
          this.imageFilename = res.image_filename
          this.detected = true
        } catch (e) {
          if (!e.detail || e.detail.reason !== 'robot_unavailable') throw e
          const res = await api.debugVisionDetect(color.en, this.waypoint)
          this.results = res.objects || []
          this.imageFilename = res.image_filename || ''
          this.worldUnavailable = true
          this.detected = true
          if (!this.imageFilename) {
            this.message = this.$t('colorRecognition.restartBackend')
          }
        }
      } catch (e) {
        if (e.detail && e.detail.reason) {
          this.detectError = {
            message: e.detail.message || String(e.message),
            waypoint: e.detail.waypoint,
          }
        } else {
          this.message = String(e.message || e)
        }
      } finally {
        this.busy = false
      }
    },
    goHomography(waypoint) {
      this.$router.push({ path: '/homography', query: { waypoint } })
    },
    drawOverlay() {
      const image = this.$refs.imageEl
      const canvas = this.$refs.overlayEl
      if (!image || !canvas) return
      const rect = image.getBoundingClientRect()
      canvas.width = rect.width
      canvas.height = rect.height
      const context = canvas.getContext('2d')
      context.clearRect(0, 0, canvas.width, canvas.height)
      if (!image.naturalWidth || !image.naturalHeight) return
      const scaleX = rect.width / image.naturalWidth
      const scaleY = rect.height / image.naturalHeight

      this.results.forEach((item, index) => {
        if (!item.corners_px || item.corners_px.length !== 4) return
        context.beginPath()
        item.corners_px.forEach(([x, y], cornerIndex) => {
          if (cornerIndex === 0) context.moveTo(x * scaleX, y * scaleY)
          else context.lineTo(x * scaleX, y * scaleY)
        })
        context.closePath()
        context.strokeStyle = this.selectedColorHex
        context.lineWidth = 3
        context.stroke()
        context.fillStyle = this.selectedColorHex + '22'
        context.fill()

        const [labelX, labelY] = item.corners_px[0]
        const label = `#${index + 1} ${this.selectedColor}`
        context.font = 'bold 13px monospace'
        context.lineWidth = 3
        context.strokeStyle = '#ffffff'
        context.strokeText(label, labelX * scaleX + 4, labelY * scaleY + 16)
        context.fillStyle = '#111827'
        context.fillText(label, labelX * scaleX + 4, labelY * scaleY + 16)
      })
    },
  },
}
</script>

<style scoped>
.recognition-page { max-width: 1000px; margin: 0 auto; }
h2 { font-size: 18px; margin-bottom: 12px; }
h3 { font-size: 14px; margin-bottom: 8px; }
.panel {
  background: #fff;
  border-radius: 8px;
  padding: 16px;
  margin-bottom: 16px;
  box-shadow: 0 1px 3px rgba(0,0,0,.1);
}
.hint { color: #6b7280; font-size: 13px; margin-bottom: 14px; }
.controls { display: flex; align-items: flex-end; gap: 16px; flex-wrap: wrap; }
label { display: flex; flex-direction: column; gap: 5px; color: #6b7280; font-size: 12px; }
select {
  min-width: 180px;
  padding: 7px 10px;
  border: 1px solid #d1d5db;
  border-radius: 4px;
  background: #fff;
  font-size: 13px;
}
.color-actions { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 16px; }
.color-btn {
  width: 54px;
  padding: 8px 12px;
  border: 2px solid transparent;
  border-radius: 5px;
  color: #fff;
  cursor: pointer;
  font-size: 14px;
}
.color-btn.selected { border-color: #111827; box-shadow: 0 0 0 2px #fff inset; }
.color-btn:disabled { opacity: .5; cursor: not-allowed; }
.error-panel { color: #b91c1c; background: #fef2f2; }
.calib-link { color: #2563eb; cursor: pointer; margin-left: 8px; font-size: 13px; }
.world-unavailable {
  color: #92400e;
  background: #fffbeb;
  border: 1px solid #fde68a;
  border-radius: 5px;
  padding: 8px 10px;
  margin-bottom: 10px;
  font-size: 13px;
}
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { padding: 8px; border-bottom: 1px solid #eee; text-align: left; }
.mono { font-family: monospace; }
.color-dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 6px; }
.empty { color: #9ca3af; font-size: 13px; padding: 8px 0; }
.image-container { position: relative; display: inline-block; max-width: 100%; }
.scan-image { display: block; max-width: 100%; max-height: 680px; border-radius: 5px; }
.overlay-canvas { position: absolute; left: 0; top: 0; pointer-events: none; }
.image-placeholder {
  padding: 60px;
  text-align: center;
  color: #9ca3af;
  background: #f3f4f6;
  border-radius: 5px;
}
.image-name { color: #6b7280; font-size: 12px; margin-top: 6px; }
.toast {
  position: fixed;
  right: 20px;
  bottom: 20px;
  padding: 10px 16px;
  border-radius: 6px;
  color: #fff;
  background: #dc2626;
  z-index: 10;
}
@media (max-width: 640px) {
  select { width: 100%; min-width: 0; }
  label { width: 100%; }
}
</style>
