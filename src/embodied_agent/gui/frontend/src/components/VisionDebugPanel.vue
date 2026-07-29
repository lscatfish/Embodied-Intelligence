<template>
  <div class="panel">
    <h3>
      {{ $t('debugView.vision.title') }}
      <span class="badge" :class="probeOk === null ? '' : probeOk ? 'ok' : 'fail'">{{ probeText }}</span>
    </h3>

    <div class="actions">
      <button @click="probe" :disabled="loading">{{ $t('debugView.vision.probe') }}</button>
      <button class="primary" @click="capture" :disabled="loading">{{ $t('debugView.vision.capture') }}</button>
    </div>

    <div class="colors">
      <select v-model="waypoint" class="wp-select" :title="$t('debugView.vision.waypoint')">
        <option :value="null">{{ $t('debugView.vision.noWaypoint') }}</option>
        <option v-for="z in calibZones" :key="z.key" :value="z.key">{{ z.label }}</option>
      </select>
      <button
        v-for="c in colors" :key="c.zh"
        class="color-btn" :style="{ background: c.css }"
        :disabled="loading"
        @click="detect(c.en)"
      >{{ $t('debugView.vision.colors.' + c.zh) }}</button>
    </div>

    <p v-if="message" class="msg" :class="message.ok ? 'ok' : 'fail'">{{ message.text }}</p>
    <p v-if="detectResult && detectResult.color_profile === 'default'" class="msg warn">
      {{ $t('debugView.vision.defaultProfileTip') }}
    </p>

    <table v-if="detectResult" class="result-table">
      <thead>
        <tr><th>#</th><th>x (mm)</th><th>y (mm)</th><th>{{ $t('debugView.vision.angle') }}</th></tr>
      </thead>
      <tbody>
        <tr v-for="(o, i) in detectResult.objects" :key="i">
          <td>{{ i + 1 }}</td><td>{{ o.x.toFixed(3) }}</td><td>{{ o.y.toFixed(3) }}</td><td>{{ o.angle.toFixed(3) }}</td>
        </tr>
        <tr v-if="!detectResult.objects.length">
          <td colspan="4" class="empty">{{ $t('debugView.vision.notFound') }}</td>
        </tr>
      </tbody>
    </table>

    <div v-if="capturedUrl" class="capture-result">
      <p class="cap-name">{{ capturedFile }}</p>
      <img :src="capturedUrl" :alt="capturedFile" />
    </div>
  </div>
</template>

<script>
import { api } from '../api.js'

export default {
  name: 'VisionDebugPanel',
  data() {
    return {
      loading: false,
      probeOk: null,
      message: null,
      detectResult: null,
      capturedFile: '',
      capturedUrl: '',
      waypoint: null,
      calibZones: [],
      colors: [
        { zh: '红', en: 'RED', css: '#ef4444' }, { zh: '橙', en: 'ORANGE', css: '#f97316' }, { zh: '黄', en: 'YELLOW', css: '#eab308' },
        { zh: '绿', en: 'GREEN', css: '#22c55e' }, { zh: '蓝', en: 'BLUE', css: '#3b82f6' }, { zh: '紫', en: 'PURPLE', css: '#a855f7' },
      ],
    }
  },
  async mounted() {
    // 观察位选择（颜色档案按观察位生效）：只列需要标定的拍照区
    try {
      const res = await api.getZones()
      this.calibZones = (res.zones || []).filter((z) => z.needs_calibration)
    } catch { this.calibZones = [] }
  },
  computed: {
    probeText() {
      if (this.probeOk === null) return this.$t('debugView.vision.unchecked')
      return this.probeOk ? this.$t('debugView.vision.online') : this.$t('debugView.vision.offline')
    },
  },
  methods: {
    show(ok, text) { this.message = { ok, text } },
    async probe() {
      this.loading = true
      try {
        const res = await api.debugVisionProbe()
        this.probeOk = !!res.ok
        this.show(!!res.ok, res.msg || '')
      } catch (e) { this.probeOk = false; this.show(false, String(e)) }
      finally { this.loading = false }
    },
    async detect(color) {
      this.loading = true
      this.detectResult = null
      try {
        const res = await api.debugVisionDetect(color, this.waypoint)
        if (res.ok) {
          this.detectResult = res
          this.show(true, this.$t('debugView.vision.detectOk', { n: res.objects.length, color: res.color }))
        } else {
          this.show(false, res.detail || res.msg || this.$t('debugView.vision.failed'))
        }
      } catch (e) { this.show(false, String(e)) }
      finally { this.loading = false }
    },
    async capture() {
      this.loading = true
      try {
        const res = await api.debugVisionCapture()
        if (res.ok) {
          this.capturedFile = res.filename
          // 不带缓存破除参数：/api/images 支持 ETag 条件请求（304），
          // 内容没变浏览器自动用缓存，变了自动拉新--不依赖文件名唯一性
          this.capturedUrl = `/api/images/${res.filename}`
          this.show(true, this.$t('debugView.vision.captureOk'))
        } else {
          this.show(false, res.detail || this.$t('debugView.vision.failed'))
        }
      } catch (e) { this.show(false, String(e)) }
      finally { this.loading = false }
    },
  },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 10px; display: flex; align-items: center; gap: 12px; }
.badge { font-size: 12px; padding: 2px 8px; border-radius: 999px; font-weight: normal; background: #f3f4f6; color: #6b7280; }
.badge.ok { background: #dcfce7; color: #166534; }
.badge.fail { background: #fee2e2; color: #991b1b; }
.actions { display: flex; gap: 8px; margin-bottom: 10px; }
.actions button { padding: 5px 14px; background: #3b82f6; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
.actions button.primary { background: #16a34a; }
.actions button:disabled { opacity: .5; cursor: not-allowed; }
.colors { display: flex; gap: 8px; margin-bottom: 10px; flex-wrap: wrap; }
.color-btn { padding: 5px 16px; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
.color-btn:disabled { opacity: .5; cursor: not-allowed; }
.msg { font-size: 13px; margin-bottom: 8px; }
.msg.ok { color: #166534; }
.msg.fail { color: #991b1b; }
.msg.warn { color: #92400e; }
.wp-select { padding: 4px 8px; font-size: 13px; }
.result-table { border-collapse: collapse; font-size: 13px; margin-bottom: 10px; }
.result-table th, .result-table td { border: 1px solid #e5e7eb; padding: 4px 12px; text-align: left; }
.result-table th { background: #f9fafb; }
.result-table .empty { color: #6b7280; text-align: center; }
.capture-result .cap-name { font-size: 12px; color: #555; margin-bottom: 4px; font-family: monospace; }
.capture-result img { max-width: 480px; border-radius: 4px; border: 1px solid #e5e7eb; }
</style>
