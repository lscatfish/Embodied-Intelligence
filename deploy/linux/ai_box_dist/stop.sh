#!/bin/bash
# 停止 AI 盒子分布式客户端
pkill -f "ai_box_client.py" 2>/dev/null || true
echo "AI 盒子客户端已停止"
