<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="home">
    <StatusBar :state="agentState" />
    <div class="row">
      <TextCommand @send="onTextCommand" />
    </div>
    <ImagePreview :session="imageSession" />
    <ConfigPanel :groups="configGroups" @save="onSaveConfig" />
    <PrecheckPanel :items="precheckItems" @run="onPrecheck" />
    <SpeechServicePanel
      v-if="inferenceLocationLoaded"
      :inference-location="inferenceLocation"
      :saved-inference-location="savedInferenceLocation"
      :speech-box-ip="speechBoxIp"
      :saved-speech-box-ip="savedSpeechBoxIp"
      @select-inference-location="selectInferenceLocation"
      @update:speech-box-ip="speechBoxIp = $event"
      @location-applied="applyInferenceLocation"
      @location-reverted="revertInferenceLocation"
    />
    <NetworkPanel :interfaces="hostIps" @refresh="refreshHostIps" />
    <div v-if="inferenceLocationLoaded" class="row">
      <EaiBoxPanel
        :inference-location="inferenceLocation"
        :saved-inference-location="savedInferenceLocation"
        @select-inference-location="selectInferenceLocation"
      />
      <EaiBoxEnvPanel
        :hostIps="hostIps"
        :inference-location="inferenceLocation"
        @select-inference-location="selectInferenceLocation"
      />
    </div>
  </div>
</template>

<script>
import socket from '../socket.js'
import { api } from '../api.js'
import StatusBar from '../components/StatusBar.vue'
import TextCommand from '../components/TextCommand.vue'
import ImagePreview from '../components/ImagePreview.vue'
import NetworkPanel from '../components/NetworkPanel.vue'
import ConfigPanel from '../components/ConfigPanel.vue'
import PrecheckPanel from '../components/PrecheckPanel.vue'
import SpeechServicePanel from '../components/SpeechServicePanel.vue'
import EaiBoxPanel from '../components/EaiBoxPanel.vue'
import EaiBoxEnvPanel from '../components/EaiBoxEnvPanel.vue'

export default {
  name: 'HomeView',
  components: { NetworkPanel, StatusBar, TextCommand, ImagePreview, ConfigPanel, PrecheckPanel, SpeechServicePanel, EaiBoxPanel, EaiBoxEnvPanel },
  inject: ['inferenceLocationState'],
  data() {
    return {
      connected: false,
      agentState: 'idle',
      imageSession: null,
      configGroups: {},
      precheckItems: [],
      hostIps: [],
    }
  },
  computed: {
    inferenceLocation: {
      get() { return this.inferenceLocationState.location },
      set(value) { this.inferenceLocationState.location = value },
    },
    savedInferenceLocation() { return this.inferenceLocationState.savedLocation },
    speechBoxIp: {
      get() { return this.inferenceLocationState.boxIp },
      set(value) { this.inferenceLocationState.boxIp = value },
    },
    savedSpeechBoxIp() { return this.inferenceLocationState.savedBoxIp },
    inferenceLocationLoaded() { return this.inferenceLocationState.loaded },
  },
  mounted() {
    // 具名 handler：beforeUnmount 带引用 off——无参 off(event) 会清掉该事件
    // 所有组件的监听（含 App.vue 的连接状态灯）
    this._handlers = {
      connect: () => { this.connected = true },
      disconnect: () => { this.connected = false },
      'state.update': (d) => { this.agentState = d.state },
      'task_image.snapshot': (d) => { this.applyImageSnapshot(d) },
      'task_image.upsert': (d) => { this.applyImageUpdate(d) },
      'task_image.activity': (d) => { this.applyImageActivity(d) },
    }
    for (const [event, handler] of Object.entries(this._handlers)) {
      socket.on(event, handler)
    }
    this.loadConfig()
    this.loadTaskImages()
    this.refreshHostIps()
  },
  beforeUnmount() {
    for (const [event, handler] of Object.entries(this._handlers)) {
      socket.off(event, handler)
    }
  },
  methods: {
    async loadConfig() {
      try {
        this.configGroups = await api.getConfig()
      } catch (e) {
        // 后端重启窗口内加载失败：提示而不是静默空白（issue #1077）
        alert(this.$t('configPanel.loadFailed', { msg: String(e.message || e) }))
      }
    },
    selectInferenceLocation(location) {
      this.inferenceLocation = location
    },
    applyInferenceLocation({ location, boxIp }) {
      this.inferenceLocation = location
      this.inferenceLocationState.savedLocation = location
      this.speechBoxIp = boxIp
      this.inferenceLocationState.savedBoxIp = boxIp
    },
    revertInferenceLocation() {
      this.inferenceLocation = this.savedInferenceLocation
      this.speechBoxIp = this.savedSpeechBoxIp
    },
    async loadTaskImages() {
      try { this.applyImageSnapshot(await api.getTaskImagePreview()) } catch { this.imageSession = null }
    },
    applyImageSnapshot(payload) {
      const session = payload && payload.session
      if (!session || !this.imageSession || session.session_id !== this.imageSession.session_id || session.revision >= this.imageSession.revision) {
        this.imageSession = session || null
      }
    },
    applyImageUpdate(payload) {
      if (!payload || !payload.record) return
      if (!this.imageSession || this.imageSession.session_id !== payload.session_id) {
        this.loadTaskImages()
        return
      }
      if (payload.revision <= this.imageSession.revision) return
      const records = [...this.imageSession.records]
      const index = records.findIndex((record) => record.record_id === payload.record.record_id)
      if (index >= 0) records.splice(index, 1, payload.record)
      else records.push(payload.record)
      this.imageSession = {
        ...this.imageSession,
        revision: payload.revision,
        activity: payload.activity || this.imageSession.activity,
        records,
      }
    },
    applyImageActivity(payload) {
      if (!payload || !payload.activity) return
      if (!this.imageSession || this.imageSession.session_id !== payload.session_id) {
        this.loadTaskImages()
        return
      }
      if (payload.revision <= this.imageSession.revision) return
      this.imageSession = { ...this.imageSession, revision: payload.revision, activity: payload.activity }
    },
    async refreshHostIps() {
      try {
        const res = await api.getHostIps()
        this.hostIps = res.ips || []
      } catch (e) {
        this.hostIps = []
      }
    },
    async onTextCommand(text) {
      try {
        await api.textCommand(text)
      } catch (e) {
        // 语音备用通道失效要当场告知（Agent 未启动等），否则操作工误以为指令已下发（issue #1077）
        alert(this.$t('textCommand.sendFailed', { msg: String(e.message || e) }))
      }
    },
    async onSaveConfig(data) {
      try {
        const res = await api.updateConfig(data)
        // 保存即热更新运行时；结构性参数（端口/模式）需重启才生效，提示用户
        if (res && res.restart_required && res.restart_required.length) {
          alert(this.$t('configPanel.restartRequired') + res.restart_required.join(', '))
        }
        this.loadConfig()
      } catch (e) {
        // 校验失败 400 / 应用失败 502 / 持久化失败 500：提示，表单保留用户编辑值（issue #1077）
        alert(this.$t('configPanel.saveFailed', { msg: String(e.message || e) }))
      }
    },
    async onPrecheck() {
      try {
        const r = await api.precheck()
        this.precheckItems = r.items
      } catch (e) {
        alert(this.$t('precheckPanel.runFailed', { msg: String(e.message || e) }))
      }
    },
  },
}
</script>

<style scoped>
.home { display: flex; flex-direction: column; gap: 16px; }
.row { display: flex; gap: 16px; }
.row > * { flex: 1; min-width: 0; }
@media (max-width: 768px) {
  .row { flex-direction: column; }
}
</style>
