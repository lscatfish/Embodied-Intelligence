const BASE = '/api'

async function request(method, path, body = null) {
  const opts = { method, headers: { 'Content-Type': 'application/json' } }
  if (body) opts.body = JSON.stringify(body)
  const res = await fetch(`${BASE}${path}`, opts)
  const text = await res.text()
  let data
  try { data = JSON.parse(text) } catch { data = { detail: text } }
  if (!res.ok) {
    // detail 可能是结构化对象（如标定未就绪的 reason/waypoint），保留给调用方判断
    const msg = typeof data.detail === 'object' && data.detail !== null
      ? (data.detail.message || JSON.stringify(data.detail))
      : (data.detail || `HTTP ${res.status}`)
    const err = new Error(msg)
    err.status = res.status
    err.detail = data.detail
    throw err
  }
  return data
}

export const api = {
  getConfig: () => request('GET', '/config'),
  updateConfig: (data) => request('POST', '/config', { data }),
  getWaypoints: () => request('GET', '/waypoints'),
  captureWaypoint: (name, note) => request('POST', '/waypoints/capture', { name, note }),
  createWaypoint: (name, note) => request('POST', '/waypoints/create', { name, note }),
  gotoWaypoint: (name) => request('POST', '/waypoints/goto', { name }),
  deleteWaypoint: (name) => request('DELETE', `/waypoints/${name}`),
  updateWaypointNote: (name, note) => request('POST', '/waypoints/note', { name, note }),
  textCommand: (text) => request('POST', '/text_command', { text }),
  abortTask: () => request('POST', '/task/abort'),
  precheck: () => request('POST', '/precheck'),
  getServiceStatus: () => request('GET', '/service_status'),
  getImages: () => request('GET', '/images'),
  health: () => request('GET', '/health'),
  eaiBoxTest: (ip, user, password) => request('POST', '/eai_box/test', { ip, user, password }),
  eaiBoxDeploy: (ip, user, password) => request('POST', '/eai_box/deploy', { ip, user, password }),
  eaiBoxStart: (ip, user, password) => request('POST', '/eai_box/start', { ip, user, password }),
  eaiBoxStop: (ip, user, password) => request('POST', '/eai_box/stop', { ip, user, password }),
  eaiBoxStatus: (ip, user, password) => request('POST', '/eai_box/status', { ip, user, password }),
  aiBoxDistTest: (ip, user, password) => request('POST', '/ai_box_dist/test', { ip, user, password }),
  aiBoxDistDeploy: (ip, user, password, pcHost, pcPort) =>
    request('POST', '/ai_box_dist/deploy', { ip, user, password, pc_host: pcHost, pc_port: pcPort }),
  aiBoxDistStart: (ip, user, password) => request('POST', '/ai_box_dist/start', { ip, user, password }),
  aiBoxDistStop: (ip, user, password) => request('POST', '/ai_box_dist/stop', { ip, user, password }),
  aiBoxDistStatus: (ip, user, password) => request('POST', '/ai_box_dist/status', { ip, user, password }),
  getEaiBoxEnv: () => request('GET', '/eai_box/env'),
  updateEaiBoxEnv: (data) => request('POST', '/eai_box/env', { data }),
  getHostIps: () => request('GET', '/host/ips'),
  speechStatus: () => request('GET', '/speech/status'),
  speechStart: () => request('POST', '/speech/start'),
  speechStop: () => request('POST', '/speech/stop'),
  getSpeechEnv: () => request('GET', '/speech/env'),
  updateSpeechEnv: (wakeupEngine) => request('POST', '/speech/env', { wakeup_engine: wakeupEngine }),
  distributedStatus: () => request('GET', '/distributed/status'),
  getLogFiles: (source) => request('GET', '/logs/files' + (source ? '?source=' + encodeURIComponent(source) : '')),
  readLogTail: (source, file, tail) => request('GET', '/logs/read?source=' + encodeURIComponent(source) + (file ? '&file=' + encodeURIComponent(file) : '') + '&tail=' + (tail || 500)),
  readLogBefore: (source, file, beforeTime, limit) => request('GET', '/logs/read_before?source=' + encodeURIComponent(source) + '&file=' + encodeURIComponent(file) + '&before_time=' + encodeURIComponent(beforeTime) + '&limit=' + (limit || 500)),
  getZones: () => request('GET', '/zones'),
  saveZone: (key) => request('POST', '/zones/save', { key }),
  gotoZone: (key) => request('POST', '/zones/goto', { key }),
  calibDetect: (waypoint, color, layer = null) => request('POST', '/calibration/detect', { waypoint, color, layer }),
  calibCheckStart: (kind, color) => request('POST', '/calibration/check/start', { kind, color }),
  calibSample: () => request('POST', '/calibration/sample'),
  getCalibSamples: () => request('GET', '/calibration/samples'),
  deleteCalibSample: (id) => request('DELETE', `/calibration/samples/${id}`),
  getCalibOffset: () => request('GET', '/calibration/offset'),
  calibApply: () => request('POST', '/calibration/apply'),
  getColorRecognitionSession: () => request('GET', '/color-recognition/session'),
  createColorRecognitionSession: (steps, sceneResetConfirmed) =>
    request('POST', '/color-recognition/session', {
      steps,
      scene_reset_confirmed: sceneResetConfirmed,
    }),
  runNextColorRecognitionStep: () => request('POST', '/color-recognition/session/next'),
  // 机械臂手动调试（issue #67）
  debugArmPose: () => request('GET', '/debug/arm/pose'),
  debugArmStatus: () => request('GET', '/debug/arm/status'),
  debugArmJog: (axis, dir, step) => request('POST', '/debug/arm/jog', { axis, dir, step }),
  debugArmSpeed: (v) => request('POST', '/debug/arm/speed', { v }),
  debugArmGoto: (name) => request('POST', '/debug/arm/goto', { name }),
  debugArmSave: (name) => request('POST', '/debug/arm/save', { name }),
  debugArmGetLimits: () => request('GET', '/debug/arm/limits'),
  debugArmSetLimits: (data) => request('POST', '/debug/arm/limits', data),
  debugArmGotoPose: (data) => request('POST', '/debug/arm/goto_pose', data),
  debugArmCommand: (command) => request('POST', '/debug/arm/command', { command }),
  // 九点标定（Homography，多层标定层）
  homographyStatus: () => request('GET', '/calibration/homography/status'),
  homographyLayers: (waypoint) => request('GET', '/calibration/homography/layers?waypoint=' + encodeURIComponent(waypoint)),
  homographySetDefault: (waypoint, layer) => request('POST', '/calibration/homography/layers/default', { waypoint, layer }),
  homographyDeleteLayer: (waypoint, layer) => request('DELETE', `/calibration/homography/layers/${encodeURIComponent(waypoint)}/${encodeURIComponent(layer)}`),
  homographySession: () => request('GET', '/calibration/homography/session'),
  homographyStart: (waypoint, layerName, height, force = false) =>
    request('POST', '/calibration/homography/start', { waypoint, layer_name: layerName, height, force }),
  homographyCollect: (color) => request('POST', '/calibration/homography/collect', { color: color || 'RED' }),
  homographyNudge: (dz) => request('POST', '/calibration/homography/nudge', { dz }),
  homographyConfirm: () => request('POST', '/calibration/homography/confirm'),
  homographySkip: () => request('POST', '/calibration/homography/skip'),
  homographyFinish: () => request('POST', '/calibration/homography/finish'),
  homographyDelete: (waypoint) => request('DELETE', `/calibration/homography/${waypoint}`),
  // 颜色标定（按观察位 HSV 档案）
  colorCalibCapture: (waypoint) => request('POST', '/calibration/color/capture', { waypoint }),
  colorCalibSample: (data) => request('POST', '/calibration/color/sample', data),
  colorCalibProfile: (waypoint) => request('GET', `/calibration/color/profile/${encodeURIComponent(waypoint)}`),
  colorCalibDeleteSample: (waypoint, color, index) => request('DELETE', '/calibration/color/sample', { waypoint, color, index }),
}
