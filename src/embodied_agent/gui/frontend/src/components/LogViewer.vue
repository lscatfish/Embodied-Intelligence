<!-- SPDX-License-Identifier: Apache-2.0 -->
<template>
  <div class="panel log-viewer">
    <div class="toolbar">
      <h3>{{ $t('logViewer.title') }}</h3>
      <div class="sources">
        <label v-for="s in sourceList" :key="s.key" :class="['chip', s.key, { off: !enabled[s.key] }]">
          <input type="checkbox" v-model="enabled[s.key]" />
          {{ $t('logViewer.sources.' + s.key) }}
        </label>
      </div>
      <input class="search" v-model="search" :placeholder="$t('logViewer.searchPlaceholder')" />
      <button :class="['follow-btn', { on: showDebug }]" @click="showDebug = !showDebug">{{ $t('logViewer.debug') }}</button>
      <button :class="['follow-btn', { on: autoFollow }]" @click="toggleFollow">{{ $t('logViewer.follow') }}</button>
      <span class="new-indicator" v-if="newCount > 0 && !autoFollow" @click="scrollToBottom">↓ {{ newCount }} {{ $t('logViewer.newEntries') }}</span>
    </div>
    <div class="log-list" ref="list" @scroll="onScroll">
      <div v-if="loadingOlder" class="loading">{{ $t('logViewer.loadingOlder') }}</div>
      <!-- 有界渲染（issue #1078）：窗口外的行以等高 spacer 占位，DOM 节点数恒定 -->
      <div :style="{ height: visibleSlice.topPad + 'px' }"></div>
      <div v-for="(l, i) in visibleSlice.items" :key="visibleSlice.first + i" class="log-line" :class="l.level">
        <span class="time">{{ l.time ? l.time.slice(11, 23) : '--:--:--.---' }}</span>
        <span class="src" :class="l.source">{{ $t('logViewer.sourceLabels.' + l.source) }}</span>
        <span class="msg">{{ l.message }}</span>
      </div>
      <div :style="{ height: visibleSlice.bottomPad + 'px' }"></div>
    </div>
  </div>
</template>

<script>
import socket from '../socket.js'
import { api } from '../api.js'

const SOURCE_LIST = [
  { key: 'agent' },
  { key: 'speech' },
  { key: 'eai_box' },
]
const TAIL_N = 500
// 有界渲染（issue #1078，设计文档「可见窗口」要求）：日志行等高（.log-list 显式
// line-height），按滚动位置只渲染视口上下各 VIEWPORT_PAD 行 + 等高 spacer 占位
const LINE_HEIGHT_PX = 20
const VIEWPORT_PAD = 10
// live 缓冲软上限：超限丢最旧 live 条目（更早历史经 loadOlder 从文件续读），
// 限住 entries 规模 = 限住每次 push 的 filtered 全量重算与响应式内存
const MAX_ENTRIES = 20000

export default {
  name: 'LogViewer',
  data() {
    return {
      sourceList: SOURCE_LIST,
      enabled: { agent: true, speech: true, eai_box: true },
      search: '',
      showDebug: false,       // DEBUG 级（wire 收发）默认隐藏，文件里全量保留
      autoFollow: true,
      entries: [],          // 已加载条目（按 time 升序；live 侧超 MAX_ENTRIES 丢最旧）
      scrollTop: 0,         // 可见窗口定位（onScroll 同步）
      viewportHeight: 320,  // 渲染窗口高度基准（.log-list max-height）
      newCount: 0,
      loadingOlder: false,
      fileBySource: {},     // 每源当前读取的文件名（翻页用）
      oldestBySource: {},   // 每源当前最旧 time（翻页游标）
      noMore: {},           // 毐源已无更早条目
    }
  },
  computed: {
    filtered() {
      const s = this.search.trim().toLowerCase()
      const out = []
      for (const l of this.entries) {
        if (!this.enabled[l.source]) continue
        if (l.level === 'debug' && !this.showDebug) continue
        if (s && !l.message.toLowerCase().includes(s)) continue
        out.push(l)
      }
      return out
    },
    // 可见窗口切片：窗口外条目不进 DOM，spacer 撑起等高滚动区
    visibleSlice() {
      const total = this.filtered.length
      const first = Math.max(0, Math.floor(this.scrollTop / LINE_HEIGHT_PX) - VIEWPORT_PAD)
      const count = Math.ceil(this.viewportHeight / LINE_HEIGHT_PX) + VIEWPORT_PAD * 2
      const last = Math.min(total, first + count)
      return {
        first,
        items: this.filtered.slice(first, last),
        topPad: first * LINE_HEIGHT_PX,
        bottomPad: (total - last) * LINE_HEIGHT_PX,
      }
    },
  },
  watch: {
    enabled: {
      deep: true,
      handler() { if (this.autoFollow) this.$nextTick(() => this.scrollToBottom()) },
    },
    search() { if (this.autoFollow) this.$nextTick(() => this.scrollToBottom()) },
  },
  async mounted() {
    socket.on('log.entry', this.onLogEntry)
    this.viewportHeight = this.$refs.list?.clientHeight || this.viewportHeight
    await this.loadInitial()
    this.$nextTick(() => this.scrollToBottom())
  },
  beforeUnmount() {
    socket.off('log.entry', this.onLogEntry)
  },
  methods: {
    async loadInitial() {
      this.fileBySource = {}
      this.oldestBySource = {}
      this.noMore = {}
      const merged = []
      await Promise.all(SOURCE_LIST.map(async (s) => {
        try {
          const filesRes = await api.getLogFiles(s.key)
          const file = filesRes.files && filesRes.files[0] && filesRes.files[0].name
          if (!file) return
          this.fileBySource[s.key] = file
          const res = await api.readLogTail(s.key, file, TAIL_N)
          const items = res.entries || []
          for (const e of items) merged.push(e)
          if (items.length) this.oldestBySource[s.key] = items[0].time
        } catch (e) { /* 单源失败不影响其他 */ }
      }))
      merged.sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : 0))
      this.entries = merged
    },
    onLogEntry(entry) {
      this.entries.push(entry)
      // live 软上限：超限丢最旧一条并把该源翻页游标前移到它，loadOlder 从文件
      // 续读被丢区间（游标只前移，不回退、不断档）
      if (this.entries.length > MAX_ENTRIES) {
        const oldest = this.entries.shift()
        this.oldestBySource[oldest.source] = oldest.time
      }
      const passes = this.enabled[entry.source]
        && (entry.level !== 'debug' || this.showDebug)
        && (!this.search || entry.message.toLowerCase().includes(this.search.toLowerCase()))
      if (this.autoFollow && passes) {
        this.$nextTick(() => this.scrollToBottom())
      } else if (passes) {
        this.newCount++
      }
    },
    atBottom() {
      const el = this.$refs.list
      if (!el) return true
      return el.scrollHeight - el.scrollTop - el.clientHeight < 40
    },
    onScroll() {
      const el = this.$refs.list
      if (!el) return
      this.scrollTop = el.scrollTop
      this.viewportHeight = el.clientHeight || this.viewportHeight
      if (this.atBottom()) {
        this.autoFollow = true
        this.newCount = 0
      } else {
        this.autoFollow = false
        if (el.scrollTop < 40 && !this.loadingOlder) this.loadOlder()
      }
    },
    async loadOlder() {
      if (this.loadingOlder) return
      this.loadingOlder = true
      try {
        const el = this.$refs.list
        const prevHeight = el.scrollHeight
        let anyNew = false
        for (const s of SOURCE_LIST) {
          if (this.noMore[s.key]) continue
          const before = this.oldestBySource[s.key]
          const file = this.fileBySource[s.key]
          if (!before || !file) continue
          try {
            const res = await api.readLogBefore(s.key, file, before, TAIL_N)
            const older = res.entries || []
            if (older.length) {
              this.entries.unshift(...older)
              this.oldestBySource[s.key] = older[0].time
              anyNew = true
            } else {
              this.noMore[s.key] = true
            }
          } catch (e) { /* ignore */ }
        }
        this.$nextTick(() => { el.scrollTop += el.scrollHeight - prevHeight })
      } finally {
        this.loadingOlder = false
      }
    },
    toggleFollow() {
      this.autoFollow = !this.autoFollow
      if (this.autoFollow) this.scrollToBottom()
    },
    scrollToBottom() {
      const el = this.$refs.list
      if (el) el.scrollTop = el.scrollHeight
      this.newCount = 0
    },
  },
}
</script>

<style scoped>
.panel { background: #fff; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.1); }
.toolbar { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; flex-wrap: wrap; }
.toolbar h3 { font-size: 14px; margin: 0; }
.sources { display: flex; gap: 6px; }
.chip { font-size: 12px; padding: 2px 8px; border-radius: 10px; cursor: pointer; display: flex; align-items: center; gap: 4px; user-select: none; }
.chip input { margin: 0; }
.chip.agent { background: #dbeafe; color: #1e40af; }
.chip.speech { background: #ede9fe; color: #5b21b6; }
.chip.eai_box { background: #ffedd5; color: #9a3412; }
.chip.off { opacity: .4; }
.search { padding: 3px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 12px; width: 140px; }
.follow-btn { padding: 3px 10px; border: 1px solid #d1d5db; border-radius: 4px; background: #f3f4f6; cursor: pointer; font-size: 12px; }
.follow-btn.on { background: #22c55e; color: #fff; border-color: #22c55e; }
.new-indicator { font-size: 12px; color: #2563eb; cursor: pointer; margin-left: auto; }
.log-list { max-height: 320px; overflow-y: auto; font-family: monospace; font-size: 12px; line-height: 20px; }
.log-line { white-space: nowrap; }
.log-line.error .msg { color: #dc2626; }
.log-line.warning .msg { color: #d97706; }
.time { color: #999; }
.src { display: inline-block; min-width: 46px; font-weight: 600; }
.src.agent { color: #2563eb; }
.src.speech { color: #7c3aed; }
.src.eai_box { color: #ea580c; }
.msg { color: #333; }
.loading { color: #888; font-style: italic; }
</style>
