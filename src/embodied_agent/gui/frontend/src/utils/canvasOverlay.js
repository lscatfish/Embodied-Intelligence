// SPDX-License-Identifier: Apache-2.0
function traceScaledPolygon(ctx, corners, scaleX, scaleY) {
  ctx.beginPath()
  corners.forEach(([x, y], index) => {
    if (index === 0) ctx.moveTo(x * scaleX, y * scaleY)
    else ctx.lineTo(x * scaleX, y * scaleY)
  })
  ctx.closePath()
}

export function drawDetectionPolygon(ctx, corners, options = {}) {
  const {
    scaleX = 1,
    scaleY = 1,
    strokeStyle = '#ffffff',
    lineWidth = 2,
    fillStyle = null,
    lineDash = [],
    outlineStyle = null,
    outlineWidth = 0,
  } = options

  ctx.save()
  ctx.setLineDash(lineDash)
  traceScaledPolygon(ctx, corners, scaleX, scaleY)
  if (fillStyle) {
    ctx.fillStyle = fillStyle
    ctx.fill()
  }
  if (outlineStyle && outlineWidth > 0) {
    ctx.strokeStyle = outlineStyle
    ctx.lineWidth = lineWidth + outlineWidth * 2
    ctx.stroke()
  }
  ctx.strokeStyle = strokeStyle
  ctx.lineWidth = lineWidth
  ctx.stroke()
  ctx.restore()
}

export function drawOutlinedLabel(ctx, text, x, y, options = {}) {
  const {
    font = 'bold 12px monospace',
    textColor = '#111111',
    outlineColor = '#ffffff',
    outlineWidth = 3,
  } = options

  ctx.save()
  ctx.font = font
  ctx.lineJoin = 'round'
  ctx.lineWidth = outlineWidth
  ctx.strokeStyle = outlineColor
  ctx.strokeText(text, x, y)
  ctx.fillStyle = textColor
  ctx.fillText(text, x, y)
  ctx.restore()
}
