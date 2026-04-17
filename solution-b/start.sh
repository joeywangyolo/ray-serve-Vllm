#!/bin/bash
# Solution B 啟動腳本
# 1. 啟動 Ray Head Node（配置 Serve HTTP 綁定到 0.0.0.0）
# 2. 部署 Ray Serve 應用

# 啟動 Ray Head Node，Serve HTTP 綁定到 0.0.0.0:8000
ray start --head \
  --dashboard-host=0.0.0.0 \
  --port=6379

echo "Ray Head Node 已啟動，等待就緒..."
sleep 3

# 部署 Ray Serve 應用
python /app/src/serve_app.py
