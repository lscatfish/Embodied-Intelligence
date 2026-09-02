<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="panel">
    <h3>{{ $t('eaiBoxPanel.title') }}</h3>
    <div class="fields">
      <label>{{ $t('eaiBoxPanel.ip') }} <input v-model="ip" placeholder="192.168.0.197" /></label>
      <label>{{ $t('eaiBoxPanel.user') }} <input v-model="user" placeholder="lscatfish" /></label>
      <label>{{ $t('eaiBoxPanel.password') }} <input v-model="password" type="password" placeholder="****" /></label>
    </div>
    <div class="fields">
      <label>{{ $t('eaiBoxPanel.package') }}
        <select :value="deploymentPackage" @change="selectPackage">
          <option value="bridge">{{ $t('eaiBoxPanel.packageBridge') }}</option>
          <option value="speech">{{ $t('eaiBoxPanel.packageSpeech') }}</option>
        </select>
      </label>
      <label v-if="deploymentPackage === 'speech'" class="force-models">
        <input type="checkbox" v-model="forceModels" /> {{ $t('eaiBoxPanel.forceModels') }}
      </label>
    </div>
    <div class="service-states">
      <div class="service-state">
        <span class="runtime-dot" :class="runtimeClass(serviceStates.bridge)"></span>
        <span>{{ $t('eaiBoxPanel.bridgeService') }}</span>
        <strong>{{ runtimeText(serviceStates.bridge) }}</strong>
        <span v-if="serviceStates.bridge.enabled" class="enabled">{{ $t('eaiBoxPanel.enabled') }}</span>
      </div>
      <div class="service-state">
        <span class="runtime-dot" :class="runtimeClass(serviceStates.speech)"></span>
        <span>{{ $t('eaiBoxPanel.speechService') }}</span>
        <strong>{{ runtimeText(serviceStates.speech) }}</strong>
        <span v-if="serviceStates.speech.enabled" class="enabled">{{ $t('eaiBoxPanel.enabled') }}</span>
      </div>
      <div class="route-state" :class="{ mismatch: hasRuntimeSnapshot && !routingMatches }">
        {{ $t('eaiBoxPanel.appliedRoute') }}:
        <strong>{{ savedInferenceLocation === 'box' ? $t('speechServicePanel.locationBox') : $t('speechServicePanel.locationPc') }}</strong>
        <span v-if="hasRuntimeSnapshot">{{ routingMatches ? $t('eaiBoxPanel.routeConnected') : $t('eaiBoxPanel.routeMismatch') }}</span>
      </div>
    </div>
    <div class="actions">
      <button @click="test" :disabled="loading">{{ $t('eaiBoxPanel.test') }}</button>
      <button @click="deploy" :disabled="loading" class="primary">{{ loading ? $t('eaiBoxPanel.deploying') : $t('eaiBoxPanel.deploy') }}</button>
      <button @click="start" :disabled="loading">{{ $t('eaiBoxPanel.start') }}</button>
      <button @click="stop" :disabled="loading">{{ $t('eaiBoxPanel.stop') }}</button>
      <button @click="status" :disabled="loading">{{ $t('eaiBoxPanel.status') }}</button>
    </div>
    <p class="msg" :class="result.ok ? 'ok' : 'fail'" v-if="result.msg">{{ result.msg }}</p>
    <div class="pc-speech-hint" v-if="pcSpeechMissing">
      <span>{{ $t('eaiBoxPanel.pcSpeechMissing') }}</span>
      <button @click="startPcSpeech" :disabled="pcSpeechStarting" class="primary">
        {{ pcSpeechStarting ? $t('eaiBoxPanel.startingPcSpeech') : $t('eaiBoxPanel.startPcSpeech') }}
      </button>
    </div>
    <div class="steps" v-if="result.steps && result.steps.length">
      <div v-for="(s, i) in result.steps" :key="i" class="step" :class="s.ok ? 'ok' : 'fail'">
        <span class="step-name">{{ s.ok ? '✓' : '✗' }} {{ s.name }}</span>
        <pre v-if="s.output">{{ s.output }}</pre>
      </div>
    </div>
  </div>
</template>

<script>
import { api } from '../api.js'
import { SerialPoller } from '../serial_poller.js'

export default {
  name: 'EaiBoxPanel',
  props: {
    inferenceLocation: { type: String, required: true },
    savedInferenceLocation: { type: String, required: true },
  },
  emits: ['select-inference-location'],
  data() {
    // 凭据持久化到 localStorage：切页面/刷新不丢（仅局域网调试用途）
    return {
      ip: localStorage.getItem('eaiBox.ip') || '192.168.0.197',
      user: localStorage.getItem('eaiBox.user') || 'lscatfish',
      password: localStorage.getItem('eaiBox.password') || '',
      result: {},
      loading: false,
      // 部署进度轮询（SerialPoller）：随组件卸载 stop，避免切页后空打 status 接口（issue #1086）
      deployPoller: null,
      forceModels: false,
      serviceStates: {
        bridge: { active: null, enabled: null },
        speech: { active: null, enabled: null },
      },
      // bridge 是 PC 语音服务的硬外设（无重连循环）：PC 服务不在就崩溃循环。
      // 提示用户依赖并提供手动连带启动入口，不静默代劳（issue #122）
      pcSpeechMissing: false,
      pcSpeechStarting: false,
    }
  },
  watch: {
    ip(v) { localStorage.setItem('eaiBox.ip', v) },
    user(v) { localStorage.setItem('eaiBox.user', v) },
    password(v) { localStorage.setItem('eaiBox.password', v) },
  },
  computed: {
    deploymentPackage() {
      return this.inferenceLocation === 'box' ? 'speech' : 'bridge'
    },
    hasRuntimeSnapshot() {
      return this.serviceStates.bridge.active !== null || this.serviceStates.speech.active !== null
    },
    routingMatches() {
      const expected = this.savedInferenceLocation === 'box' ? 'speech' : 'bridge'
      const active = ['bridge', 'speech'].filter((name) => this.serviceStates[name].active)
      return active.length === 1 && active[0] === expected
    },
  },
  async mounted() {
    if (this.password) await this.status()
  },
  beforeUnmount() {
    // 部署是长任务：卸载/切页必须停轮询并取消在途请求，避免空打 status 接口（issue #1086）
    this.deployPoller?.stop()
  },
  methods: {
    selectPackage(event) {
      this.$emit('select-inference-location', event.target.value === 'speech' ? 'box' : 'pc')
    },
    async test() {
      this.loading = true
      try {
        this.result = await api.eaiBoxTest(this.ip, this.user, this.password)
      } catch (e) {
        this.result = { ok: false, msg: this.$t('eaiBoxPanel.testReqFailed') + e }
      } finally {
        this.loading = false
      }
    },
    async deploy() {
      this.loading = true
      this.result = { msg: this.$t('eaiBoxPanel.deployWait'), steps: [] }
      try {
        await api.eaiBoxDeploy(this.ip, this.user, this.password, this.deploymentPackage, this.forceModels)
      } catch (e) {
        this.result = { ok: false, msg: this.$t('eaiBoxPanel.deployReqFailed') + e, steps: this.result.steps }
        this.loading = false
        return
      }
      // 部署在后台执行：轮询进度，步骤随部署推进实时渲染。轮询随组件卸载 stop
      // （SerialPoller 单飞 + 隐藏暂停 + AbortController 取消在途，issue #1086）
      this.deployPoller = new SerialPoller(
        (signal) => api.eaiBoxDeployStatus({ signal }),
        {
          intervalMs: 1500,
          onResult: (st) => {
            this.result = st.running
              ? { msg: this.$t('eaiBoxPanel.deploying') + '…', steps: st.steps }
              : { ...(st.result || {}), steps: (st.result && st.result.steps) || st.steps }
            if (!st.running) {
              this.deployPoller?.stop()
              this.loading = false
            }
          },
          onError: (e) => {
            // 部署仍在后台继续，但进度跟踪失败：保持原「状态请求失败即中止跟踪」语义
            this.deployPoller?.stop()
            this.result = { ok: false, msg: this.$t('eaiBoxPanel.deployReqFailed') + e, steps: this.result.steps }
            this.loading = false
          },
        },
      )
      this.deployPoller.start()
    },
    async start() {
      this.loading = true
      try {
        this.consumeServiceResult(await api.eaiBoxStart(this.ip, this.user, this.password, this.deploymentPackage))
        if (this.deploymentPackage === 'bridge') await this.checkPcSpeech()
      } catch (e) {
        this.result = { ok: false, msg: this.$t('eaiBoxPanel.startReqFailed') + e }
      } finally {
        this.loading = false
      }
    },
    async stop() {
      this.loading = true
      try {
        this.consumeServiceResult(await api.eaiBoxStop(this.ip, this.user, this.password, this.deploymentPackage))
      } catch (e) {
        this.result = { ok: false, msg: this.$t('eaiBoxPanel.stopReqFailed') + e }
      } finally {
        this.loading = false
      }
    },
    async status() {
      this.loading = true
      try {
        this.consumeServiceResult(await api.eaiBoxStatus(this.ip, this.user, this.password, this.deploymentPackage))
        // 后端在非 active 且 PC 语音服务未运行时带 waiting_pc_speech 标记
        this.pcSpeechMissing = !!this.result.waiting_pc_speech
      } catch (e) {
        this.result = { ok: false, msg: this.$t('eaiBoxPanel.statusReqFailed') + e }
      } finally {
        this.loading = false
      }
    },
    consumeServiceResult(result) {
      this.result = result
      if (result.services) {
        this.serviceStates = {
          bridge: { ...result.services.bridge },
          speech: { ...result.services.speech },
        }
      }
    },
    runtimeClass(state) {
      if (state.active === null) return 'unknown'
      return state.active ? 'active' : 'inactive'
    },
    runtimeText(state) {
      if (state.active === null) return this.$t('eaiBoxPanel.unknown')
      return state.active ? this.$t('eaiBoxPanel.running') : this.$t('eaiBoxPanel.stopped')
    },
    async checkPcSpeech() {
      try {
        const s = await api.speechStatus()
        this.pcSpeechMissing = !s.running
      } catch {
        // 探测失败说明无法确认 PC 语音已启动：保留桥接依赖提示，不静默清掉
        this.pcSpeechMissing = true
      }
    },
    async startPcSpeech() {
      this.pcSpeechStarting = true
      try {
        const r = await api.speechStart()
        this.result = r
        this.pcSpeechMissing = !r.ok
      } catch (e) {
        this.result = { ok: false, msg: '' + e }
      } finally {
        this.pcSpeechStarting = false
      }
    },
  },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 8px; }
.fields { display: flex; gap: 12px; margin-bottom: 10px; flex-wrap: wrap; }
.fields label { font-size: 13px; color: #555; display: flex; align-items: center; gap: 6px; }
.fields input { padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; width: 160px; }
.fields select { padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; background: #fff; }
.service-states { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; margin: 2px 0 10px; font-size: 12px; color: #4b5563; }
.service-state, .route-state { display: flex; align-items: center; gap: 6px; min-height: 24px; }
.runtime-dot { width: 8px; height: 8px; border-radius: 50%; background: #9ca3af; }
.runtime-dot.active { background: #16a34a; }
.runtime-dot.inactive { background: #dc2626; }
.enabled { color: #2563eb; }
.route-state { margin-left: auto; padding-left: 12px; border-left: 1px solid #d1d5db; }
.route-state > span { color: #15803d; }
.route-state.mismatch > span { color: #b91c1c; font-weight: 600; }
.force-models { font-size: 13px; color: #555; }
.actions { display: flex; gap: 8px; flex-wrap: wrap; }
.actions button { padding: 5px 14px; background: #3b82f6; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
.actions button:hover:not(:disabled) { background: #2563eb; }
.actions button.primary { background: #16a34a; }
.actions button.primary:hover:not(:disabled) { background: #15803d; }
.actions button:disabled { opacity: .5; cursor: not-allowed; }
.msg { margin-top: 8px; font-size: 13px; }
.msg.ok { color: #166534; }
.msg.fail { color: #991b1b; }
.pc-speech-hint { margin-top: 8px; font-size: 13px; color: #92400e; background: #fef3c7; border: 1px solid #fcd34d; border-radius: 4px; padding: 6px 10px; display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.pc-speech-hint button { padding: 4px 12px; background: #16a34a; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
.pc-speech-hint button:hover:not(:disabled) { background: #15803d; }
.pc-speech-hint button:disabled { opacity: .5; cursor: not-allowed; }
.steps { margin-top: 8px; font-size: 12px; }
.step { margin-bottom: 4px; }
.step-name { font-weight: 600; }
.step.ok .step-name { color: #166534; }
.step.fail .step-name { color: #991b1b; }
.step pre { margin: 2px 0 6px 16px; background: #f3f4f6; padding: 4px 6px; border-radius: 3px; font-size: 11px; white-space: pre-wrap; word-break: break-all; max-height: 120px; overflow-y: auto; }
</style>
