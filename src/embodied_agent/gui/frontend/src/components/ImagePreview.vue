<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <section class="image-workspace">
    <header :class="['activity-bar', activityTone]">
      <span class="activity-mark" aria-hidden="true"></span>
      <div class="activity-copy">
        <span class="activity-label">{{ $t('imagePreview.activity.title') }}</span>
        <strong>{{ activityHeadline }}</strong>
        <span v-if="activityMeta" class="activity-meta">{{ activityMeta }}</span>
        <span v-if="activitySubstepText" class="activity-substep">{{ activitySubstepText }}</span>
        <span v-if="lastResultText" class="activity-result">{{ lastResultText }}</span>
      </div>
      <span v-if="catalogError" class="catalog-error-badge" :title="catalogErrorMsg">{{ $t('imagePreview.catalogError') }}</span>
      <div v-if="activityProgress !== null" class="activity-progress" aria-hidden="true">
        <span :style="{ width: activityProgress + '%' }"></span>
      </div>
    </header>
    <div v-if="!session" class="empty workspace-empty">{{ $t('imagePreview.waitingForCapture') }}</div>
    <template v-else>
      <div class="viewer">
        <div v-if="selected" class="media" @click="zoomed = true">
          <img ref="image" :src="imageUrl" @load="onImageLoad" @error="onImageError" />
          <canvas ref="canvas"></canvas>
          <span v-if="imageError" class="image-error">{{ $t('imagePreview.imageUnavailable') }}</span>
        </div>
        <div v-else class="empty">{{ $t('imagePreview.waitingForCapture') }}</div>
      </div>
      <aside class="history">
        <div class="history-head"><h3>{{ $t('imagePreview.historyTitle') }}</h3><button v-if="!followLatest" @click="follow">{{ $t('imagePreview.backToLatest') }}</button></div>
        <button v-for="record in records" :key="record.record_id" :class="['record', { active: record.record_id === selectedId }]" @click="select(record.record_id)">
          <b>#{{ record.sequence }} {{ record.stage.label }}</b><span>{{ formatTime(record.captured_at) }} · {{ $t('imagePreview.detectionCount', { count: record.detection_count }) }} · {{ status(record) }}</span>
        </button>
        <div v-if="newCount" class="new-notice">{{ $t('imagePreview.newPhotos', { count: newCount }) }}</div>
        <div v-if="selected" class="details"><b>{{ selected.stage.label }}</b><span v-if="!selected.overlay_available">{{ $t('imagePreview.noOverlay') }}</span><span v-for="item in selected.detections" :key="item.candidate_id || item.center_u + ':' + item.center_v">{{ detectionColor(item) }}·{{ selectionLabel(item.selection) }} ({{ item.center_u.toFixed(0) }}, {{ item.center_v.toFixed(0) }}) {{ item.area.toFixed(0) }}px² {{ item.angle_deg.toFixed(1) }}°</span></div>
      </aside>
    </template>
    <div v-if="zoomed && selected" class="zoom" @click="zoomed = false"><div class="zoom-media" @click.stop><img ref="zoomImage" :src="imageUrl" @load="drawZoom" /><canvas ref="zoomCanvas"></canvas></div></div>
  </section>
</template>

<script>
import { drawDetectionPolygon, drawOutlinedLabel } from '../utils/canvasOverlay.js'
import { colorCatalogState, loadColorCatalog } from '../stores/colorCatalog.js'

const TERMINAL_TONES = { completed: 'success', failed: 'error', stopped: 'warning' }
const ASSEMBLY_STEP_CODES = new Set([
  'starting_assembly_step',
  'moving_to_target_observation',
  'locating_tray',
  'observing_board',
  'moving_to_source_observation',
  'locating_block',
  'picking_block',
  'placing_block',
  'moving_to_placement_check',
  'checking_placement',
])
export default {
  name: 'ImagePreview',
  props: { session: { type: Object, default: null } },
  data: () => ({ selectedId: null, followLatest: true, newCount: 0, zoomed: false, imageError: false }),
  computed: {
    records() { return this.session ? this.session.records || [] : [] },
    selected() { return this.records.find((record) => record.record_id === this.selectedId) || this.records.at(-1) || null },
    imageUrl() { return this.selected ? `${this.selected.image_url}?v=${this.selected.revision}` : '' },
    activity() { return this.session?.activity || { code: 'waiting', params: {}, step: null, total: null, last_result: null } },
    activityTone() { return TERMINAL_TONES[this.activity.code] || 'active' },
    catalogError() { return colorCatalogState().error !== null },
    catalogErrorMsg() { const err = colorCatalogState().error; return err ? String(err.message || err) : '' },
    // 中文色名 → 展示纯色（#1812：消费统一 catalog，不复制第二套业务色表）
    colorByZh() {
      return Object.fromEntries(colorCatalogState().colors.map((c) => [c.zh, c.display_hex]))
    },
    // 中文色名 → locale 键（en 小写；catalog 未加载时为空，colorName 回退原值）
    colorKeyByZh() {
      return Object.fromEntries(colorCatalogState().colors.map((c) => [c.zh, c.en.toLowerCase()]))
    },
    activityParams() {
      const params = this.activity.params || {}
      return {
        ...params,
        block_color: this.colorName(params.block_color),
        target_color: this.colorName(params.target_color),
        task: this.taskName,
      }
    },
    taskName() { return this.$t(`imagePreview.activity.tasks.${this.session?.task_kind || 'task'}`) },
    activityText() {
      const base = `imagePreview.activity.steps.${this.activity.code}`
      const blockKey = `${base}_block`
      const key = this.activity.params.target_kind === 'block' && this.$te(blockKey) ? blockKey : base
      return this.$te(key) ? this.$t(key, this.activityParams) : this.$t('imagePreview.activity.steps.working')
    },
    hasAssemblyInstruction() {
      const params = this.activity.params || {}
      return this.session?.task_kind === 'task2'
        && ASSEMBLY_STEP_CODES.has(this.activity.code)
        && Boolean(params.block_color && params.target_color)
    },
    activityHeadline() {
      if (!this.hasAssemblyInstruction) return this.activityText
      const isBlock = this.activity.params.target_kind === 'block'
      const key = isBlock
        ? 'imagePreview.activity.currentBlockInstruction'
        : 'imagePreview.activity.currentInstruction'
      return this.$t(key, this.activityParams)
    },
    activitySubstepText() {
      if (!this.hasAssemblyInstruction) return ''
      return this.$t('imagePreview.activity.currentSubstep', { action: this.activityText })
    },
    activityMeta() {
      if (this.activity.step && this.activity.total) {
        return this.$t('imagePreview.activity.instructionProgress', { step: this.activity.step, total: this.activity.total })
      }
      if (this.activity.total) return this.$t('imagePreview.activity.plannedTotal', { total: this.activity.total })
      return ''
    },
    activityProgress() {
      if (!this.activity.step || !this.activity.total) return null
      return Math.min(100, Math.round(this.activity.step / this.activity.total * 100))
    },
    lastResultText() {
      const result = this.activity.last_result
      if (!result) return ''
      const key = `imagePreview.activity.results.${result.code}`
      if (!this.$te(key)) return ''
      const params = result.params || {}
      return this.$t(key, {
        ...params,
        block_color: this.colorName(params.block_color),
        target_color: this.colorName(params.target_color),
      })
    },
  },
  watch: {
    imageUrl() { this.imageError = false },
    records: { deep: true, handler(records, previous) { const latest = records.at(-1); if (!latest) return; if (this.followLatest || !this.selectedId) this.selectedId = latest.record_id; else if (!previous || latest.record_id !== previous.at(-1)?.record_id) this.newCount += 1; this.$nextTick(this.draw) } },
  },
  mounted() { window.addEventListener('resize', this.draw); loadColorCatalog() },
  beforeUnmount() { window.removeEventListener('resize', this.draw) },
  methods: {
    select(id) { this.selectedId = id; this.followLatest = false; this.newCount = 0; this.imageError = false },
    follow() { const latest = this.records.at(-1); if (latest) this.selectedId = latest.record_id; this.followLatest = true; this.newCount = 0; this.imageError = false },
    formatTime(value) { return new Date(value).toLocaleTimeString() },
    status(record) {
      const key = `imagePreview.status.${record.status}`
      return this.$te(key) ? this.$t(key) : record.status
    },
    selectionLabel(value) {
      const key = `imagePreview.selection.${value}`
      return this.$te(key) ? this.$t(key) : this.$t('imagePreview.selection.candidate')
    },
    detectionColor(item) {
      const stage = this.selected?.stage || {}
      return item.color || stage.color || stage.block_color || stage.target_color || this.$t('imagePreview.detectionTarget')
    },
    colorName(value) {
      if (!value) return ''
      const key = this.colorKeyByZh[value]
      return key ? this.$t(`imagePreview.activity.colors.${key}`) : value
    },
    onImageLoad() { this.imageError = false; this.draw() },
    onImageError() { this.imageError = true },
    draw() { this.drawOn(this.$refs.image, this.$refs.canvas) },
    drawZoom() { this.drawOn(this.$refs.zoomImage, this.$refs.zoomCanvas) },
    drawOn(image, canvas) {
      if (!image || !canvas || !this.selected || !image.naturalWidth) return
      const rect = image.getBoundingClientRect(); canvas.width = rect.width; canvas.height = rect.height; canvas.style.width = `${rect.width}px`; canvas.style.height = `${rect.height}px`
      const ctx = canvas.getContext('2d'); ctx.clearRect(0, 0, canvas.width, canvas.height); const sx = rect.width / image.naturalWidth; const sy = rect.height / image.naturalHeight
      for (const item of this.selected.detections || []) {
        const corners = item.corners_px
        if (!corners || corners.length !== 4) continue
        const selected = item.selection === 'selected'
        const excluded = item.selection === 'excluded'
        const displayColor = this.detectionColor(item)
        // 目录未加载/未知色回退中性灰（#1812：不回退手写九色表）
        const color = excluded ? '#6b7280' : (this.colorByZh[displayColor] || '#64748b')
        drawDetectionPolygon(ctx, corners, {
          scaleX: sx,
          scaleY: sy,
          strokeStyle: color,
          lineWidth: selected ? 5 : 3,
          lineDash: excluded ? [8, 5] : [],
          outlineStyle: '#ffffff',
          outlineWidth: 1.5,
        })
        drawOutlinedLabel(
          ctx,
          `${displayColor}·${this.selectionLabel(item.selection)}`,
          corners[0][0] * sx + 5,
          Math.max(17, corners[0][1] * sy + 17),
          { font: 'bold 13px sans-serif', outlineWidth: 4 },
        )
      }
    },
  },
}
</script>

<style scoped>
.image-workspace { --workspace-height: clamp(430px, 62vh, 584px); display: grid; grid-template-columns: minmax(0, 7fr) minmax(260px, 3fr); grid-template-rows: auto minmax(0, 1fr); height: var(--workspace-height); background: #fff; border: 1px solid #e5e7eb; border-radius: 6px; overflow: hidden; }
.activity-bar { grid-column: 1 / -1; display: flex; align-items: center; gap: 12px; min-width: 0; min-height: 70px; padding: 11px 16px; border-bottom: 1px solid #e5e7eb; background: #fff; }.activity-mark { flex: 0 0 auto; width: 10px; height: 10px; border-radius: 50%; background: #2563eb; }.activity-copy { display: flex; flex: 1; min-width: 0; align-items: baseline; gap: 8px; flex-wrap: wrap; }.activity-label { flex-basis: 100%; color: #64748b; font-size: 12px; }.activity-copy strong { min-width: 0; font-size: 15px; line-height: 1.35; overflow-wrap: anywhere; }.activity-meta { color: #475569; font-size: 12px; }.catalog-error-badge { flex: 0 0 auto; font-size: 11px; color: #991b1b; background: #fee2e2; border-radius: 4px; padding: 2px 8px; }.activity-substep { flex-basis: 100%; color: #334155; font-size: 13px; line-height: 1.35; overflow-wrap: anywhere; }.activity-result { flex-basis: 100%; color: #92400e; font-size: 12px; line-height: 1.35; }.activity-progress { flex: 0 0 160px; height: 6px; overflow: hidden; border-radius: 3px; background: #e5e7eb; }.activity-progress span { display: block; height: 100%; background: #2563eb; transition: width .3s; }.activity-bar.success .activity-mark, .activity-bar.success .activity-progress span { background: #16a34a; }.activity-bar.warning .activity-mark, .activity-bar.warning .activity-progress span { background: #d97706; }.activity-bar.error .activity-mark, .activity-bar.error .activity-progress span { background: #dc2626; }.activity-bar.error .activity-copy strong { color: #991b1b; }.workspace-empty { grid-column: 1 / -1; }.viewer { display: flex; align-items: center; justify-content: center; min-width: 0; min-height: 0; overflow: hidden; padding: 12px; background: #f8fafc; }.media { position: relative; max-width: 100%; cursor: zoom-in; }.media img { display: block; max-width: 100%; max-height: calc(var(--workspace-height) - 106px); object-fit: contain; }.media canvas { position: absolute; inset: 0; pointer-events: none; }.history { min-height: 0; overflow-y: auto; border-left: 1px solid #e5e7eb; padding: 12px; }.history-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 8px; }.history h3 { font-size: 14px; }.history button { border: 1px solid #d1d5db; background: #fff; border-radius: 4px; padding: 4px 8px; cursor: pointer; }.record { display: flex; width: 100%; text-align: left; flex-direction: column; gap: 3px; margin-bottom: 6px; font-size: 12px; }.record.active { border-color: #2563eb; background: #eff6ff; }.record span, .details span { color: #64748b; }.details { display: flex; flex-direction: column; gap: 5px; margin-top: 12px; padding-top: 10px; border-top: 1px solid #e5e7eb; font-size: 12px; }.new-notice { color: #1d4ed8; font-size: 12px; padding: 6px 0; }.empty { display: flex; min-height: 240px; align-items: center; justify-content: center; color: #94a3b8; }.image-error { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; color: #991b1b; background: #fee2e2cc; }.zoom { position: fixed; inset: 0; z-index: 10; display: flex; align-items: center; justify-content: center; padding: 24px; background: #000b; }.zoom-media { position: relative; max-width: 100%; max-height: 100%; }.zoom img { display: block; max-width: calc(100vw - 48px); max-height: calc(100vh - 48px); }.zoom canvas { position: absolute; inset: 0; pointer-events: none; }
@media (max-width: 768px) { .image-workspace { grid-template-columns: 1fr; grid-template-rows: auto auto auto; height: auto; min-height: 430px; }.activity-bar { align-items: flex-start; flex-wrap: wrap; }.activity-progress { flex-basis: 100%; }.history { border-left: 0; border-top: 1px solid #e5e7eb; max-height: 280px; }.media img { max-height: 360px; } }
</style>
