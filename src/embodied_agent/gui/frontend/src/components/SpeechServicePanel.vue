<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="panel">
    <h3>
      {{ $t('speechServicePanel.title') }}
      <span class="badge" :class="statusBadgeClass">{{ statusText }}</span>
    </h3>
    <div class="field">
      <label>{{ $t('speechServicePanel.inferenceLocation') }}</label>
      <select v-model="locationDraft" :disabled="applying" class="location-select">
        <option value="pc">{{ $t('speechServicePanel.locationPc') }}</option>
        <option value="box">{{ $t('speechServicePanel.locationBox') }}</option>
      </select>
      <label class="box-ip">{{ $t('speechServicePanel.boxIp') }}</label>
      <input v-model="boxIpDraft" :disabled="applying || locationDraft !== 'box'" placeholder="192.168.0.197" />
      <button class="save-btn" @click="applyLocation" :disabled="applying || !locationDirty">
        {{ applying ? $t('speechServicePanel.applyingLocation') : $t('speechServicePanel.applyLocation') }}
      </button>
      <span class="applied-location" :class="{ pending: locationDirty }">
        {{ $t('speechServicePanel.appliedLocation') }}:
        {{ savedInferenceLocation === 'box' ? $t('speechServicePanel.locationBox') : $t('speechServicePanel.locationPc') }}
        <strong v-if="locationDirty">{{ $t('speechServicePanel.pendingLocation') }}</strong>
      </span>
    </div>
    <div class="field">
      <label>{{ $t('speechServicePanel.url') }}</label>
      <input :value="speechUrl" readonly />
    </div>
    <div class="field">
      <label>{{ $t('speechServicePanel.wakeupEngine') }}</label>
      <select v-model="wakeupEngine" :disabled="loading">
        <option value="azure">{{ $t('speechServicePanel.engineAzure') }}{{ readiness.azure ? '' : $t('speechServicePanel.modelMissing') }}</option>
        <option value="kws">{{ $t('speechServicePanel.engineKws') }}{{ readiness.kws ? '' : $t('speechServicePanel.modelMissing') }}</option>
      </select>
      <button class="save-btn" @click="saveEngine" :disabled="loading || wakeupEngine === savedEngine">{{ $t('speechServicePanel.save') }}</button>
    </div>
    <div class="actions">
      <button class="start-btn" @click="start" :disabled="loading || status.running || savedInferenceLocation === 'box'">{{ $t('speechServicePanel.start') }}</button>
      <button class="stop-btn" @click="stop" :disabled="loading || !status.running">{{ $t('speechServicePanel.stop') }}</button>
      <button @click="loadStatus" :disabled="loading">{{ $t('speechServicePanel.refresh') }}</button>
      <button class="port-check-btn" @click="checkPort" :disabled="checking">{{ $t('speechServicePanel.checkPort') }}</button>
    </div>
    <p v-if="message" class="msg" :class="message.ok ? 'ok' : 'fail'">{{ message.text }}</p>
  </div>
</template>

<script>
import { api } from '../api.js'
import { createMessageTimer } from '../utils/messageTimer.js'

export default {
  name: 'SpeechServicePanel',
  props: {
    inferenceLocation: { type: String, required: true },
    savedInferenceLocation: { type: String, required: true },
    speechBoxIp: { type: String, default: '' },
    savedSpeechBoxIp: { type: String, default: '' },
  },
  emits: ['select-inference-location', 'update:speech-box-ip', 'location-applied', 'location-reverted'],
  data() {
    return {
      speechUrl: '',
      status: { running: false, reachable: false, ready: false, url: '', msg: '' },
      loading: false,
      message: null,
      wakeupEngine: 'azure',
      savedEngine: 'azure',
      readiness: { azure: true, kws: true },
      applying: false,
      checking: false,
    }
  },
  async mounted() {
    await this.loadConfig()
    await this.loadStatus()
    await this.loadSpeechEnv()
  },
  created() {
    this.messageTimer = createMessageTimer()
  },
  beforeUnmount() {
    this.messageTimer.clear()
  },
  computed: {
    locationDraft: {
      get() { return this.inferenceLocation },
      set(value) { this.$emit('select-inference-location', value) },
    },
    boxIpDraft: {
      get() { return this.speechBoxIp },
      set(value) { this.$emit('update:speech-box-ip', value) },
    },
    locationDirty() {
      if (this.locationDraft !== this.savedInferenceLocation) return true
      return this.locationDraft === 'box' && this.boxIpDraft.trim() !== this.savedSpeechBoxIp.trim()
    },
    statusText() {
      if (this.status.ready) return this.$t('speechServicePanel.ready')
      if (this.status.running) return this.$t('speechServicePanel.running')
      return this.$t('speechServicePanel.stopped')
    },
    statusBadgeClass() {
      return this.status.ready ? 'ok' : this.status.running ? 'warn' : 'fail'
    },
  },
  methods: {
    async loadConfig() {
      try {
        const groups = await api.getConfig()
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
    async applyLocation() {
      this.applying = true
      try {
        const res = await api.updateInferenceLocation(this.locationDraft, this.boxIpDraft)
        this.show(res.ok, res.ok ? res.msg : res.msg || this.$t('speechServicePanel.locationFail'))
        if (res.ok) {
          this.$emit('location-applied', { location: res.location, boxIp: res.box_ip })
          this.speechUrl = res.speech_url
        } else {
          this.$emit('location-reverted')
        }
        await this.loadStatus()
      } catch (e) {
        this.show(false, this.$t('speechServicePanel.locationFail') + e)
        this.$emit('location-reverted')
      } finally {
        this.applying = false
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
    async checkPort() {
      // 诊断操作独占 checking 态，不禁用启停/刷新，检查完不刷新服务状态
      this.checking = true
      try {
        const res = await api.speechPortCheck()
        this.show(res.ok, res.msg)
      } catch (e) {
        this.show(false, '端口检查失败: ' + e)
      } finally {
        this.checking = false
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
        const envRes = await api.updateSpeechEnv(this.wakeupEngine)
        this.savedEngine = this.wakeupEngine
        if (this.status.running && this.savedInferenceLocation === 'pc') {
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
        // 盒子端推理：后端已把引擎同步进 speech_dist/.env，提示需重部署/重启盒子服务生效
        this.show(true, this.savedInferenceLocation === 'box' && envRes.msg ? envRes.msg : this.$t('speechServicePanel.saved'))
      } catch (e) {
        this.show(false, this.$t('speechServicePanel.saveFailed') + ': ' + e)
      } finally {
        this.loading = false
      }
    },
    show(ok, text) {
      this.message = { ok, text }
      this.messageTimer.set(() => { this.message = null }, 4000)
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
.field { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; flex-wrap: wrap; }
.field label { width: 80px; font-size: 12px; color: #555; flex-shrink: 0; }
.field .box-ip { width: auto; }
.field input { flex: 1; padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; background: #f9fafb; }
.field select { flex: 1; padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; background: #fff; }
.location-select { flex: 0 0 140px; }
.applied-location { color: #166534; font-size: 12px; min-width: 0; }
.applied-location.pending { color: #b45309; }
.applied-location strong { margin-left: 4px; }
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
@media (max-width: 640px) {
  .field { align-items: stretch; }
  .field label, .field .box-ip { width: 100%; }
  .field input, .field select, .location-select { flex: 1 1 100%; min-width: 0; }
  .applied-location { flex: 1 1 100%; }
}
</style>
