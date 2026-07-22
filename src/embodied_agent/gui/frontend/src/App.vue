<template>
  <div class="app">
    <header class="header">
      <h1>具身智能 Agent 控制台</h1>
      <span :class="['status-dot', connected ? 'online' : 'offline']"></span>
      <span>{{ connected ? '已连接' : '未连接' }}</span>
    </header>
    <StatusBar :state="agentState" />
    <TaskProgress :step="progress.step" :total="progress.total" :info="progress.info" />
    <LogPanel :logs="logs" />
    <div class="row">
      <TextCommand @send="onTextCommand" />
      <ImagePreview :images="images" />
    </div>
    <WaypointPanel :waypoints="waypoints" @capture="onCapture" @goto="onGoto" @create="onCreateWp" />
    <ConfigPanel :groups="configGroups" @save="onSaveConfig" />
    <PrecheckPanel :items="precheckItems" @run="onPrecheck" />
    <EaiBoxPanel />
  </div>
</template>

<script>
import socket from './socket.js'
import { api } from './api.js'
import StatusBar from './components/StatusBar.vue'
import TaskProgress from './components/TaskProgress.vue'
import LogPanel from './components/LogPanel.vue'
import TextCommand from './components/TextCommand.vue'
import ImagePreview from './components/ImagePreview.vue'
import WaypointPanel from './components/WaypointPanel.vue'
import ConfigPanel from './components/ConfigPanel.vue'
import PrecheckPanel from './components/PrecheckPanel.vue'
import EaiBoxPanel from './components/EaiBoxPanel.vue'

export default {
  name: 'App',
  components: { StatusBar, TaskProgress, LogPanel, TextCommand, ImagePreview, WaypointPanel, ConfigPanel, PrecheckPanel, EaiBoxPanel },
  data() {
    return {
      connected: false,
      agentState: 'idle',
      logs: [],
      progress: { step: 0, total: 0, info: '' },
      images: [],
      waypoints: {},
      configGroups: {},
      precheckItems: [],
    }
  },
  mounted() {
    socket.on('connect', () => { this.connected = true })
    socket.on('disconnect', () => { this.connected = false })
    socket.on('state.update', (d) => { this.agentState = d.state })
    socket.on('log.entry', (d) => { this.logs.push(d); if (this.logs.length > 200) this.logs.shift() })
    socket.on('robot.progress', (d) => { this.progress = d })
    socket.on('image.new', () => { this.loadImages() })
    socket.on('waypoint.update', () => { this.loadWaypoints() })
    socket.on('precheck.result', (d) => { this.precheckItems = d.items })
    this.loadConfig()
    this.loadWaypoints()
    this.loadImages()
  },
  methods: {
    async loadConfig() { this.configGroups = await api.getConfig() },
    async loadWaypoints() { this.waypoints = await api.getWaypoints() },
    async loadImages() { this.images = await api.getImages() },
    async onTextCommand(text) { await api.textCommand(text) },
    async onCapture(name, note) { await api.captureWaypoint(name, note); this.loadWaypoints() },
    async onGoto(name) { await api.gotoWaypoint(name) },
    async onCreateWp(name, note) { await api.createWaypoint(name, note); this.loadWaypoints() },
    async onSaveConfig(data) { await api.updateConfig(data); this.loadConfig() },
    async onPrecheck() { const r = await api.precheck(); this.precheckItems = r.items },
  },
}
</script>

<style>
* { margin: 0; padding: 0; box-sizing: border-box; }
body { font-family: 'Segoe UI', system-ui, sans-serif; background: #f5f5f5; color: #333; }
.app { max-width: 1200px; margin: 0 auto; padding: 16px; }
.header { display: flex; align-items: center; gap: 8px; padding: 12px 0; border-bottom: 2px solid #333; margin-bottom: 16px; }
.header h1 { font-size: 20px; flex: 1; }
.status-dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
.status-dot.online { background: #22c55e; }
.status-dot.offline { background: #ef4444; }
.row { display: flex; gap: 16px; margin-bottom: 16px; }
.row > * { flex: 1; }
</style>
