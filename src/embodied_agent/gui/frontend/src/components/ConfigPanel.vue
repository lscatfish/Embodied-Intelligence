<template>
  <div class="panel">
    <h3>{{ $t('configPanel.title') }} <button class="save-btn" @click="save">{{ $t('configPanel.save') }}</button></h3>
    <div class="groups-grid">
      <div v-for="(fields, group) in groups" :key="group" class="group">
        <h4>{{ $t('configPanel.groups.' + group) }}</h4>
        <div class="field" v-for="(val, key) in fields" :key="key">
          <label :title="key">{{ fieldLabel(key) }}</label>
          <select v-if="key === 'vision_backend'" v-model="form[key]">
            <option value="vm">VisionMaster</option>
            <option value="opencv">OpenCV</option>
          </select>
          <!-- 速度挡位字段统一五挡下拉（issue #138） -->
          <select v-else-if="key.startsWith('speed_gear_')" v-model="form[key]">
            <option v-for="g in SPEED_GEARS" :key="g" :value="g">{{ g }}</option>
          </select>
          <input v-else v-model="form[key]" :placeholder="String(val)" />
        </div>
      </div>
    </div>
  </div>
</template>

<script>
export default {
  name: 'ConfigPanel',
  props: { groups: { type: Object, default: () => ({}) } },
  emits: ['save'],
  data() {
    return {
      form: {},
      // AUBO 五挡速度（倍率 0.25/0.5/1.0/1.5/2.0，与 SpeedGear 枚举一致）
      SPEED_GEARS: ['VERY_SLOW', 'SLOW', 'MEDIUM', 'FAST', 'VERY_FAST'],
    }
  },
  watch: {
    groups: {
      immediate: true,
      handler(g) {
        const f = {}
        for (const fields of Object.values(g)) {
          for (const [k, v] of Object.entries(fields)) f[k] = v
        }
        this.form = f
      },
    },
  },
  methods: {
    save() { this.$emit('save', { ...this.form }) },
    // 字段名走翻译表（configPanel.keys.*），未收录的新字段回退原始 key；原始 key 始终经 title 悬停可见
    fieldLabel(key) {
      const path = 'configPanel.keys.' + key
      return this.$te(path) ? this.$t(path) : key
    },
  },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 8px; display: flex; align-items: center; gap: 12px; }
.save-btn { padding: 4px 12px; background: #22c55e; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
/* 分组卡片两列网格（issue #153），≤768px 回落单列（断点与 HomeView .row 一致） */
.groups-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 0 24px; }
@media (max-width: 768px) {
  .groups-grid { grid-template-columns: 1fr; }
}
.group { margin-bottom: 12px; }
h4 { font-size: 13px; color: #666; margin-bottom: 6px; border-bottom: 1px solid #eee; padding-bottom: 4px; }
.field { display: flex; align-items: center; gap: 8px; margin-bottom: 4px; }
.field label { width: 200px; font-size: 12px; color: #555; font-family: monospace; }
.field input { flex: 1; padding: 3px 8px; border: 1px solid #d1d5db; border-radius: 3px; font-size: 13px; }
.field select { flex: 1; padding: 3px 8px; border: 1px solid #d1d5db; border-radius: 3px; font-size: 13px; }
</style>
