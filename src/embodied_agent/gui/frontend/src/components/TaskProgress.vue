<template>
  <div class="panel" v-if="total > 0">
    <h3>{{ $t('taskProgress.title') }}</h3>
    <div class="bar"><div class="fill" :style="{ width: pct + '%' }"></div></div>
    <p>{{ step }}/{{ total }} {{ info }}</p>
  </div>
</template>

<script>
export default {
  name: 'TaskProgress',
  props: { step: Number, total: Number, info: String },
  computed: { pct() { return this.total ? Math.round(this.step / this.total * 100) : 0 } },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 8px; }
.bar { height: 8px; background: #e5e7eb; border-radius: 4px; overflow: hidden; }
.fill { height: 100%; background: #3b82f6; transition: width .3s; }
p { margin-top: 6px; font-size: 13px; color: #666; }
</style>
