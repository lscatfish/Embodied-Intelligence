<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="logs-page">
    <div class="toolbar">
      <router-link to="/" class="back-link">← {{ $t('logsPage.back') }}</router-link>
      <h2>{{ $t('logViewer.title') }}</h2>
    </div>
    <LogViewer />
  </div>
</template>

<script>
import LogViewer from '../components/LogViewer.vue'

export default {
  name: 'LogsView',
  components: { LogViewer },
}
</script>

<style scoped>
.logs-page { display: flex; flex-direction: column; gap: 12px; }
.toolbar { display: flex; align-items: center; gap: 12px; }
.back-link { color: #3b82f6; text-decoration: none; font-size: 14px; }
.back-link:hover { text-decoration: underline; }
h2 { font-size: 16px; margin: 0; }
</style>
