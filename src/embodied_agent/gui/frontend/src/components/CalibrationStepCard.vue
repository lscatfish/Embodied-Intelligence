<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="step-card">
    <div class="row">
      <span class="phase-tag">{{ step.label }}</span>
      <span v-if="hint" class="dim">{{ hint }}</span>
    </div>
    <!-- 特化插槽：当前步骤的专属控件（jog 排 / 双触按钮 / 扫点进度等） -->
    <slot name="controls"></slot>
    <div class="row">
      <button v-if="confirmText" class="primary" :disabled="busy" @click="$emit('confirm')">
        {{ confirmText }}
      </button>
      <button v-if="skippable && skipText" :disabled="busy" @click="$emit('skip')">
        {{ skipText }}
      </button>
      <slot name="actions"></slot>
    </div>
  </div>
</template>

<script>
// 标定通用步骤卡片（issue #672 期 3）：由当前步骤（sequence 聚合 + step view）驱动，
// 确认/跳过按钮语义通用，步骤专属控件经 #controls / #actions 插槽特化。
export default {
  name: 'CalibrationStepCard',
  props: {
    step: { type: Object, required: true },  // {id, label, state}
    skippable: { type: Boolean, default: false },
    confirmText: { type: String, default: '' },  // 空 = 不渲染确认按钮（控件全部走插槽）
    skipText: { type: String, default: '' },
    hint: { type: String, default: '' },
    busy: { type: Boolean, default: false },
  },
  emits: ['confirm', 'skip'],
}
</script>

<style scoped>
.step-card {
  margin-top: 8px;
  padding: 10px;
  background: #f8fafc;
  border-radius: 6px;
}
.row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 8px 0; }
button { padding: 4px 12px; font-size: 13px; border: none; border-radius: 4px; background: #e5e7eb; cursor: pointer; }
button:hover { background: #d1d5db; }
button:disabled { opacity: .5; cursor: not-allowed; }
button.primary { background: #2563eb; color: #fff; }
button.primary:hover { background: #1d4ed8; }
.dim { color: #9ca3af; font-size: 13px; }
.phase-tag { padding: 2px 8px; background: #dbeafe; color: #1e40af; border-radius: 10px; font-size: 12px; }
</style>
