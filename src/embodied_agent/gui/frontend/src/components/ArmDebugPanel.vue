<template>
  <div class="panel arm-panel">
    <h3>
      {{ $t('debugView.arm.title') }}
      <span class="badge" :class="connected ? 'ok' : 'fail'">{{ connected ? $t('debugView.arm.online') : $t('debugView.arm.offline') }}</span>
      <button class="estop" @click="estop">{{ $t('debugView.arm.estop') }}</button>
    </h3>

    <!-- 实时位姿（250ms 轮询） -->
    <div class="pose-grid" v-if="pose">
      <div><span>X</span><b>{{ (pose.x * 1000).toFixed(1) }}</b><i>mm</i></div>
      <div><span>Y</span><b>{{ (pose.y * 1000).toFixed(1) }}</b><i>mm</i></div>
      <div><span>Z</span><b>{{ (pose.z * 1000).toFixed(1) }}</b><i>mm</i></div>
      <div><span>Roll</span><b>{{ pose.rx_deg.toFixed(1) }}</b><i>°</i></div>
      <div><span>Pitch</span><b>{{ pose.ry_deg.toFixed(1) }}</b><i>°</i></div>
      <div><span>Yaw</span><b>{{ pose.rz_deg.toFixed(1) }}</b><i>°</i></div>
    </div>

    <!-- 调节滑块 -->
    <div class="sliders">
      <label>{{ $t('debugView.arm.speed') }}:
        <input type="range" min="0.01" max="0.25" step="0.01" v-model.number="speed" @change="setSpeed" />
        <b>{{ speed.toFixed(2) }}</b> m/s</label>
      <label>{{ $t('debugView.arm.posStep') }}:
        <input type="range" min="1" max="50" step="1" v-model.number="posStep" />
        <b>{{ posStep }}</b> mm</label>
      <label>{{ $t('debugView.arm.rotStep') }}:
        <input type="range" min="1" max="30" step="1" v-model.number="rotStep" />
        <b>{{ rotStep }}</b> °</label>
    </div>

    <div class="jog-area">
      <!-- 平移键 -->
      <div class="key-group">
        <div class="group-title">{{ $t('debugView.arm.translate') }}</div>
        <div class="pad">
          <button @mousedown.prevent="startJog('x', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('x', 1)" @touchend="stopJog">X+<small>W</small></button>
          <button @mousedown.prevent="startJog('x', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('x', -1)" @touchend="stopJog">X-<small>S</small></button>
          <button @mousedown.prevent="startJog('y', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('y', 1)" @touchend="stopJog">Y+<small>D</small></button>
          <button @mousedown.prevent="startJog('y', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('y', -1)" @touchend="stopJog">Y-<small>A</small></button>
          <button @mousedown.prevent="startJog('z', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('z', 1)" @touchend="stopJog">Z+<small>Q</small></button>
          <button @mousedown.prevent="startJog('z', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('z', -1)" @touchend="stopJog">Z-<small>E</small></button>
        </div>
      </div>

      <!-- 旋转键 -->
      <div class="key-group">
        <div class="group-title">{{ $t('debugView.arm.rotate') }}</div>
        <div class="pad">
          <button @mousedown.prevent="startJog('roll', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('roll', 1)" @touchend="stopJog">Roll+<small>O</small></button>
          <button @mousedown.prevent="startJog('roll', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('roll', -1)" @touchend="stopJog">Roll-<small>U</small></button>
          <button @mousedown.prevent="startJog('pitch', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('pitch', 1)" @touchend="stopJog">Pitch+<small>I</small></button>
          <button @mousedown.prevent="startJog('pitch', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('pitch', -1)" @touchend="stopJog">Pitch-<small>K</small></button>
          <button @mousedown.prevent="startJog('yaw', 1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('yaw', 1)" @touchend="stopJog">Yaw+<small>L</small></button>
          <button @mousedown.prevent="startJog('yaw', -1)" @mouseup="stopJog" @mouseleave="stopJog" @touchstart.prevent="startJog('yaw', -1)" @touchend="stopJog">Yaw-<small>J</small></button>
        </div>
      </div>
    </div>

    <!-- 键盘说明 -->
    <details class="kbd-help">
      <summary>{{ $t('debugView.arm.kbdHelp') }}</summary>
      <p class="kbd-hint">{{ $t('debugView.arm.kbdHint') }}</p>
      <ul class="kbd-list">
        <li><kbd>W</kbd>/<kbd>S</kbd> → X+ / X-</li>
        <li><kbd>A</kbd>/<kbd>D</kbd> → Y- / Y+</li>
        <li><kbd>Q</kbd>/<kbd>E</kbd> → Z+ / Z-</li>
        <li><kbd>U</kbd>/<kbd>O</kbd> → Roll- / Roll+</li>
        <li><kbd>I</kbd>/<kbd>K</kbd> → Pitch+ / Pitch-</li>
        <li><kbd>J</kbd>/<kbd>L</kbd> → Yaw- / Yaw+</li>
      </ul>
    </details>

    <!-- 点位快捷 -->
    <div class="waypoints">
      <select v-model="wpName">
        <option v-for="w in waypoints" :key="w.key" :value="w.key">{{ w.note }}</option>
      </select>
      <button @click="goto">{{ $t('debugView.arm.goto') }}</button>
      <input v-model="saveName" :placeholder="$t('debugView.arm.saveName')" />
      <button @click="save">{{ $t('debugView.arm.save') }}</button>
    </div>

    <!-- 辅助动作 -->
    <div class="aux">
      <button @click="home">{{ $t('debugView.arm.home') }}</button>
      <button @click="grip">{{ $t('debugView.arm.grip') }}</button>
      <button @click="release">{{ $t('debugView.arm.release') }}</button>
      <button @click="toggleLight">{{ $t('debugView.arm.light') }} {{ lightOn ? 'ON' : 'OFF' }}</button>
    </div>

    <p v-if="msg" class="msg" :class="msg.ok ? 'ok' : 'fail'">{{ msg.text }}</p>
  </div>
</template>

<script>
import { api } from '../api.js'

// 键盘码 -> [axis, dir]
const KBD_MAP = {
  KeyW: ['x', 1], KeyS: ['x', -1],
  KeyD: ['y', 1], KeyA: ['y', -1],
  KeyQ: ['z', 1], KeyE: ['z', -1],
  KeyO: ['roll', 1], KeyU: ['roll', -1],
  KeyI: ['pitch', 1], KeyK: ['pitch', -1],
  KeyL: ['yaw', 1], KeyJ: ['yaw', -1],
}

const POLL_MS = 250
const JOG_INTERVAL_MS = 200

export default {
  name: 'ArmDebugPanel',
  data() {
    return {
      pose: null,
      connected: false,
      speed: 0.10,
      posStep: 10,
      rotStep: 5,
      lightOn: false,
      waypoints: [],
      wpName: '',
      saveName: '',
      msg: null,
      jogTimer: null,
      jogAxis: null,
      pollTimer: null,
    }
  },
  mounted() {
    this.poll()
    this.pollTimer = setInterval(this.poll, POLL_MS)
    window.addEventListener('keydown', this.onKeydown)
    window.addEventListener('keyup', this.onKeyup)
    window.addEventListener('blur', this.stopJog)
    document.addEventListener('visibilitychange', this.onVisibility)
    this.loadWaypoints()
  },
  beforeUnmount() {
    clearInterval(this.pollTimer)
    this.stopJog()
    window.removeEventListener('keydown', this.onKeydown)
    window.removeEventListener('keyup', this.onKeyup)
    window.removeEventListener('blur', this.stopJog)
    document.removeEventListener('visibilitychange', this.onVisibility)
  },
  methods: {
    show(ok, text) { this.msg = { ok, text } },
    async poll() {
      try {
        const [p, s] = await Promise.all([api.debugArmPose(), api.debugArmStatus()])
        this.pose = p
        this.connected = !!s.connected
      } catch (e) {
        this.connected = false
      }
    },
    async loadWaypoints() {
      try {
        const res = await api.getWaypoints()
        this.waypoints = Object.entries(res).map(([k, v]) => ({ key: k, note: v.note || k }))
        if (this.waypoints.length && !this.wpName) this.wpName = this.waypoints[0].key
      } catch (e) { /* 忽略 */ }
    },
    async setSpeed() {
      try { await api.debugArmSpeed(this.speed) }
      catch (e) { this.show(false, String(e)) }
    },
    stepFor(axis) { return ['x', 'y', 'z'].includes(axis) ? this.posStep : this.rotStep },
    async jog(axis, dir) {
      try { await api.debugArmJog(axis, dir, this.stepFor(axis)) }
      catch (e) { this.show(false, String(e)); this.stopJog() }
    },
    startJog(axis, dir) {
      if (this.jogAxis) return
      this.jogAxis = axis
      // 递归 setTimeout：等上一次 jog 完成才排下一次，避免命令堆积（松手即停更可靠）
      const loop = async () => {
        if (!this.jogAxis) return
        await this.jog(axis, dir)
        if (this.jogAxis) this.jogTimer = setTimeout(loop, JOG_INTERVAL_MS)
      }
      loop()
    },
    stopJog() {
      if (this.jogTimer) { clearTimeout(this.jogTimer); this.jogTimer = null }
      if (this.jogAxis) {
        api.debugArmJogStop().catch(() => {})
        this.jogAxis = null
      }
    },
    onKeydown(e) {
      if (e.repeat) return
      const m = KBD_MAP[e.code]
      if (!m) return
      e.preventDefault()
      this.startJog(m[0], m[1])
    },
    onKeyup(e) {
      if (!KBD_MAP[e.code]) return
      this.stopJog()
    },
    onVisibility() { if (document.hidden) this.stopJog() },
    async estop() {
      try { await api.debugArmJogStop(); this.show(true, this.$t('debugView.arm.stopped')) }
      catch (e) { this.show(false, String(e)) }
    },
    async goto() {
      try { await api.debugArmGoto(this.wpName); this.show(true, this.$t('debugView.arm.gotoOk', { name: this.wpName })) }
      catch (e) { this.show(false, String(e)) }
    },
    async save() {
      if (!this.saveName) return
      try { await api.debugArmSave(this.saveName); this.show(true, this.$t('debugView.arm.saveOk', { name: this.saveName })); this.loadWaypoints() }
      catch (e) { this.show(false, String(e)) }
    },
    async home() {
      try { await api.debugArmHome(); this.show(true, this.$t('debugView.arm.homeOk')) }
      catch (e) { this.show(false, String(e)) }
    },
    async grip() {
      try { await api.debugArmGrip(); this.show(true, this.$t('debugView.arm.gripOk')) }
      catch (e) { this.show(false, String(e)) }
    },
    async release() {
      try { await api.debugArmRelease(); this.show(true, this.$t('debugView.arm.releaseOk')) }
      catch (e) { this.show(false, String(e)) }
    },
    async toggleLight() {
      this.lightOn = !this.lightOn
      try { await api.debugArmLight(this.lightOn) }
      catch (e) { this.show(false, String(e)) }
    },
  },
}
</script>

<style scoped>
.arm-panel { background: #fff; border-radius: 8px; padding: 12px 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
h3 { font-size: 14px; margin-bottom: 10px; display: flex; align-items: center; gap: 12px; }
.badge { font-size: 12px; padding: 2px 8px; border-radius: 999px; font-weight: normal; background: #f3f4f6; color: #6b7280; }
.badge.ok { background: #dcfce7; color: #166534; }
.badge.fail { background: #fee2e2; color: #991b1b; }
.estop { margin-left: auto; background: #dc2626; color: #fff; border: none; border-radius: 4px; padding: 4px 14px; cursor: pointer; font-size: 13px; font-weight: bold; }
.estop:hover { background: #b91c1c; }
.pose-grid { display: grid; grid-template-columns: repeat(6, 1fr); gap: 8px; margin-bottom: 12px; }
.pose-grid div { background: #f9fafb; border-radius: 4px; padding: 6px 8px; text-align: center; }
.pose-grid span { display: block; font-size: 11px; color: #6b7280; }
.pose-grid b { font-size: 15px; font-family: monospace; }
.pose-grid i { font-size: 11px; color: #9ca3af; font-style: normal; margin-left: 2px; }
.sliders { display: flex; flex-direction: column; gap: 6px; margin-bottom: 12px; }
.sliders label { font-size: 13px; display: flex; align-items: center; gap: 6px; }
.sliders input[type=range] { flex: 1; max-width: 200px; }
.sliders b { font-family: monospace; min-width: 40px; }
.jog-area { display: flex; gap: 24px; margin-bottom: 12px; flex-wrap: wrap; }
.key-group .group-title { font-size: 12px; color: #6b7280; margin-bottom: 6px; }
.pad { display: grid; grid-template-columns: repeat(3, 64px); gap: 6px; }
.pad button { position: relative; height: 40px; background: #3b82f6; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; user-select: none; }
.pad button:hover { background: #2563eb; }
.pad button:active { background: #1d4ed8; }
.pad button small { position: absolute; top: 2px; right: 4px; font-size: 10px; opacity: .7; }
.kbd-help { margin-bottom: 12px; font-size: 13px; }
.kbd-help summary { cursor: pointer; color: #2563eb; }
.kbd-hint { color: #6b7280; font-size: 12px; margin: 6px 0; }
.kbd-list { list-style: none; padding: 0; display: grid; grid-template-columns: repeat(3, 1fr); gap: 4px; }
.kbd-list kbd { background: #f3f4f6; border: 1px solid #d1d5db; border-radius: 3px; padding: 1px 5px; font-size: 11px; font-family: monospace; }
.waypoints { display: flex; gap: 6px; align-items: center; margin-bottom: 10px; flex-wrap: wrap; }
.waypoints select, .waypoints input { padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; }
.waypoints input { flex: 1; min-width: 120px; }
.waypoints button { padding: 4px 12px; background: #3b82f6; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
.aux { display: flex; gap: 6px; flex-wrap: wrap; }
.aux button { padding: 5px 14px; background: #6b7280; color: #fff; border: none; border-radius: 4px; cursor: pointer; font-size: 13px; }
.aux button:hover { background: #4b5563; }
.msg { font-size: 13px; margin-top: 8px; }
.msg.ok { color: #166534; }
.msg.fail { color: #991b1b; }
</style>
