<template>
  <div class="panel log-panel">
    <h3>实时日志</h3>
    <div class="log-list" ref="list">
      <div v-for="(l, i) in logs" :key="i" class="log-line">
        <span class="time">{{ l.time?.slice(11, 23) }}</span>
        <span class="mod">[{{ l.module }}]</span>
        <span class="act">{{ l.action }}:</span>
        <span class="data">{{ l.data }}</span>
      </div>
    </div>
  </div>
</template>

<script>
export default {
  name: 'LogPanel',
  props: { logs: { type: Array, default: () => [] } },
  updated() { const el = this.$refs.list; if (el) el.scrollTop = el.scrollHeight },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 8px; }
.log-list { max-height: 240px; overflow-y: auto; font-family: monospace; font-size: 12px; line-height: 1.6; }
.log-line { white-space: nowrap; }
.time { color: #999; }
.mod { color: #3b82f6; font-weight: 600; }
.act { color: #666; }
.data { color: #333; }
</style>
