<template>
  <div class="panel status-bar">
    <div class="state-badge" :class="state">{{ stateLabel }}</div>
  </div>
</template>

<script>
const LABELS = {
  idle: 'idle',
  waiting: 'waiting',
  task1: 'task1',
  task2: 'task2',
  color_recognition_debug: 'color_recognition_debug',
  error: 'error',
  all_done: 'all_done',
}
export default {
  name: 'StatusBar',
  props: { state: { type: String, default: 'idle' } },
  computed: { stateLabel() { return this.$t('status.' + (LABELS[this.state] || this.state)) } },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
.state-badge { display: inline-block; padding: 4px 12px; border-radius: 4px; font-weight: 600; font-size: 14px; }
.state-badge.idle { background: #e5e7eb; }
.state-badge.waiting { background: #fef3c7; color: #92400e; }
.state-badge.task1, .state-badge.task2, .state-badge.color_recognition_debug { background: #dbeafe; color: #1e40af; }
.state-badge.error { background: #fee2e2; color: #991b1b; }
.state-badge.all_done { background: #dcfce7; color: #166534; }
</style>
