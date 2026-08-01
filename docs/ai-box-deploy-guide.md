# AI 盒子统一部署使用指南

## 概述

本指南介绍如何通过 Web GUI 的统一部署页面，将语音服务部署到 AI 盒子（EAI_BOX）。系统支持两种架构模式：

| 模式 | 盒子职责 | PC 职责 | 适用场景 |
|------|----------|---------|----------|
| Bridge | 音频采集/播放 | 所有 AI 推理（唤醒、ASR、TTS、LLM） | 盒子性能有限，或需要快速迭代语音算法 |
| Distributed | 完整语音管线（唤醒+ASR+TTS） | LLM、视觉、机器人控制 | 盒子性能充足，需要低延迟语音交互 |

## 前置条件

1. AI 盒子已刷机并联网（与 PC 同一局域网）
2. PC 端已安装项目依赖：`uv sync --extra speech --extra dev --extra vision`
3. PC 端已启动 Web GUI：`uv run embodied-agent serve`
4. 已知 AI 盒子的 SSH 登录信息（IP、用户名、密码）

## 部署步骤

### 第一步：打开部署页面

在浏览器中访问 Web GUI（通常是 `http://localhost:8080`），点击导航栏的 **部署** 链接，进入 `/deploy` 页面。

### 第二步：选择架构模式

页面顶部有两个模式卡片，点击选择：

- **Bridge 模式**：盒子只做音频采集和播放，所有 AI 推理在 PC 端完成。选择此模式时，部署的是 `bridge_dist` 包。
- **分布式模式**：AI 盒子运行完整语音管线（唤醒+ASR+TTS），通过 TCP 连接 PC。选择此模式时，部署的是 `ai_box_dist` 包。

### 第三步：填写 SSH 配置

| 字段 | 说明 | 示例 |
|------|------|------|
| IP | AI 盒子的局域网 IP | `192.168.1.101` |
| 用户名 | SSH 登录用户名 | `bst` |
| 密码 | SSH 登录密码 | （每次部署时输入） |

**分布式模式额外字段：**

| 字段 | 说明 | 默认值 |
|------|------|--------|
| PC IP | PC 主控的 IP（盒子视角），留空则自动探测 | 自动探测 |
| PC 端口 | PC 端分布式服务监听端口 | `8766` |

### 第四步：测试连接

点击 **测试连接** 按钮，验证 SSH 连通性。成功会显示"连接成功"，失败会显示具体错误信息。

### 第五步：一键部署

点击 **一键部署** 按钮，系统将自动执行以下步骤：

1. 清理旧版本
2. 传输文件（代码 + 预打包 venv + 离线 wheel）
3. 解压/创建 Python 虚拟环境
4. 验证 piper-tts 可用性
5. 写入 `.env` 配置文件
6. 安装 systemd 用户服务
7. 启用 linger（服务持久化）
8. 健康检查

部署过程可能需要 1-3 分钟，请耐心等待。每个步骤的状态会实时显示在页面上，点击步骤可展开查看详细输出。

### 第六步：验证部署

部署完成后，点击 **状态** 按钮确认服务正在运行。也可以点击 **启动** / **停止** 手动控制服务。

## 语音状态面板

部署完成后，返回首页可以看到 **语音状态** 面板，实时显示语音链路状态：

| 状态 | 颜色 | 说明 |
|------|------|------|
| 待机 | 灰色 | 等待唤醒词 |
| 监听中 | 蓝色 | 正在监听环境音 |
| 已唤醒 | 黄色 | 检测到唤醒词 |
| 录音中 | 红色 | 正在录制语音指令 |
| 思考中 | 紫色 | ASR 识别完成，LLM 处理中 |
| 播报中 | 绿色 | TTS 合成并播放回复 |
| 错误 | 红色 | 发生异常 |

面板还显示最近 5 条状态流转历史，方便追踪语音交互过程。

## 预打包 venv 准备（PC 端操作）

由于 AI 盒子端 pip 通常不可用，需要在 PC 端预先打包 Python 虚拟环境：

```bash
# 在 PC 端（Windows）执行
cd deploy/linux/ai_box_dist

# 创建 venv（使用与盒子相同的 Python 版本）
python3 -m venv venv_box

# 安装依赖
venv_box/bin/pip install -r requirements.txt

# 打包（排除 __pycache__ 和 .pyc）
tar czf venv_box.tar.gz --exclude='__pycache__' --exclude='*.pyc' venv_box/

# 清理
rm -rf venv_box/
```

打包完成后，`venv_box.tar.gz` 会随部署自动传输到盒子并解压。

## 离线 wheel 备选方案

如果无法预打包 venv，可以将 wheel 文件放入 `wheels_aarch64/` 目录，部署时会自动传输并在盒子端离线安装：

```bash
# 下载 aarch64 架构的 wheel 文件
pip download piper-tts -d wheels_aarch64/ --platform manylinux2014_aarch64 --python-version 3.10 --no-deps
```

## 常见问题

### Q: 部署时提示"SSH 连接失败"

检查：
1. AI 盒子 IP 是否正确
2. 盒子是否已开机并联网
3. SSH 服务是否已启动（`systemctl status sshd`）
4. 用户名和密码是否正确

### Q: 部署时提示"piper-tts 未安装或不可用"

说明预打包的 venv 中缺少 piper-tts，或离线 wheel 不完整。解决方案：
1. 重新打包 venv，确保包含 piper-tts
2. 或检查 `wheels_aarch64/` 目录是否包含 `piper_tts` 的 wheel 文件

### Q: 服务启动后很快停止

检查：
1. 查看服务日志：`journalctl --user -u ai-box-client -f`
2. 确认 `.env` 配置正确（特别是 PC IP 和端口）
3. 确认 PC 端分布式服务已启动（`speech_mode=distributed`）

### Q: 语音状态面板不更新

检查：
1. 确认当前是 Distributed 模式（Bridge 模式暂不支持状态面板）
2. 确认 AI 盒子已连接到 PC（状态条中"语音"应显示"AI 盒子已连接"）
3. 检查浏览器控制台是否有 Socket.IO 连接错误

## 相关文件

| 文件 | 说明 |
|------|------|
| `src/embodied_agent/gui/ops/ai_box_deploy.py` | Distributed 模式部署器 |
| `src/embodied_agent/gui/frontend/src/views/DeployView.vue` | 部署页面前端 |
| `src/embodied_agent/gui/frontend/src/components/VoiceStatePanel.vue` | 语音状态面板 |
| `deploy/linux/ai_box_dist/setup.sh` | 盒子端安装脚本 |
| `deploy/linux/ai_box_dist/start.sh` | 盒子端启动脚本 |
| `deploy/linux/ai_box_dist/requirements.txt` | 盒子端 Python 依赖 |
