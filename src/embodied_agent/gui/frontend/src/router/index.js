import { createRouter, createWebHashHistory } from 'vue-router'
import HomeView from '../views/HomeView.vue'
import LogsView from '../views/LogsView.vue'
import CalibrationView from '../views/CalibrationView.vue'
import DebugView from '../views/DebugView.vue'
import HomographyView from '../views/HomographyView.vue'
import ColorCalibView from '../views/ColorCalibView.vue'
import ColorRecognitionView from '../views/ColorRecognitionView.vue'
import DeployView from '../views/DeployView.vue'

const routes = [
  { path: '/', component: HomeView },
  { path: '/logs', component: LogsView },
  { path: '/calibration', component: CalibrationView },
  { path: '/homography', component: HomographyView },
  { path: '/color-calibration', component: ColorCalibView },
  { path: '/color-recognition', component: ColorRecognitionView },
  { path: '/debug', component: DebugView },
  { path: '/deploy', component: DeployView },
]

export const router = createRouter({
  history: createWebHashHistory(),
  routes,
})
