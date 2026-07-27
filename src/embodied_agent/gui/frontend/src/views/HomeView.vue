<template>
  <div class="home">
    <StatusBar :state="agentState" />
    <TaskProgress :step="progress.step" :total="progress.total" :info="progress.info" />
    <div class="row">
      <TextCommand @send="onTextCommand" />
      <ImagePreview :images="images" />
    </div>
    <WaypointPanel :waypoints="waypoints" @capture="onCapture" @goto="onGoto" @create="onCreateWp" @delete="onDeleteWp" />
    <ConfigPanel :groups="configGroups" @save="onSaveConfig" />
    <PrecheckPanel :items="precheckItems" @run="onPrecheck" />
    <SpeechServicePanel />
    <NetworkPanel />
    <div class="row">
      <EaiBoxPanel />
      <EaiBoxEnvPanel />
    </div>
  </div>
</template>

<script>
import socket from '../socket.js'
import { api } from '../api.js'
import StatusBar from '../components/StatusBar.vue'
import TaskProgress from '../components/TaskProgress.vue'
import TextCommand from '../components/TextCommand.vue'
import ImagePreview from '../components/ImagePreview.vue'
import WaypointPanel from '../components/WaypointPanel.vue'
import NetworkPanel from '../components/NetworkPanel.vue'
import ConfigPanel from '../components/ConfigPanel.vue'
import PrecheckPanel from '../components/PrecheckPanel.vue'
import SpeechServicePanel from '../components/SpeechServicePanel.vue'
import EaiBoxPanel from '../components/EaiBoxPanel.vue'
import EaiBoxEnvPanel from '../components/EaiBoxEnvPanel.vue'

export default {
  name: 'HomeView',
  components: { NetworkPanel, StatusBar, TaskProgress, TextCommand, ImagePreview, WaypointPanel, ConfigPanel, PrecheckPanel, SpeechServicePanel, EaiBoxPanel, EaiBoxEnvPanel },
  data() {
    return {
      connected: false,
      agentState: 'idle',
      progress: { step: 0, total: 0, info: '' },
      images: [],
      waypoints: {},
      configGroups: {},
      precheckItems: [],
    }
  },
  mounted() {
    // 具名 handler：beforeUnmount 带引用 off——无参 off(event) 会清掉该事件
    // 所有组件的监听（含 App.vue 的连接状态灯）
    this._handlers = {
      connect: () => { this.connected = true },
      disconnect: () => { this.connected = false },
      'state.update': (d) => { this.agentState = d.state },
      'robot.progress': (d) => { this.progress = d },
      'image.new': () => { this.loadImages() },
      'waypoint.update': () => { this.loadWaypoints() },
      'precheck.result': (d) => { this.precheckItems = d.items },
    }
    for (const [event, handler] of Object.entries(this._handlers)) {
      socket.on(event, handler)
    }
    this.loadConfig()
    this.loadWaypoints()
    this.loadImages()
  },
  beforeUnmount() {
    for (const [event, handler] of Object.entries(this._handlers)) {
      socket.off(event, handler)
    }
  },
  methods: {
    async loadConfig() { this.configGroups = await api.getConfig() },
    async loadWaypoints() { this.waypoints = await api.getWaypoints() },
    async loadImages() { this.images = await api.getImages() },
    async onTextCommand(text) { await api.textCommand(text) },
    async onCapture(name, note) { await api.captureWaypoint(name, note); this.loadWaypoints() },
    async onGoto(name) { await api.gotoWaypoint(name) },
    async onCreateWp(name, note) { await api.createWaypoint(name, note); this.loadWaypoints() },
    async onDeleteWp(name) { await api.deleteWaypoint(name); this.loadWaypoints() },
    async onSaveConfig(data) {
      const res = await api.updateConfig(data)
      // 保存即热更新运行时；结构性参数（端口/模式）需重启才生效，提示用户
      if (res && res.restart_required && res.restart_required.length) {
        alert(this.$t('configPanel.restartRequired') + res.restart_required.join(', '))
      }
      this.loadConfig()
    },
    async onPrecheck() { const r = await api.precheck(); this.precheckItems = r.items },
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
