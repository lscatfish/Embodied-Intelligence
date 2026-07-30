<template>
  <div class="panel">
    <h3>
      {{ $t('speechServicePanel.title') }}
      <span class="badge" :class="statusBadgeClass">{{ statusText }}</span>
    </h3>

    <!-- 分布式模式：显示 AI 盒子连接状态 -->
    <template v-if="mode === 'distributed'">
      <div class="field">
        <label>{{ $t('speechServicePanel.mode') }}</label>
        <input :value="$t('speechServicePanel.modeDistributed')" readonly />
      </div>
      <div class="field">
        <label>{{ $t('speechServicePanel.listenAddr') }}</label>
        <input :value="listenAddr" readonly />
      </div>
      <div class="field">
        <label>{{ $t('speechServicePanel.boxStatus') }}</label>
        <input :value="boxConnected ? $t('speechServicePanel.boxConnected') : $t('speechServicePanel.boxDisconnected')" readonly />
      </div>
      <p class="hint">{{ $t('speechServicePanel.distributedHint') }}</p>
    </template>

    <!-- 本地模式：保持原有 PC 语音服务管理 -->
    <template v-else>
      <div class="field">
        <label>{{ $t('speechServicePanel.url') }}</label>
        <input :value="speechUrl" readonly />
      </div>
      <div class="field">
        <label>{{ $t('speechServicePanel.wakeupEngine') }}</label>
        <select v-model="wakeupEngine" :disabled="loading">
          <option value="azure">{{ $t('speechServicePanel.engineAzure') }}{{ readiness.azure ? '' : $t('speechServicePanel.modelMissing') }}</option>
          <option value="oww">{{ $t('speechServicePanel.engineOww') }}{{ readiness.oww ? '' : $t('speechServicePanel.modelMissing') }}</option>
        </select>
        <button class="save-btn" @click="saveEngine" :disabled="loading || wakeupEngine === savedEngine">{{ $t('speechServicePanel.save') }}</button>
      </div>
      <div class="actions">
        <button class="start-btn" @click="start" :disabled="loading || status.running">{{ $t('speechServicePanel.start') }}</button>
        <button class="stop-btn" @click="stop" :disabled="loading || !status.running">{{ $t('speechServicePanel.stop') }}</button>
        <button @click="loadStatus" :disabled="loading">{{ $t('speechServicePanel.refresh') }}</button>
      </div>
    </template>

    <p v-if="message" class="msg" :class="message.ok ? 'ok' : 'fail'">{{ message.text }}</p>
  </div>
</template>

<script>
import { api } from '../api.js'

const POLL_INTERVAL_MS = 5000

export default {
  name: 'SpeechServicePanel',
  data() {
    return {
      mode: 'distributed',
      listenAddr: '',
      boxConnected: false,
      speechUrl: '',
      status: { running: false, reachable: false, ready: false, url: '', msg: '' },
      loading: false,
      message: null,
      wakeupEngine: 'azure',
      savedEngine: 'azure',
      readiness: { azure: true, oww: true },
      _timer: null,
    }
  },
  async mounted() {
    await this.loadConfig()
    await this.loadStatus()
    if (this.mode === 'distributed') {
      await this.loadDistributedStatus()
      this._timer = setInterval(this.loadDistributedStatus, POLL_INTERVAL_MS)
    } else {
      await this.loadSpeechEnv()
    }
  },
  beforeUnmount() {
    if (this._timer) clearInterval(this._timer)
  },
  computed: {
    statusText() {
      if (this.mode === 'distributed') {
        return this.boxConnected ? this.$t('speechServicePanel.boxConnected') : this.$t('speechServicePanel.boxDisconnected')
      }
      if (this.status.ready) return this.$t('speechServicePanel.ready')
      if (this.status.running) return this.$t('speechServicePanel.running')
      return this.$t('speechServicePanel.stopped')
    },
    statusBadgeClass() {
      if (this.mode === 'distributed') {
        return this.boxConnected ? 'ok' : 'fail'
      }
      return this.status.ready ? 'ok' : this.status.running ? 'warn' : 'fail'
    },
  },
  methods: {
    async loadConfig() {
      try {
        const groups = await api.getConfig()
        const netGroup = groups['分布式'] || {}
        this.mode = netGroup.speech_mode || 'distributed'
        this.listenAddr = `${netGroup.distributed_listen_host || '0.0.0.0'}:${netGroup.distributed_listen_port || 8766}`
        this.speechUrl = (groups['语音'] && groups['语音'].speech_url) || this.status.url || ''
      } catch (e) {
        console.warn('load speech config failed:', e)
      }
    },
    async loadStatus() {
      this.loading = true
      try {
        this.status = await api.speechStatus()
        if (!this.speechUrl && this.status.url) this.speechUrl = this.status.url
      } catch (e) {
        this.show(false, '状态获取失败: ' + e)
      } finally {
        this.loading = false
      }
    },
    async loadDistributedStatus() {
      try {
        const res = await api.distributedStatus()
        if (res.ok && res.mode === 'distributed') {
          this.boxConnected = res.box_connected
          this.listenAddr = `${res.listen_host}:${res.listen_port}`
        }
      } catch (e) {
        // 静默失败，不打扰用户
      }
    },
    async start() {
      this.loading = true
      try {
        const res = await api.speechStart()
        this.show(res.ok, res.msg)
        await this.loadStatus()
      } catch (e) {
        this.show(false, '启动失败: ' + e)
      } finally {
        this.loading = false
      }
    },
    async stop() {
      this.loading = true
      try {
        const res = await api.speechStop()
        this.show(res.ok, res.msg)
        await this.loadStatus()
      } catch (e) {
        this.show(false, '停止失败: ' + e)
      } finally {
        this.loading = false
      }
    },
    async loadSpeechEnv() {
      try {
        const res = await api.getSpeechEnv()
        this.wakeupEngine = res.wakeup_engine
        this.savedEngine = res.wakeup_engine
        this.readiness = res.readiness
      } catch (e) {
        console.warn('load speech env failed:', e)
      }
    },
    async saveEngine() {
      this.loading = true
      try {
        await api.updateSpeechEnv(this.wakeupEngine)
        this.savedEngine = this.wakeupEngine
        if (this.status.running) {
          let text = this.$t('speechServicePanel.restartConfirm')
          if (!this.readiness[this.wakeupEngine]) {
            text = this.$t('speechServicePanel.restartWarnMissing') + '\n' + text
          }
          if (confirm(text)) {
            await api.speechStop()
            const res = await api.speechStart()
            await this.loadStatus()
            this.show(res.ok, res.ok ? this.$t('speechServicePanel.restarted') : res.msg)
            return
          }
        }
        this.show(true, this.$t('speechServicePanel.saved'))
      } catch (e) {
        this.show(false, this.$t('speechServicePanel.saveFailed') + ': ' + e)
      } finally {
        this.loading = false
      }
    },
    show(ok, text) {
      this.message = { ok, text }
      setTimeout(() => { this.message = null }, 3000)
    },
  },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 8px; display: flex; align-items: center; gap: 12px; }
.badge { font-size: 12px; padding: 2px 8px; border-radius: 999px; font-weight: normal; }
.badge.ok { background: #dcfce7; color: #166534; }
.badge.warn { background: #fef3c7; color: #92400e; }
.badge.fail { background: #fee2e2; color: #991b1b; }
.field { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
.field label { width: 80px; font-size: 12px; color: #555; }
.field input { flex: 1; padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; background: #f9fafb; }
.field select { flex: 1; padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; background: #fff; }
.save-btn { padding: 4px 12px; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; color: #fff; background: #3b82f6; }
.save-btn:disabled { opacity: .5; cursor: not-allowed; }
.actions { display: flex; gap: 8px; }
.actions button { padding: 4px 12px; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; color: #fff; }
.actions button:disabled { opacity: .5; cursor: not-allowed; }
.start-btn { background: #22c55e; }
.stop-btn { background: #ef4444; }
.actions button:not(.start-btn):not(.stop-btn) { background: #6b7280; }
.msg { margin-top: 8px; font-size: 13px; }
.msg.ok { color: #166534; }
.msg.fail { color: #991b1b; }
.hint { margin-top: 8px; font-size: 12px; color: #6b7280; line-height: 1.5; }
</style>
