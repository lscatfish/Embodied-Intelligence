<template>
  <div class="deploy-view">
    <h2>{{ $t('deploy.title') }}</h2>

    <!-- 架构模式选择 -->
    <div class="panel">
      <h3>{{ $t('deploy.modeSelect') }}</h3>
      <div class="mode-cards">
        <div
          class="mode-card"
          :class="{ active: mode === 'bridge' }"
          @click="mode = 'bridge'"
        >
          <div class="mode-name">{{ $t('deploy.modeBridge') }}</div>
          <div class="mode-desc">{{ $t('deploy.modeBridgeDesc') }}</div>
        </div>
        <div
          class="mode-card"
          :class="{ active: mode === 'distributed' }"
          @click="mode = 'distributed'"
        >
          <div class="mode-name">{{ $t('deploy.modeDistributed') }}</div>
          <div class="mode-desc">{{ $t('deploy.modeDistributedDesc') }}</div>
        </div>
      </div>
    </div>

    <!-- SSH 连接配置 -->
    <div class="panel">
      <h3>{{ $t('deploy.sshConfig') }}</h3>
      <div class="fields">
        <label>
          {{ $t('deploy.ip') }}
          <input v-model="ip" placeholder="192.168.1.101" />
        </label>
        <label>
          {{ $t('deploy.user') }}
          <input v-model="user" placeholder="bst" />
        </label>
        <label>
          {{ $t('deploy.password') }}
          <input v-model="password" type="password" :placeholder="$t('deploy.passwordPlaceholder')" />
        </label>
      </div>
      <div class="fields" v-if="mode === 'distributed'">
        <label>
          {{ $t('deploy.pcHost') }}
          <input v-model="pcHost" :placeholder="$t('deploy.pcHostPlaceholder')" />
        </label>
        <label>
          {{ $t('deploy.pcPort') }}
          <input v-model.number="pcPort" type="number" placeholder="8766" />
        </label>
      </div>
    </div>

    <!-- 操作按钮 -->
    <div class="panel">
      <div class="actions">
        <button @click="test" :disabled="loading">{{ $t('deploy.test') }}</button>
        <button @click="deploy" :disabled="loading" class="primary">
          {{ loading ? $t('deploy.deploying') : $t('deploy.deploy') }}
        </button>
        <button @click="start" :disabled="loading">{{ $t('deploy.start') }}</button>
        <button @click="stop" :disabled="loading">{{ $t('deploy.stop') }}</button>
        <button @click="status" :disabled="loading">{{ $t('deploy.status') }}</button>
      </div>
    </div>

    <!-- 结果展示 -->
    <p class="msg" :class="result.ok ? 'ok' : 'fail'" v-if="result.msg">{{ result.msg }}</p>
    <div class="panel" v-if="result.steps && result.steps.length">
      <h3>{{ $t('deploy.steps') }}</h3>
      <div class="steps">
        <div v-for="(s, i) in result.steps" :key="i" class="step" :class="s.ok ? 'ok' : 'fail'">
          <div class="step-header" @click="toggleStep(i)">
            <span class="step-icon">{{ s.ok ? '✓' : '✗' }}</span>
            <span class="step-name">{{ s.name }}</span>
            <span class="step-toggle">{{ expandedSteps.has(i) ? '−' : '+' }}</span>
          </div>
          <pre v-if="expandedSteps.has(i) && s.output" class="step-output">{{ s.output }}</pre>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { api } from '../api.js'

export default {
  name: 'DeployView',
  data() {
    return {
      mode: localStorage.getItem('deploy.mode') || 'bridge',
      ip: localStorage.getItem('deploy.ip') || '',
      user: localStorage.getItem('deploy.user') || 'bst',
      password: '',
      pcHost: localStorage.getItem('deploy.pcHost') || '',
      pcPort: parseInt(localStorage.getItem('deploy.pcPort')) || 8766,
      result: {},
      loading: false,
      expandedSteps: new Set(),
    }
  },
  watch: {
    mode(v) { localStorage.setItem('deploy.mode', v) },
    ip(v) { localStorage.setItem('deploy.ip', v) },
    user(v) { localStorage.setItem('deploy.user', v) },
    pcHost(v) { localStorage.setItem('deploy.pcHost', v) },
    pcPort(v) { localStorage.setItem('deploy.pcPort', String(v)) },
  },
  methods: {
    toggleStep(i) {
      if (this.expandedSteps.has(i)) {
        this.expandedSteps.delete(i)
      } else {
        this.expandedSteps.add(i)
      }
    },
    async test() {
      this.loading = true
      this.result = {}
      try {
        if (this.mode === 'bridge') {
          this.result = await api.eaiBoxTest(this.ip, this.user, this.password)
        } else {
          this.result = await api.aiBoxDistTest(this.ip, this.user, this.password)
        }
      } catch (e) {
        this.result = { ok: false, msg: String(e) }
      } finally {
        this.loading = false
      }
    },
    async deploy() {
      this.loading = true
      this.result = { msg: this.$t('deploy.deployWait') }
      this.expandedSteps = new Set()
      try {
        if (this.mode === 'bridge') {
          this.result = await api.eaiBoxDeploy(this.ip, this.user, this.password)
        } else {
          this.result = await api.aiBoxDistDeploy(
            this.ip, this.user, this.password,
            this.pcHost || null, this.pcPort,
          )
        }
      } catch (e) {
        this.result = { ok: false, msg: this.$t('deploy.deployFailed') + ': ' + e }
      } finally {
        this.loading = false
      }
    },
    async start() {
      this.loading = true
      try {
        if (this.mode === 'bridge') {
          this.result = await api.eaiBoxStart(this.ip, this.user, this.password)
        } else {
          this.result = await api.aiBoxDistStart(this.ip, this.user, this.password)
        }
      } catch (e) {
        this.result = { ok: false, msg: String(e) }
      } finally {
        this.loading = false
      }
    },
    async stop() {
      this.loading = true
      try {
        if (this.mode === 'bridge') {
          this.result = await api.eaiBoxStop(this.ip, this.user, this.password)
        } else {
          this.result = await api.aiBoxDistStop(this.ip, this.user, this.password)
        }
      } catch (e) {
        this.result = { ok: false, msg: String(e) }
      } finally {
        this.loading = false
      }
    },
    async status() {
      this.loading = true
      try {
        if (this.mode === 'bridge') {
          this.result = await api.eaiBoxStatus(this.ip, this.user, this.password)
        } else {
          this.result = await api.aiBoxDistStatus(this.ip, this.user, this.password)
        }
      } catch (e) {
        this.result = { ok: false, msg: String(e) }
      } finally {
        this.loading = false
      }
    },
  },
}
</script>

<style scoped>
.deploy-view { max-width: 800px; }
h2 { font-size: 18px; margin-bottom: 16px; }
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 10px; }

.mode-cards { display: flex; gap: 12px; }
.mode-card {
  flex: 1; padding: 12px 16px; border: 2px solid #e5e7eb; border-radius: 8px;
  cursor: pointer; transition: all .2s;
}
.mode-card:hover { border-color: #93c5fd; }
.mode-card.active { border-color: #3b82f6; background: #eff6ff; }
.mode-name { font-size: 14px; font-weight: 600; margin-bottom: 4px; }
.mode-desc { font-size: 12px; color: #666; }

.fields { display: flex; gap: 12px; margin-bottom: 10px; flex-wrap: wrap; }
.fields label { font-size: 13px; color: #555; display: flex; align-items: center; gap: 6px; }
.fields input { padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; width: 180px; }

.actions { display: flex; gap: 8px; flex-wrap: wrap; }
.actions button { padding: 5px 14px; background: #3b82f6; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
.actions button:hover:not(:disabled) { background: #2563eb; }
.actions button.primary { background: #16a34a; }
.actions button.primary:hover:not(:disabled) { background: #15803d; }
.actions button:disabled { opacity: .5; cursor: not-allowed; }

.msg { margin: 8px 0; font-size: 13px; }
.msg.ok { color: #166534; }
.msg.fail { color: #991b1b; }

.steps { font-size: 12px; }
.step { margin-bottom: 4px; border: 1px solid #e5e7eb; border-radius: 4px; }
.step-header { display: flex; align-items: center; gap: 8px; padding: 6px 10px; cursor: pointer; }
.step-header:hover { background: #f9fafb; }
.step-icon { font-weight: 700; width: 16px; }
.step.ok .step-icon { color: #166534; }
.step.fail .step-icon { color: #991b1b; }
.step-name { flex: 1; font-weight: 600; }
.step-toggle { color: #9ca3af; font-size: 14px; }
.step-output { margin: 0; padding: 8px 10px; background: #f3f4f6; font-size: 11px; white-space: pre-wrap; word-break: break-all; max-height: 200px; overflow-y: auto; border-top: 1px solid #e5e7eb; }
</style>
