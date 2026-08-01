<template>
  <section v-if="selection" class="evidence">
    <div class="evidence-head">
      <h4>{{ title }}</h4>
      <div class="tags">
        <span>解算层：{{ selection.purpose ? selection.purpose + '/' : '' }}{{ selection.layer || '—' }}</span>
        <span :class="{ bad: selection.color_profile !== 'calibrated' }">
          颜色档案：{{ selection.color_profile || '—' }}
        </span>
        <span>选择原因：{{ reasonText(selection.selection_reason) }}</span>
      </div>
    </div>

    <div class="evidence-grid">
      <div class="image-wrap">
        <template v-if="selection.image_filename">
          <img ref="image" :src="imageUrl" @load="draw" />
          <canvas ref="canvas"></canvas>
        </template>
        <div v-else class="empty">本次检测没有图像证据</div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>#</th>
              <th>结论</th>
              <th>像素中心 / 四角</th>
              <th>世界坐标 / 角度</th>
              <th>已放置距离</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="candidate in selection.candidates"
              :key="candidate.index"
              :class="{ selected: candidate.selected, excluded: candidate.excluded }"
            >
              <td>{{ candidate.index + 1 }}</td>
              <td>
                <strong>{{ candidate.selected ? '选中' : candidate.excluded ? '排除' : '未选' }}</strong>
                <div>{{ reasonText(candidate.reason) }}</div>
              </td>
              <td class="mono">
                <template v-if="candidate.pixel">
                  ({{ fixed(candidate.pixel.center_u, 1) }}, {{ fixed(candidate.pixel.center_v, 1) }})
                  <div class="corners">{{ cornersText(candidate.pixel.corners_px) }}</div>
                </template>
                <template v-else>—</template>
              </td>
              <td class="mono">
                ({{ fixed(candidate.object.x * 1000, 1) }}, {{ fixed(candidate.object.y * 1000, 1) }}) mm
                <div>{{ fixed(candidate.object.angle, 1) }}°</div>
              </td>
              <td class="mono">
                {{ candidate.distance_to_placed_m == null
                  ? '—'
                  : `${fixed(candidate.distance_to_placed_m * 1000, 1)} mm` }}
              </td>
            </tr>
            <tr v-if="!selection.candidates.length">
              <td colspan="5" class="empty">没有检出候选</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </section>
</template>

<script>
export default {
  name: 'SelectionEvidencePanel',
  props: {
    title: { type: String, required: true },
    selection: { type: Object, default: null },
  },
  computed: {
    imageUrl() {
      return `/api/images/${encodeURIComponent(this.selection.image_filename)}`
    },
  },
  watch: {
    selection: {
      deep: true,
      handler() { this.$nextTick(this.draw) },
    },
  },
  methods: {
    fixed(value, digits) {
      return Number(value || 0).toFixed(digits)
    },
    cornersText(corners) {
      if (!corners || !corners.length) return '四角：—'
      return `四角：${corners.map(([x, y]) => `(${this.fixed(x, 0)},${this.fixed(y, 0)})`).join(' ')}`
    },
    reasonText(reason) {
      return {
        near_placed_object: '靠近会话内已放置物块',
        nearest_mapped_hint: '最接近建图基准',
        first_available: '首个可用候选',
        not_selected: '有更优候选',
        not_found: '未检出',
        all_candidates_near_placed: '全部候选均属于已放置物块',
      }[reason] || reason || '—'
    },
    draw() {
      const image = this.$refs.image
      const canvas = this.$refs.canvas
      if (!image || !canvas || !image.naturalWidth) return
      const width = image.clientWidth
      const height = image.clientHeight
      canvas.width = width
      canvas.height = height
      const sx = width / image.naturalWidth
      const sy = height / image.naturalHeight
      const context = canvas.getContext('2d')
      context.clearRect(0, 0, width, height)
      for (const candidate of this.selection.candidates || []) {
        const corners = candidate.pixel && candidate.pixel.corners_px
        if (!corners || corners.length !== 4) continue
        const color = candidate.selected ? '#16a34a' : candidate.excluded ? '#dc2626' : '#f59e0b'
        context.beginPath()
        corners.forEach(([x, y], index) => {
          if (index === 0) context.moveTo(x * sx, y * sy)
          else context.lineTo(x * sx, y * sy)
        })
        context.closePath()
        context.strokeStyle = color
        context.lineWidth = 3
        context.stroke()
        context.fillStyle = `${color}22`
        context.fill()
        context.fillStyle = color
        context.font = 'bold 14px monospace'
        context.fillText(`#${candidate.index + 1}`, corners[0][0] * sx + 4, corners[0][1] * sy + 16)
      }
    },
  },
}
</script>

<style scoped>
.evidence { border-top: 1px solid #e5e7eb; padding-top: 14px; margin-top: 14px; }
.evidence-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; }
h4 { margin: 0; font-size: 14px; }
.tags { display: flex; gap: 6px; flex-wrap: wrap; justify-content: flex-end; }
.tags span { background: #f3f4f6; border-radius: 999px; padding: 3px 8px; font-size: 11px; color: #4b5563; }
.tags .bad { color: #b91c1c; background: #fee2e2; }
.evidence-grid { display: grid; grid-template-columns: minmax(260px, .85fr) minmax(460px, 1.4fr); gap: 14px; margin-top: 10px; }
.image-wrap { position: relative; min-height: 180px; background: #f3f4f6; border-radius: 6px; overflow: hidden; }
.image-wrap img { display: block; width: 100%; height: auto; }
.image-wrap canvas { position: absolute; inset: 0; pointer-events: none; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 12px; }
th, td { border-bottom: 1px solid #e5e7eb; padding: 7px; text-align: left; vertical-align: top; }
tr.selected { background: #f0fdf4; }
tr.excluded { background: #fef2f2; color: #991b1b; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.corners { color: #6b7280; max-width: 300px; white-space: normal; margin-top: 3px; }
.empty { color: #9ca3af; text-align: center; padding: 48px 12px; }
@media (max-width: 900px) {
  .evidence-grid { grid-template-columns: 1fr; }
  .evidence-head { flex-direction: column; }
  .tags { justify-content: flex-start; }
}
</style>
