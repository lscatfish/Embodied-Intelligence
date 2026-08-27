<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="service-status" :title="$t('serviceStatus.title')">
    <span
      v-for="item in items" :key="item.name"
      class="svc" :class="item.ok ? 'ok' : 'fail'"
      :title="item.name + ': ' + (item.msg || '')"
    >
      <span class="dot"></span>{{ labelOf(item.name) }}
    </span>
  </div>
</template>

<script>
import { api } from '../api.js'
import socket from '../socket.js'
import { SerialPoller } from '../serial_poller.js'

const POLL_INTERVAL_MS = 5000
// 后端服务名 → i18n key（后端 name 即中文名，这里做语言映射）
const NAME_KEYS = {
  '机器人': 'robot',
  '视觉': 'vision',
  '语音': 'speech',
  'EAI_BOX': 'eaiBox',
  '大模型': 'ai',
}

export default {
  name: 'ServiceStatusBar',
  data() {
    return {
      items: [],
      _poller: null,
      _onHealthSnapshot: null,
    }
  },
  mounted() {
    this._onHealthSnapshot = (data) => { this.items = data.items || [] }
    socket.on('health.snapshot', this._onHealthSnapshot)
    this._poller = new SerialPoller(
      (signal) => api.getServiceStatus({ signal }),
      { intervalMs: POLL_INTERVAL_MS, onResult: (res) => { this.items = res.items || [] } },
    )
    this._poller.start()
  },
  beforeUnmount() {
    this._poller?.stop()
    socket.off('health.snapshot', this._onHealthSnapshot)
  },
  methods: {
    labelOf(name) {
      const key = NAME_KEYS[name]
      return key ? this.$t('serviceStatus.services.' + key) : name
    },
    async refresh() {
      return this._poller?.refresh()
    },
  },
}
</script>

<style scoped>
.service-status { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.svc {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 999px;
  white-space: nowrap;
  cursor: default;
}
.svc.ok { background: #dcfce7; color: #166534; }
.svc.fail { background: #fee2e2; color: #991b1b; }
.dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; }
.svc.ok .dot { background: #22c55e; }
.svc.fail .dot { background: #ef4444; }
</style>
