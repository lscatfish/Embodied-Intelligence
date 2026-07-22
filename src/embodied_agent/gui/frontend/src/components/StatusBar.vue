<template>
  <div class="panel status-bar">
    <div class="state-badge" :class="state">{{ stateLabel }}</div>
  </div>
</template>

<script>
const LABELS = { idle: '等待唤醒', waiting: '等待指令', task1: '执行任务一', task2: '执行任务二', error: '异常', all_done: '全部完成' }
export default {
  name: 'StatusBar',
  props: { state: { type: String, default: 'idle' } },
  computed: { stateLabel() { return LABELS[this.state] || this.state } },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
.state-badge { display: inline-block; padding: 4px 12px; border-radius: 4px; font-weight: 600; font-size: 14px; }
.state-badge.idle { background: #e5e7eb; }
.state-badge.waiting { background: #fef3c7; color: #92400e; }
.state-badge.task1, .state-badge.task2 { background: #dbeafe; color: #1e40af; }
.state-badge.error { background: #fee2e2; color: #991b1b; }
.state-badge.all_done { background: #dcfce7; color: #166534; }
</style>
