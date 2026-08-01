# 2026-07-31 统一部署页面与语音状态面板

## 修改文件清单

### 新增文件（4 个）

| 文件 | 说明 |
|------|------|
| `src/embodied_agent/gui/ops/ai_box_deploy.py` | Distributed 模式部署器（AiBoxDistDeployer） |
| `src/embodied_agent/gui/frontend/src/views/DeployView.vue` | 统一部署页面（/deploy 路由） |
| `src/embodied_agent/gui/frontend/src/components/VoiceStatePanel.vue` | 语音状态实时面板组件 |
| `tests/gui/test_ai_box_deploy.py` | 部署器单元测试（7 个用例） |

### 修改文件（14 个）

| 文件 | 变更内容 |
|------|----------|
| `src/embodied_agent/gui/routes.py` | 新增 5 个 Distributed 部署 API 路由 + 语音状态推送接口 |
| `src/embodied_agent/gui/server.py` | GuiServer 注册语音状态回调，推送 voice.state 到前端 |
| `src/embodied_agent/distributed/server.py` | DistributedServer 新增语音状态跟踪（idle/wakeup/thinking/speaking） |
| `src/embodied_agent/gui/frontend/src/router/index.js` | 添加 /deploy 路由 |
| `src/embodied_agent/gui/frontend/src/App.vue` | 导航栏添加部署入口 |
| `src/embodied_agent/gui/frontend/src/api.js` | 添加 5 个 Distributed API 调用 + voice.state 事件 |
| `src/embodied_agent/gui/frontend/src/views/HomeView.vue` | 首页集成 VoiceStatePanel 组件 |
| `src/embodied_agent/gui/frontend/src/locales/zh.json` | 部署页 + 语音状态面板中文文案 |
| `src/embodied_agent/gui/frontend/src/locales/en.json` | 部署页 + 语音状态面板英文文案 |
| `deploy/linux/ai_box_dist/setup.sh` | 支持预打包 venv_box.tar.gz 解压 + 离线 wheel 安装 |
| `deploy/linux/ai_box_dist/start.sh` | 优先使用 venv_box/bin/python |
| `deploy/linux/ai_box_dist/requirements.txt` | 新增 piper-tts 依赖 |
| `deploy/linux/ai_box_dist/README.md` | 更新部署文档（piper-tts 说明） |
| `deploy/linux/bridge_dist/.env` | 更新 PC IP 地址 |

## 功能点详述

### 1. 统一部署页面（/deploy）

Web GUI 新增 `/deploy` 路由，将 Bridge 模式和 Distributed 模式的部署操作统一到一个页面：

- **模式选择卡片**：Bridge 模式（盒子只做音频采集/播放）vs Distributed 模式（盒子做完整语音管线）
- **SSH 配置表单**：IP、用户名、密码；Distributed 模式额外显示 PC IP 和端口配置
- **操作按钮**：测试连接、一键部署、启动、停止、状态查询
- **步骤进度展示**：部署过程分步骤展示，每步可折叠查看详细输出

### 2. Distributed 模式部署器（AiBoxDistDeployer）

`src/embodied_agent/gui/ops/ai_box_deploy.py` 实现通过 SSH 完成 ai_box_dist 一键部署：

**部署流程（8 个步骤）：**
1. 清理旧版本 — `rm -rf` 远程目录并重建
2. 传输文件 — SFTP 传输代码文件 + venv_box.tar.gz + wheels/
3. 解压/创建 venv — 优先解压预打包 venv，否则用离线 wheel 创建
4. 验证 piper-tts — 防止部署后 TTS 静默失败
5. 写入 .env 配置 — PC IP + 端口 + 可选模型路径
6. 安装 systemd 服务 — 写 unit 文件 + daemon-reload + enable + restart
7. enable-linger — 允许用户服务在 SSH 断开后继续运行
8. 健康检查 — 确认服务 is-active

**关键设计决策：**
- 预打包 venv 解决盒子端 pip 不可用问题（`venv_box.tar.gz` 在 PC 端预先打包）
- 离线 wheel 目录作为备选方案（`wheels_aarch64/` 下 24 个 .whl 文件）
- CRLF → LF 自动转换（Windows 工作区检出的 shell 脚本在盒子 bash 上需要 LF）
- 模型路径通过 `.env` 注入（利用 pydantic-settings 环境变量覆盖默认路径）

### 3. 语音状态实时面板（VoiceStatePanel）

`src/embodied_agent/gui/frontend/src/components/VoiceStatePanel.vue` 实时显示语音链路状态：

**状态机：**
```
idle → listening → wakeup → recording → thinking → speaking → idle
```

**功能：**
- 当前状态指示器（彩色圆点 + 文字标签，带脉冲动画）
- 状态详情显示（如识别到的文本）
- 最近 5 条状态流转历史
- 状态图例说明

**数据流：**
```
DistributedServer._set_voice_state()
  → GuiServer.push_voice_state()
    → Socket.IO emit "voice.state"
      → VoiceStatePanel 接收并更新 UI
```

### 4. 预打包 venv 支持

`setup.sh` 和 `start.sh` 修改支持三级回退：

```
venv_box.tar.gz（预打包，优先）
  → venv_box/（已解压，次之）
    → wheels/（离线 wheel 创建，备选）
      → pip install（在线安装，最后手段）
```

### 5. piper-tts 集成

- `requirements.txt` 新增 `piper-tts>=1.2.0`
- 部署流程中显式验证 piper-tts 可用性
- 分布式模式下 WAV 文件映射为中文文本通过 TTS 合成播报

## 测试结果

- 新增 7 个单元测试全部通过：
  - `test_init_defaults` — 默认参数初始化
  - `test_init_custom_remote_dir` — 自定义远程目录
  - `test_init_model_paths` — 模型路径配置
  - `test_deploy_ssh_failure` — SSH 连接失败处理
  - `test_deploy_success` — 完整部署流程（mock SSH）
  - `test_write_env_with_model_paths` — .env 模型路径写入
  - `test_health_check_failure` — 健康检查失败处理
- 已有 8 个测试失败为基线问题（speech_mode 默认值变更导致），与本次修改无关
- lint 检查全部通过

## 遗留问题

- `venv_box.tar.gz` 需要在 PC 端预先打包（后续可添加打包脚本）
- 语音状态面板目前只支持 Distributed 模式，Bridge 模式需要额外适配
