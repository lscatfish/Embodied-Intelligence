<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="panel">
    <h3>
      {{ $t('eaiBoxEnvPanel.title') }}
      <select :value="target" class="target-select" @change="selectTarget">
        <option value="bridge">{{ $t('eaiBoxEnvPanel.targetBridge') }}</option>
        <option value="speech">{{ $t('eaiBoxEnvPanel.targetSpeech') }}</option>
      </select>
      <button class="save-btn" @click="save" :disabled="saving">{{ saving ? '...' : $t('eaiBoxEnvPanel.save') }}</button>
    </h3>
    <div v-for="key in keys" :key="key" class="field">
      <label>{{ $t(`eaiBoxEnvPanel.fields.${key}`) }}</label>
      <select v-if="key === 'AUBO_SPEECH_BRIDGE_TARGET_HOST' && hostIps.length" v-model="form[key]" class="ip-select">
        <option v-for="ip in hostIps" :key="ip.ip" :value="ip.ip">{{ ip.ip }} ({{ $t('eaiBoxEnvPanel.kinds.' + ip.kind) }} - {{ ip.name }})</option>
      </select>
      <input v-else v-model="form[key]" />
    </div>
    <p v-if="message" class="msg" :class="message.ok ? 'ok' : 'fail'">{{ message.text }}</p>
  </div>
</template>

<script>
import { api } from '../api.js'
import { createMessageTimer } from '../utils/messageTimer.js'

const BRIDGE_KEYS = [
  'AUBO_SPEECH_BRIDGE_TARGET_HOST',
  'AUBO_SPEECH_PC_HTTP_PORT',
  'AUBO_SPEECH_LOG_INGEST_PORT',
  'AUBO_SPEECH_SAMPLE_RATE',
  'AUBO_SPEECH_CHANNELS',
  'AUBO_SPEECH_SAMPLE_WIDTH',
  'AUBO_SPEECH_BRIDGE_CHUNK_MS',
]

const SPEECH_KEYS = [
  'AUBO_SPEECH_PC_HOST',
  'AUBO_SPEECH_PC_HTTP_PORT',
  'AUBO_SPEECH_BRIDGE_TARGET_HOST',
  'AUBO_SPEECH_LOG_INGEST_PORT',
  'AUBO_SPEECH_SAMPLE_RATE',
  'AUBO_SPEECH_CHANNELS',
  'AUBO_SPEECH_SAMPLE_WIDTH',
  'AUBO_SPEECH_BRIDGE_CHUNK_MS',
  'AUBO_SPEECH_WAKEUP_ENGINE',
  'AUBO_SPEECH_ASR_PROVIDER',
  'AUBO_SPEECH_ASR_NUM_THREADS',
  'AUBO_SPEECH_ASR_IDLE_UNLOAD_S',
]

const DEFAULT_IP_PATTERN = /^192\.168\.\d+\.\d+$|^(10\.|172\.(1[6-9]|2\d|3[01])\.)/

export default {
  name: 'EaiBoxEnvPanel',
  props: {
    // IP 列表由 HomeView 统一持有并下发；网络刷新后父组件重拉，下拉响应式重渲（issue #158）
    hostIps: { type: Array, default: () => [] },
    inferenceLocation: { type: String, required: true },
  },
  emits: ['select-inference-location'],
  data() {
    return {
      keys: BRIDGE_KEYS,
      form: {},
      saving: false,
      message: null,
      formLoaded: false,
      loadRevision: 0,
    }
  },
  watch: {
    hostIps() {
      this.maybeAutofillHost()
    },
    inferenceLocation() {
      this.load()
    },
  },
  created() {
    this.messageTimer = createMessageTimer()
  },
  beforeUnmount() {
    this.messageTimer.clear()
  },
  computed: {
    target() {
      return this.inferenceLocation === 'box' ? 'speech' : 'bridge'
    },
  },
  async mounted() {
    await this.load()
    this.formLoaded = true
    this.maybeAutofillHost()
  },
  methods: {
    selectTarget(event) {
      this.$emit('select-inference-location', event.target.value === 'speech' ? 'box' : 'pc')
    },
    async load() {
      const revision = ++this.loadRevision
      const target = this.target
      try {
        this.keys = target === 'speech' ? SPEECH_KEYS : BRIDGE_KEYS
        const res = target === 'speech' ? await api.getSpeechBoxEnv() : await api.getEaiBoxEnv()
        if (revision === this.loadRevision && res.ok) {
          this.form = { ...res.data }
          this.formLoaded = true
          this.maybeAutofillHost()
        }
      } catch (e) {
        if (revision === this.loadRevision) {
          this.show(false, this.$t('eaiBoxEnvPanel.loadFailed') + e)
        }
      }
    },
    // 自动填最优 IP（有线优先）：仅在表单加载完成后执行，避免与 load() 竞争；
    // 当前值为空/占位符/默认网段时填入 hostIps[0]。hostIps 变化（网络刷新）会再次触发。
    maybeAutofillHost() {
      if (!this.formLoaded) return
      const ips = this.hostIps
      if (!ips || !ips.length) return
      const hostKey = 'AUBO_SPEECH_BRIDGE_TARGET_HOST'
      const current = (this.form[hostKey] || '').trim()
      if (!current || current === '192.168.0.100' || DEFAULT_IP_PATTERN.test(current)) {
        const best = ips[0]
        if (best) {
          this.form = { ...this.form, [hostKey]: best.ip }
        }
      }
    },
    async save() {
      this.saving = true
      try {
        const res = this.target === 'speech'
          ? await api.updateSpeechBoxEnv(this.form)
          : await api.updateEaiBoxEnv(this.form)
        if (res.ok) {
          this.show(true, this.$t('eaiBoxEnvPanel.saved'))
        } else {
          this.show(false, this.$t('eaiBoxEnvPanel.saveFailed') + (res.detail || 'unknown'))
        }
      } catch (e) {
        this.show(false, this.$t('eaiBoxEnvPanel.saveFailed') + e)
      } finally {
        this.saving = false
      }
    },
    show(ok, text) {
      this.message = { ok, text }
      this.messageTimer.set(() => { this.message = null }, 3000)
    },
  },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 8px; display: flex; align-items: center; gap: 12px; }
.target-select { margin-left: auto; padding: 3px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; background: #fff; }
.save-btn { padding: 4px 12px; background: #22c55e; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
.save-btn:disabled { opacity: .5; cursor: not-allowed; }
.field { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.field label { width: 200px; font-size: 12px; color: #555; }
.field input, .field select { flex: 1; padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; }
.ip-select { background: #fff; }
.msg { margin-top: 8px; font-size: 13px; }
.msg.ok { color: #166534; }
.msg.fail { color: #991b1b; }
</style>
