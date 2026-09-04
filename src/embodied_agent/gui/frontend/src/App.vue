<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="app">
    <header class="header">
      <div class="header-left">
        <h1>{{ $t('app.title') }}</h1>
        <span :class="['status-dot', connected ? 'online' : 'offline']"></span>
        <span class="status-text">{{ connected ? $t('app.connected') : $t('app.disconnected') }}</span>
      </div>
      <ServiceStatusBar />
      <nav class="nav">
        <router-link to="/" class="nav-link" active-class="active">{{ $t('app.nav.home') }}</router-link>
        <router-link to="/calibration" class="nav-link" active-class="active">{{ $t('app.nav.calibration') }}</router-link>
        <router-link to="/homography" class="nav-link" active-class="active">{{ $t('app.nav.homography') }}</router-link>
        <router-link to="/color-calibration" class="nav-link" active-class="active">{{ $t('app.nav.colorCalib') }}</router-link>
        <router-link to="/verticality" class="nav-link" active-class="active">{{ $t('app.nav.verticality') }}</router-link>
        <router-link to="/tool-calibration" class="nav-link" active-class="active">{{ $t('app.nav.toolCalib') }}</router-link>
        <router-link to="/assembly-heights" class="nav-link" active-class="active">{{ $t('app.nav.assemblyHeights') }}</router-link>
        <router-link to="/placement-correction" class="nav-link" active-class="active">{{ $t('app.nav.placementCorrection') }}</router-link>
        <router-link to="/placement-compensation" class="nav-link" active-class="active">{{ $t('app.nav.placementCompensation') }}</router-link>
        <router-link to="/motion" class="nav-link" active-class="active">{{ $t('app.nav.motionConfig') }}</router-link>
        <router-link to="/debug" class="nav-link" active-class="active">{{ $t('app.nav.debug') }}</router-link>
        <router-link to="/logs" class="nav-link" active-class="active">{{ $t('app.nav.logs') }}</router-link>
        <button class="lang-btn" @click="toggleLocale">{{ currentLang === 'zh' ? '中文 / English' : 'English / 中文' }}</button>
      </nav>
    </header>
    <main class="main">
      <router-view />
    </main>
  </div>
</template>

<script>
import socket from './socket.js'
import { api } from './api.js'
import { setLocale } from './i18n/index.js'
import ServiceStatusBar from './components/ServiceStatusBar.vue'

export default {
  name: 'App',
  components: { ServiceStatusBar },
  data() {
    return {
      connected: false,
      currentLang: localStorage.getItem('locale') || 'zh',
      inferenceLocationState: {
        location: 'pc',
        savedLocation: 'pc',
        boxIp: '',
        savedBoxIp: '',
        loaded: false,
      },
    }
  },
  provide() {
    return { inferenceLocationState: this.inferenceLocationState }
  },
  mounted() {
    // 具名 handler：beforeUnmount 必须带引用 off——无参 off(event) 会清掉该事件
    // 所有组件的监听（头部连接灯定格 bug 的根因）
    this._onConnect = () => { this.connected = true }
    this._onDisconnect = () => { this.connected = false }
    socket.on('connect', this._onConnect)
    socket.on('disconnect', this._onDisconnect)
    this.loadInferenceLocation()
  },
  beforeUnmount() {
    socket.off('connect', this._onConnect)
    socket.off('disconnect', this._onDisconnect)
  },
  methods: {
    async loadInferenceLocation() {
      try {
        const res = await api.getInferenceLocation()
        this.inferenceLocationState.location = res.location
        this.inferenceLocationState.savedLocation = res.location
        this.inferenceLocationState.boxIp = res.box_ip || ''
        this.inferenceLocationState.savedBoxIp = res.box_ip || ''
      } catch (e) {
        console.warn('load inference location failed:', e)
      } finally {
        this.inferenceLocationState.loaded = true
      }
    },
    toggleLocale() {
      const next = this.currentLang === 'zh' ? 'en' : 'zh'
      this.currentLang = next
      setLocale(next)
    },
  },
}
</script>

<style>
* { margin: 0; padding: 0; box-sizing: border-box; }
body { font-family: 'Segoe UI', system-ui, sans-serif; background: #f5f5f5; color: #333; }
.app { max-width: 1200px; margin: 0 auto; padding: 16px; }
.header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 0;
  border-bottom: 2px solid #333;
  margin-bottom: 16px;
  flex-wrap: wrap;
}
.header-left { display: flex; align-items: center; gap: 10px; }
.header h1 { font-size: 20px; margin: 0; }
.status-dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
.status-dot.online { background: #22c55e; }
.status-dot.offline { background: #ef4444; }
.status-text { font-size: 13px; color: #666; }
.nav { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.nav-link {
  color: #333;
  text-decoration: none;
  font-size: 14px;
  padding: 4px 10px;
  border-radius: 4px;
}
.nav-link:hover { background: #e5e7eb; }
.nav-link.active { background: #dbeafe; color: #1e40af; }
.lang-btn {
  padding: 4px 10px;
  background: #fff;
  border: 1px solid #d1d5db;
  border-radius: 4px;
  cursor: pointer;
  font-size: 13px;
}
.lang-btn:hover { background: #f3f4f6; }
.main { min-height: calc(100vh - 100px); }
@media (max-width: 640px) {
  .header { flex-direction: column; align-items: flex-start; }
  .nav { width: 100%; justify-content: flex-start; }
}
</style>
