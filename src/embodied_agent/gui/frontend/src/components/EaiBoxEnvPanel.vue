<template>
  <div class="panel">
    <h3>{{ $t('eaiBoxEnvPanel.title') }}<button class="save-btn" @click="save" :disabled="saving">{{ saving ? '...' : $t('eaiBoxEnvPanel.save') }}</button>
    </h3>
    <div v-for="key in keys" :key="key" class="field">
      <label>{{ $t(`eaiBoxEnvPanel.fields.${key}`) }}</label>
      <input v-model="form[key]" />
    </div>
    <p v-if="message" class="msg" :class="message.ok ? 'ok' : 'fail'">{{ message.text }}</p>
  </div>
</template>

<script>
import { api } from '../api.js'

const KEYS = [
  'AUBO_SPEECH_BRIDGE_TARGET_HOST',
  'AUBO_SPEECH_PC_HTTP_PORT',
  'AUBO_SPEECH_LOG_INGEST_PORT',
  'AUBO_SPEECH_SAMPLE_RATE',
  'AUBO_SPEECH_CHANNELS',
  'AUBO_SPEECH_SAMPLE_WIDTH',
  'AUBO_SPEECH_BRIDGE_CHUNK_MS',
]

export default {
  name: 'EaiBoxEnvPanel',
  data() {
    return {
      keys: KEYS,
      form: {},
      saving: false,
      message: null,
    }
  },
  async mounted() {
    await this.load()
  },
  methods: {
    async load() {
      try {
        const res = await api.getEaiBoxEnv()
        if (res.ok) this.form = { ...res.data }
      } catch (e) {
        this.show(false, '加载失败: ' + e)
      }
    },
    async save() {
      this.saving = true
      try {
        const res = await api.updateEaiBoxEnv(this.form)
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
      setTimeout(() => { this.message = null }, 3000)
    },
  },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 8px; display: flex; align-items: center; gap: 12px; }
.save-btn { padding: 4px 12px; background: #22c55e; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
.save-btn:disabled { opacity: .5; cursor: not-allowed; }
.field { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.field label { width: 160px; font-size: 12px; color: #555; }
.field input { flex: 1; padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; }
.msg { margin-top: 8px; font-size: 13px; }
.msg.ok { color: #166534; }
.msg.fail { color: #991b1b; }
</style>
