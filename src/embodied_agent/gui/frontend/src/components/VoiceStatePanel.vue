<template>
  <div class="panel voice-state-panel">
    <div class="panel-header">
      <h3>{{ $t('voiceState.title') }}</h3>
      <div class="state-indicator" :class="voiceState">
        <span class="state-dot"></span>
        <span class="state-label">{{ stateLabel }}</span>
      </div>
    </div>

    <!-- 状态详情 -->
    <div v-if="stateDetail" class="state-detail">
      <div class="detail-label">{{ $t('voiceState.detail') }}:</div>
      <div class="detail-content">{{ stateDetail }}</div>
    </div>

    <!-- 状态流转历史（最近5条） -->
    <div class="state-history">
      <div class="history-label">{{ $t('voiceState.history') }}:</div>
      <div class="history-list">
        <div
          v-for="(item, idx) in stateHistory"
          :key="idx"
          class="history-item"
          :class="item.state"
        >
          <span class="history-time">{{ item.time }}</span>
          <span class="history-state">{{ getStateLabel(item.state) }}</span>
          <span v-if="item.detail" class="history-detail">{{ item.detail }}</span>
        </div>
        <div v-if="stateHistory.length === 0" class="history-empty">
          {{ $t('voiceState.noHistory') }}
        </div>
      </div>
    </div>

    <!-- 状态图例 -->
    <div class="state-legend">
      <div class="legend-item">
        <span class="legend-dot idle"></span>
        <span>{{ $t('voiceState.idle') }}</span>
      </div>
      <div class="legend-item">
        <span class="legend-dot wakeup"></span>
        <span>{{ $t('voiceState.wakeup') }}</span>
      </div>
      <div class="legend-item">
        <span class="legend-dot thinking"></span>
        <span>{{ $t('voiceState.thinking') }}</span>
      </div>
      <div class="legend-item">
        <span class="legend-dot speaking"></span>
        <span>{{ $t('voiceState.speaking') }}</span>
      </div>
    </div>
  </div>
</template>

<script>
import socket from '../socket.js'

const STATE_LABELS = {
  idle: 'idle',
  listening: 'listening',
  wakeup: 'wakeup',
  recording: 'recording',
  thinking: 'thinking',
  speaking: 'speaking',
  error: 'error',
}

export default {
  name: 'VoiceStatePanel',
  data() {
    return {
      voiceState: 'idle',
      stateDetail: '',
      stateHistory: [],  // [{state, detail, time}]
      maxHistory: 5,
    }
  },
  computed: {
    stateLabel() {
      return this.getStateLabel(this.voiceState)
    },
  },
  mounted() {
    this._handler = (data) => {
      const now = new Date()
      const timeStr = now.toLocaleTimeString('zh-CN', { hour12: false })

      // 更新当前状态
      this.voiceState = data.state || 'idle'
      this.stateDetail = data.detail || ''

      // 添加到历史记录（去重：相同状态不重复记录）
      const lastItem = this.stateHistory[0]
      if (!lastItem || lastItem.state !== this.voiceState || lastItem.detail !== this.stateDetail) {
        this.stateHistory.unshift({
          state: this.voiceState,
          detail: this.stateDetail,
          time: timeStr,
        })
        // 限制历史长度
        if (this.stateHistory.length > this.maxHistory) {
          this.stateHistory = this.stateHistory.slice(0, this.maxHistory)
        }
      }
    }
    socket.on('voice.state', this._handler)
  },
  beforeUnmount() {
    socket.off('voice.state', this._handler)
  },
  methods: {
    getStateLabel(state) {
      const key = STATE_LABELS[state] || state
      return this.$t('voiceState.' + key)
    },
  },
}
</script>

<style scoped>
.panel {
  background: #fff;
  border-radius: 8px;
  padding: 16px;
  margin-bottom: 16px;
  box-shadow: 0 1px 3px rgba(0,0,0,.1);
}

.panel-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}

.panel-header h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  color: #374151;
}

/* 状态指示器 */
.state-indicator {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 12px;
  border-radius: 20px;
  font-size: 14px;
  font-weight: 500;
  transition: all 0.3s ease;
}

.state-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  animation: pulse 2s infinite;
}

.state-indicator.idle {
  background: #f3f4f6;
  color: #6b7280;
}
.state-indicator.idle .state-dot {
  background: #9ca3af;
}

.state-indicator.listening {
  background: #dbeafe;
  color: #1e40af;
}
.state-indicator.listening .state-dot {
  background: #3b82f6;
}

.state-indicator.wakeup {
  background: #fef3c7;
  color: #92400e;
}
.state-indicator.wakeup .state-dot {
  background: #f59e0b;
}

.state-indicator.recording {
  background: #fee2e2;
  color: #991b1b;
}
.state-indicator.recording .state-dot {
  background: #ef4444;
}

.state-indicator.thinking {
  background: #e0e7ff;
  color: #3730a3;
}
.state-indicator.thinking .state-dot {
  background: #6366f1;
}

.state-indicator.speaking {
  background: #dcfce7;
  color: #166534;
}
.state-indicator.speaking .state-dot {
  background: #22c55e;
}

.state-indicator.error {
  background: #fee2e2;
  color: #991b1b;
}
.state-indicator.error .state-dot {
  background: #dc2626;
}

@keyframes pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.5; }
}

/* 状态详情 */
.state-detail {
  background: #f9fafb;
  border-radius: 6px;
  padding: 10px 12px;
  margin-bottom: 12px;
  font-size: 14px;
}

.detail-label {
  color: #6b7280;
  font-size: 12px;
  margin-bottom: 4px;
}

.detail-content {
  color: #111827;
  font-weight: 500;
  word-break: break-all;
}

/* 状态历史 */
.state-history {
  margin-bottom: 12px;
}

.history-label {
  color: #6b7280;
  font-size: 12px;
  margin-bottom: 6px;
}

.history-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.history-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-radius: 4px;
  font-size: 13px;
  background: #f9fafb;
  border-left: 3px solid #d1d5db;
}

.history-item.wakeup { border-left-color: #f59e0b; }
.history-item.thinking { border-left-color: #6366f1; }
.history-item.speaking { border-left-color: #22c55e; }
.history-item.error { border-left-color: #dc2626; }

.history-time {
  color: #9ca3af;
  font-size: 11px;
  min-width: 65px;
}

.history-state {
  font-weight: 500;
  min-width: 60px;
}

.history-detail {
  color: #4b5563;
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.history-empty {
  color: #9ca3af;
  font-size: 13px;
  font-style: italic;
  padding: 8px;
  text-align: center;
}

/* 状态图例 */
.state-legend {
  display: flex;
  gap: 16px;
  padding-top: 12px;
  border-top: 1px solid #e5e7eb;
}

.legend-item {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: #6b7280;
}

.legend-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}

.legend-dot.idle { background: #9ca3af; }
.legend-dot.wakeup { background: #f59e0b; }
.legend-dot.thinking { background: #6366f1; }
.legend-dot.speaking { background: #22c55e; }
</style>
