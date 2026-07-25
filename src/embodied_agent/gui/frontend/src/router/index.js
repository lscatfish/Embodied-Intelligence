import { createRouter, createWebHashHistory } from 'vue-router'
import HomeView from '../views/HomeView.vue'
import LogsView from '../views/LogsView.vue'
import CalibrationView from '../views/CalibrationView.vue'

const routes = [
  { path: '/', component: HomeView },
  { path: '/logs', component: LogsView },
  { path: '/calibration', component: CalibrationView },
]

export const router = createRouter({
  history: createWebHashHistory(),
  routes,
})
