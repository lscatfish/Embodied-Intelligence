<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="panel">
    <h3>{{ $t('precheckPanel.title') }} <button class="run-btn" @click="$emit('run')">{{ $t('precheckPanel.run') }}</button></h3>
    <div class="items">
      <span v-for="item in items" :key="item.name" :class="['item', item.ok ? 'ok' : 'fail']" :title="item.msg">
        {{ item.ok ? '✓' : '✗' }} {{ item.name }}
        <small v-if="item.msg" class="msg">{{ item.msg }}</small>
      </span>
      <span v-if="!items.length" class="empty">{{ $t('precheckPanel.empty') }}</span>
    </div>
  </div>
</template>

<script>
export default {
  name: 'PrecheckPanel',
  props: { items: { type: Array, default: () => [] } },
  emits: ['run'],
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 8px; display: flex; align-items: center; gap: 12px; }
.run-btn { padding: 4px 12px; background: #3b82f6; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
.items { display: flex; flex-wrap: wrap; gap: 10px; }
.item { font-size: 13px; padding: 4px 10px; border-radius: 4px; display: flex; flex-direction: column; }
.item small.msg { font-size: 11px; opacity: .85; margin-top: 2px; font-weight: normal; }
.item.ok { background: #dcfce7; color: #166534; }
.item.fail { background: #fee2e2; color: #991b1b; }
.empty { color: #999; font-size: 13px; }
</style>
