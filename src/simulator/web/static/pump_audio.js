// SPDX-License-Identifier: Apache-2.0
// 吸盘工作音独立件（issue #871）：WebAudio 程序合成真空泵抽气声，自 app.js 独立成
// ES module。零素材文件：白噪声 → 带通滤波（泵腔气流"嘶"声）→ 低频振荡调制增益
// （"噜噜"抽气节奏），听感像小型真空泵连续运转；音量克制（主增益 0.05）。以面板
// 视图 pump_on 为唯一真源（判定走 panel_logic.shouldRunSuctionPump 单一实现，不复制）：
// TCP 协议侧抓放经视图轮询同样触发/停止声音。app.js 只 import 本件、保留播停调用点
// 与首次手势解锁监听。
import { shouldRunSuctionPump } from "./panel_logic.js";

// 泵音是全局唯一音源，沿用搬迁前对象字面量的单例用法：ensure/start/stop 全部为
// static 方法、ctx/nodes 为 static 字段（this 即类本身，经类直接调用
// PumpAudio.ensure()/start()/stop()，与对象字面量语义逐字一致）。**必须 static**：
// 类实例方法挂在原型上、不在类对象上，面板轮询的静态调用（app.js 与 applyPumpSound
// 都经类直接调）拿不到，会抛 TypeError。
export class PumpAudio {
  static ctx = null;
  static nodes = null; // { source, pulse, lfo }：运行中的音源节点；null = 未开播
  static ensure() {
    if (!this.ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return false;
      this.ctx = new AC();
    }
    if (this.ctx.state === "suspended") this.ctx.resume();
    return this.ctx.state === "running";
  }
  static start() {
    if (this.nodes || !this.ensure()) return;
    const ctx = this.ctx;
    const master = ctx.createGain();
    master.gain.value = 0.05; // 音量克制
    master.connect(ctx.destination);
    // 抽气噪声：白噪声 → 带通滤波
    const bufferSize = Math.floor(ctx.sampleRate * 2);
    const buffer = ctx.createBuffer(1, bufferSize, ctx.sampleRate);
    const data = buffer.getChannelData(0);
    for (let i = 0; i < bufferSize; i += 1) data[i] = Math.random() * 2 - 1;
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.loop = true;
    const filter = ctx.createBiquadFilter();
    filter.type = "bandpass";
    filter.frequency.value = 700;
    filter.Q.value = 0.8;
    source.connect(filter);
    filter.connect(master);
    // 泵体低频脉动：55Hz 正弦 + 12Hz 振荡经深度增益调制幅度（"噜噜"节奏，幅度恒 ≥ 0）
    const pulse = ctx.createOscillator();
    pulse.type = "sine";
    pulse.frequency.value = 55;
    const pulseGain = ctx.createGain();
    pulseGain.gain.value = 0.5;
    const lfo = ctx.createOscillator();
    lfo.frequency.value = 12;
    const lfoDepth = ctx.createGain();
    lfoDepth.gain.value = 0.5;
    lfo.connect(lfoDepth);
    lfoDepth.connect(pulseGain.gain);
    pulse.connect(pulseGain);
    pulseGain.connect(master);
    source.start();
    pulse.start();
    lfo.start();
    this.nodes = { source, pulse, lfo };
  }
  static stop() {
    if (!this.nodes) return;
    this.nodes.source.stop();
    this.nodes.pulse.stop();
    this.nodes.lfo.stop();
    this.nodes = null;
  }
}

// pump_on → 播停接线（判定纯逻辑在 panel_logic.shouldRunSuctionPump，本函数只调启停）
export function applyPumpSound(view) {
  if (shouldRunSuctionPump(view?.toolhead?.pump_on)) PumpAudio.start();
  else PumpAudio.stop();
}
