const BASE = '/api'

async function request(method, path, body = null) {
  const opts = { method, headers: { 'Content-Type': 'application/json' } }
  if (body) opts.body = JSON.stringify(body)
  const res = await fetch(`${BASE}${path}`, opts)
  const text = await res.text()
  let data
  try { data = JSON.parse(text) } catch { data = { detail: text } }
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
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
  getEaiBoxEnv: () => request('GET', '/eai_box/env'),
  updateEaiBoxEnv: (data) => request('POST', '/eai_box/env', { data }),
  getHostIps: () => request('GET', '/host/ips'),
  speechStatus: () => request('GET', '/speech/status'),
  speechStart: () => request('POST', '/speech/start'),
  speechStop: () => request('POST', '/speech/stop'),
  getLogFiles: (source) => request('GET', '/logs/files' + (source ? '?source=' + encodeURIComponent(source) : '')),
  readLogTail: (source, file, tail) => request('GET', '/logs/read?source=' + encodeURIComponent(source) + (file ? '&file=' + encodeURIComponent(file) : '') + '&tail=' + (tail || 500)),
  readLogBefore: (source, file, beforeTime, limit) => request('GET', '/logs/read_before?source=' + encodeURIComponent(source) + '&file=' + encodeURIComponent(file) + '&before_time=' + encodeURIComponent(beforeTime) + '&limit=' + (limit || 500)),
  getZones: () => request('GET', '/zones'),
  saveZone: (key) => request('POST', '/zones/save', { key }),
  gotoZone: (key) => request('POST', '/zones/goto', { key }),
  calibDetect: (zone, color) => request('POST', '/calibration/detect', { zone, color }),
  calibCheckStart: (kind, color) => request('POST', '/calibration/check/start', { kind, color }),
  calibSample: () => request('POST', '/calibration/sample'),
  getCalibSamples: () => request('GET', '/calibration/samples'),
  deleteCalibSample: (id) => request('DELETE', `/calibration/samples/${id}`),
  getCalibOffset: () => request('GET', '/calibration/offset'),
  calibApply: () => request('POST', '/calibration/apply'),
  debugVisionProbe: () => request('POST', '/debug/vision/probe'),
  debugVisionDetect: (color) => request('POST', '/debug/vision/detect', { color }),
  debugVisionCapture: () => request('POST', '/debug/vision/capture'),
  // 九点标定（Homography）
  homographyStatus: () => request('GET', '/calibration/homography/status'),
  homographyStart: (waypoint) => request('POST', '/calibration/homography/start', { waypoint }),
  homographyCollect: (color) => request('POST', '/calibration/homography/collect', { color: color || 'RED' }),
  homographyConfirm: () => request('POST', '/calibration/homography/confirm'),
  homographySkip: () => request('POST', '/calibration/homography/skip'),
  homographyFinish: () => request('POST', '/calibration/homography/finish'),
  homographyDelete: (waypoint) => request('DELETE', `/calibration/homography/${waypoint}`),
}
