// SPDX-License-Identifier: Apache-2.0
// scene/camera_box.js —— 相机盒安装姿态四元数（法兰局部系 RPY Z-Y-X 序）。
//
// 与 Python robot_protocol.pose.rpy_to_quaternion 的旋转顺序（q = rz⊗ry⊗rx）对齐，
// 供 applyView 摆相机盒；rz 为绕法兰安装轴的全角物理安装转角（issue #533，JS 显示
// 侧消费 #1113）。纯数学模块：只依赖 three 的 Quaternion，不触碰 DOM/场景对象。

import * as THREE from "three";

/**
 * 相机盒安装姿态四元数（three Quaternion）。
 *
 * @param {number} rx 绕法兰局部 X 轴倾角（rad）
 * @param {number} ry 绕法兰局部 Y 轴倾角（rad）
 * @param {number} rz 绕法兰局部 Z 轴（光轴/安装轴）转角（rad，全角度合法）
 * @returns {THREE.Quaternion} Rz(rz)⊗Ry(ry)⊗Rx(rx)（three multiply 语义 this*q）
 */
export function cameraBoxQuaternion(rx, ry, rz) {
  return new THREE.Quaternion()
    .setFromAxisAngle(new THREE.Vector3(0, 0, 1), rz)
    .multiply(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), ry))
    .multiply(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(1, 0, 0), rx));
}
