<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="step-bar">
    <div
      v-for="(step, i) in steps"
      :key="step.id"
      class="step-chip"
      :class="chipClass(step, i)"
    >
      <span class="step-index">{{ i + 1 }}</span>
      <span class="step-label">{{ step.label }}</span>
      <span v-if="step.state === 'done'" class="step-mark">✓</span>
      <span v-else-if="step.state === 'skipped'" class="step-mark">⏭</span>
    </div>
  </div>
</template>

<script>
// 标定序列步骤条（issue #672 期 3）：按后端 sequence: [{id, label, state}] 渲染，
// label 为后端中文显示名；state 词表 pending / active / done / skipped。
export default {
  name: 'CalibrationStepBar',
  props: {
    sequence: { type: Array, default: () => [] },
    current: { type: String, default: null },
  },
  computed: {
    steps() {
      return this.sequence
    },
  },
  methods: {
    chipClass(step, index) {
      return {
        active: step.state === 'active' || step.id === this.current,
        done: step.state === 'done' && step.id !== this.current,
        skipped: step.state === 'skipped',
        first: index === 0,
      }
    },
  },
}
</script>

<style scoped>
.step-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin: 8px 0;
}
.step-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  border-radius: 12px;
  font-size: 12px;
  background: #f3f4f6;
  color: #6b7280;
  border: 1px solid #e5e7eb;
}
.step-chip.active {
  background: #dbeafe;
  color: #1e40af;
  border-color: #93c5fd;
  font-weight: 600;
}
.step-chip.done {
  background: #dcfce7;
  color: #166534;
  border-color: #86efac;
}
.step-chip.skipped {
  background: #fef9c3;
  color: #854d0e;
  border-color: #fde047;
}
.step-index {
  font-family: monospace;
  font-size: 11px;
  opacity: 0.8;
}
.step-mark {
  font-size: 11px;
}
</style>
