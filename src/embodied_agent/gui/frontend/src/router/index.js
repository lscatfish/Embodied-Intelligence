// SPDX-License-Identifier: Apache-2.0
import { createRouter, createWebHashHistory } from 'vue-router'
import HomeView from '../views/HomeView.vue'
import LogsView from '../views/LogsView.vue'
import CalibrationView from '../views/CalibrationView.vue'
import DebugView from '../views/DebugView.vue'
import HomographyView from '../views/HomographyView.vue'
import ColorCalibView from '../views/ColorCalibView.vue'
import PlacementCorrectionView from '../views/PlacementCorrectionView.vue'
import PlacementCompensationView from '../views/PlacementCompensationView.vue'
import MotionConfigurationView from '../views/MotionConfigurationView.vue'
import VerticalityView from '../views/VerticalityView.vue'
import ToolCalibView from '../views/ToolCalibView.vue'
import AssemblyHeightsView from '../views/AssemblyHeightsView.vue'

const routes = [
  { path: '/', component: HomeView },
  { path: '/logs', component: LogsView },
  { path: '/calibration', component: CalibrationView },
  { path: '/homography', component: HomographyView },
  { path: '/color-calibration', component: ColorCalibView },
  { path: '/verticality', component: VerticalityView },
  { path: '/tool-calibration', component: ToolCalibView },
  { path: '/assembly-heights', component: AssemblyHeightsView },
  { path: '/placement-correction', component: PlacementCorrectionView },
  { path: '/placement-compensation', component: PlacementCompensationView },
  { path: '/motion', component: MotionConfigurationView },
  { path: '/debug', component: DebugView },
]

export const router = createRouter({
  history: createWebHashHistory(),
  routes,
})
