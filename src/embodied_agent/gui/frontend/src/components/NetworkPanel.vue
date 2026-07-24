<template>
  <div class="panel">
    <h3>{{ $t('networkPanel.title') }}</h3>
    <table v-if="interfaces.length">
      <thead>
        <tr>
          <th>{{ $t('networkPanel.iface') }}</th>
          <th>{{ $t('networkPanel.kind') }}</th>
          <th>IP</th>
          <th>{{ $t('networkPanel.netmask') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="it in interfaces" :key="it.name + it.ip" :class="{ dim: it.kind === 'virtual' }">
          <td>{{ it.name }}</td>
          <td><span class="badge" :class="it.kind">{{ $t('networkPanel.kinds.' + it.kind) }}</span></td>
          <td class="mono">{{ it.ip }}</td>
          <td class="mono">{{ it.netmask }}</td>
        </tr>
      </tbody>
    </table>
    <div v-else class="empty">{{ $t('networkPanel.empty') }}</div>
    <button class="refresh" @click="load">{{ $t('networkPanel.refresh') }}</button>
  </div>
</template>

<script>
import { api } from '../api.js'

export default {
  name: 'NetworkPanel',
  data() {
    return { interfaces: [] }
  },
  async mounted() {
    await this.load()
  },
  methods: {
    async load() {
      try {
        const res = await api.getHostIps()
        this.interfaces = res.ips || []
      } catch (e) {
        this.interfaces = []
      }
    },
  },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 8px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { padding: 4px 8px; border-bottom: 1px solid #eee; text-align: left; }
th { font-weight: 600; color: #666; }
.mono { font-family: monospace; }
.dim { opacity: .45; }
.badge { font-size: 11px; padding: 1px 8px; border-radius: 8px; }
.badge.wired { background: #dcfce7; color: #166534; }
.badge.wireless { background: #dbeafe; color: #1e40af; }
.badge.other { background: #f3f4f6; color: #374151; }
.badge.virtual { background: #f3f4f6; color: #9ca3af; }
.empty { color: #9ca3af; font-size: 13px; }
.refresh { margin-top: 8px; padding: 3px 12px; font-size: 12px; background: #e5e7eb; border: none; border-radius: 4px; cursor: pointer; }
.refresh:hover { background: #d1d5db; }
</style>
