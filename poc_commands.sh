#!/bin/bash
########################################################################
# Joey POC 指令集 — Ray Serve + vLLM 分容器架構驗證
# 更新日期：2026-03-31
# 使用方式：開啟此檔案，依序複製每個步驟的指令到終端機執行
#
# 測試策略（依團隊討論）：
#   1. 先建 Ray Cluster → 確認 Cluster 健康
#   2. 再用 Ray 的部署 API 掛模型
#   3. 測試動態擴展（後加 Worker）
#
# ⚠ 安全規則：
#   - 只能使用 GPU 3（CUDA_VISIBLE_DEVICES=3）
#   - GPU 0,1,2 為正式服務，絕對不能動
#   - 所有容器名稱以 joey-poc- 開頭
########################################################################


########################################################################
# Phase 0：環境準備（在 Host 上執行）
########################################################################

# ---- 步驟 0.1：確認現有 image 有沒有 Ray ----
podman run --rm --entrypoint bash localhost/vllm/vllm-openai:v0.10.1.1 -c 'pip list 2>/dev/null | grep -i ray'
# 有輸出 → 記下版本，可能不需要建 image
# 沒有輸出 → 繼續步驟 0.2

# ---- 步驟 0.2：建 image（離線 wheel 方式）----
# 前提：已把 ray_wheels.tar 和 Containerfile.joey-poc 傳到主機同一個目錄
tar -xf ray_wheels.tar
ls ray_wheels/*.whl | head -5

## 建立這次測試的 image (重要!)
podman build -t joey-poc-ray-vllm:v3 -f Containerfile.joey-poc .

# 預期 build 尾端看到：pyarrow 20.0.0 OK、ray 2.48.0 OK
podman images | grep joey-poc

# ---- 步驟 0.3：確認 port 沒有衝突 ----
ss -tlnp | grep -E '8099|8265|6379'

# ---- 步驟 0.4：確認現有環境快照（測試前截圖）----
nvidia-smi
podman ps


########################################################################
# Phase 1：Ray Serve 依賴診斷（進任意容器檢查）
# 目的：確認 Ray Serve 的 HTTP 依賴有裝齊
# 背景：Ray worker 因 pthread_create 限制 crash → 加 --pids-limit=-1 修復
########################################################################

# ---- 步驟 1.1：啟動診斷容器 ----
podman run -it --rm \
  --name joey-poc-diag \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --device nvidia.com/gpu=all \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES=3 \
  -e VLLM_DISABLE_COMPILE_CACHE=1 \
  -v /DAT-NAS/models:/models:ro \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === 以下在容器內執行 ===

# ---- 步驟 1.2：查 Ray 版本 ----
pip show ray | grep Version
pip list | grep -iE "ray|aiohttp|uvicorn|starlette|fastapi|grpcio|protobuf"

# ---- 步驟 1.3：逐一檢查 Ray Serve HTTP 依賴 ----
python3 -c "
try:
    import uvicorn; print('uvicorn OK:', uvicorn.__version__)
except: print('❌ uvicorn MISSING')
try:
    import starlette; print('starlette OK:', starlette.__version__)
except: print('❌ starlette MISSING')
try:
    import fastapi; print('fastapi OK:', fastapi.__version__)
except: print('❌ fastapi MISSING')
try:
    import aiohttp; print('aiohttp OK:', aiohttp.__version__)
except: print('❌ aiohttp MISSING')
try:
    import grpcio; print('grpcio OK')
except: print('❌ grpcio MISSING')
"
# 如果有 MISSING → 需要在外網補下載 wheel 傳進來安裝
# 如果全部 OK → 繼續步驟 1.4

# ---- 步驟 1.4：查 Ray Dashboard log（看有沒有隱藏錯誤）----
rm -rf /tmp/ray
ray start --head --num-gpus=1 --dashboard-host=0.0.0.0 --port=6379 --dashboard-port=8265
sleep 3
cat /tmp/ray/session_latest/logs/dashboard.log 2>/dev/null | tail -30
ls /tmp/ray/session_latest/logs/serve/ 2>/dev/null

# ---- 步驟 1.5：用最簡單的 echo 服務測 Ray Serve ----
cat > /tmp/test_serve.py << 'PYEOF'
import ray
from ray import serve

@serve.deployment(num_replicas=1)
class Echo:
    async def __call__(self, request):
        return {"msg": "Ray Serve works!"}

app = Echo.bind()
handle = serve.run(app)
print("=== Echo service running on port 8000 ===")

import signal
signal.pause()
PYEOF

python3 /tmp/test_serve.py &
# 等 30 秒，然後測試：
sleep 30
curl http://localhost:8000/
# 預期：{"msg": "Ray Serve works!"}
# 如果 Connection refused → Ray Serve 有問題，查 log：
#   cat /tmp/ray/session_latest/logs/serve/*.log 2>/dev/null | tail -30
#   cat /tmp/ray/session_latest/logs/raylet.err 2>/dev/null | tail -20

# ---- 步驟 1.6：清理診斷容器 ----
ray stop
exit


########################################################################
# Phase 2：建立 Ray Cluster — Head + Worker 分容器（需要 2 個 Tab）
# 目的：先確認 Cluster 健康，不部署模型
# 架構：Head（無 GPU）+ Worker（GPU 3）
########################################################################

# ==== Tab 1：Head 容器（不給 GPU）====

# ---- 步驟 2.1：啟動 Head ----
podman run -it --rm \
  --name joey-poc-head \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES="" \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === Head 容器內 ===
ray start --head --num-gpus=0 --port=6379 --dashboard-host=0.0.0.0 --dashboard-port=8265
ray status
# 預期：1 node, 0 GPUs


# ==== Tab 2：Worker 容器（GPU 3）====

# ---- 步驟 2.2：啟動 Worker ----
podman run -it --rm \
  --name joey-poc-worker \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --device nvidia.com/gpu=all \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES=3 \
  -e VLLM_DISABLE_COMPILE_CACHE=1 \
  -v /DAT-NAS/models:/models:ro \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === Worker 容器內 ===
nvidia-smi
python3 -c "import torch; print(f'GPU count: {torch.cuda.device_count()}')"
# 預期：只看到 1 顆 GPU。如果超過 1 顆，立即 exit 停止！

ray start --address=127.0.0.1:6379 --num-gpus=1
# 預期：Ray runtime started. 連接到 Head 成功


# ==== 回到 Tab 1（Head 容器）====

# ---- 步驟 2.3：確認 Cluster 健康 ----
ray status
# 預期：2 nodes, 總共 1 GPU
#   - Head: 0 GPU
#   - Worker: 1 GPU

# 如果能打開瀏覽器，也可以看 Ray Dashboard：
# http://<主機IP>:8265

# ---- 步驟 2.4：記錄 Cluster 健康結果 ----
# 截圖 ray status 輸出
# 如果 2 nodes + 1 GPU → Cluster 健康 ✅ → 繼續 Phase 3
# 如果不是 → 檢查 Worker 容器 log


########################################################################
# Phase 3：在 Cluster 上部署模型（接續 Phase 2，不要清理）
# 目的：用 Ray 的部署 API 掛載 vLLM 模型
########################################################################

# ==== Tab 1（Head 容器）====

# ---- 步驟 3.1：用 serve deploy 部署模型（Ray 官方方式）----
cat > /tmp/config.yaml << 'EOF'
applications:
  - name: llm-app
    route_prefix: /
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: opt-125m
            model_source: /models/opt-125m
          deployment_config:
            autoscaling_config:
              min_replicas: 1
              max_replicas: 1
          engine_kwargs:
            tensor_parallel_size: 1
            max_model_len: 2048
EOF

serve deploy /tmp/config.yaml
sleep 60
serve status
# 預期：HEALTHY

# ---- 步驟 3.2：測試推理（opt-125m 無 chat template，用 /v1/completions）----
curl http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"opt-125m","prompt":"Hello, my name is","max_tokens":50}'
# 預期：收到模型回應（文字補全）

# ---- 步驟 3.3：在 Host 上確認沒影響現有服務（開 Tab 3）----
# nvidia-smi
# podman ps

# ---- 步驟 3.4：如果要繼續 Phase 4，不要清理，直接往下 ----


########################################################################
# Phase 4：獨立更新 Worker 測試（接續 Phase 3，不要清理）
# 目的：驗證 Worker 下線後 Head 不 crash，新 Worker 上線後服務恢復
########################################################################

# ==== Tab 1（Head 容器）====

# ---- 步驟 4.1：確認服務正常 ----
serve status
curl http://localhost:8000/v1/completions -H "Content-Type: application/json" -d '{"model":"opt-125m","prompt":"Hello","max_tokens":20}'


# ==== Tab 2（Worker 容器）====

# ---- 步驟 4.2：模擬 Worker 下線 ----
ray stop
exit


# ==== 回到 Tab 1（Head 容器）====

# ---- 步驟 4.3：觀察 Head 反應 ----
sleep 10
ray status
# 預期：只剩 1 node（Head）
serve status
# 預期：UNHEALTHY（因為 Worker 不見了）
# 重點觀察：Head 本身有沒有 crash？還能打指令嗎？


# ==== Tab 2（新 session）====

# ---- 步驟 4.4：啟動新 Worker ----
podman run -it --rm \
  --name joey-poc-worker-v2 \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --device nvidia.com/gpu=all \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES=3 \
  -e VLLM_DISABLE_COMPILE_CACHE=1 \
  -v /DAT-NAS/models:/models:ro \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === 新 Worker 容器內 ===
ray start --address=127.0.0.1:6379 --num-gpus=1


# ==== 回到 Tab 1（Head 容器）====

# ---- 步驟 4.5：檢查服務自動恢復 ----
sleep 30
ray status
# 預期：2 nodes
serve status
# 預期：HEALTHY（自動恢復）
# 如果還是 UNHEALTHY，手動 redeploy：
#   serve deploy /tmp/config.yaml
#   sleep 60
#   serve status

curl http://localhost:8000/v1/completions -H "Content-Type: application/json" -d '{"model":"opt-125m","prompt":"Hello","max_tokens":20}'
# 預期：推理正常

# ---- 步驟 4.6：清理 ----
# Tab 1（Head）: ray stop && exit
# Tab 2（Worker）: ray stop && exit


########################################################################
# Phase 5：3 Nodes 動態擴展測試（接續 Phase 3，不要清理）
# 目的：驗證 Cluster 可動態加入無 GPU Worker，推理仍正常
# 架構：Head + Worker1(GPU 3) + Worker2(無 GPU) = 3 nodes
########################################################################

# ==== Tab 3（新 session）====

# ---- 步驟 5.1：啟動無 GPU 的 Worker 2 ----
podman run -it --rm \
  --name joey-poc-worker-cpu \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES="" \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === Worker 2 容器內 ===
ray start --address=127.0.0.1:6379 --num-gpus=0

# ==== 回到 Tab 1（Head 容器）====

# ---- 步驟 5.2：確認 3 nodes ----
ray status
# 預期：3 nodes, 1 GPU（只有 Worker1 有 GPU）

# ---- 步驟 5.3：推理仍正常（Ray 自動調度到有 GPU 的 Worker）----
curl http://localhost:8000/v1/completions -H "Content-Type: application/json" -d '{"model":"opt-125m","prompt":"Hello, my name is","max_tokens":50}'
# 預期：推理正常，模型跑在 Worker1（GPU 3）上

# ---- 步驟 5.4：清理 Worker 2 ----
# Tab 3（Worker 2）: ray stop && exit


########################################################################
# Phase 6：GPU 釋放驗證（接續 Phase 5 或 Phase 3）
# 目的：證明 serve shutdown 後 GPU 記憶體被釋放
########################################################################

# ==== Tab 1（Head 容器）====

# ---- 步驟 6.1：截圖 — GPU 釋放前 ----
# 在 Tab 2（Worker）或 Host 上跑 nvidia-smi，截圖
# 預期：GPU 3 佔用 ~86GB

# ---- 步驟 6.2：停止模型部署 ----
serve shutdown
sleep 10

# ---- 步驟 6.3：截圖 — GPU 釋放後 ----
# 在 Tab 2（Worker）或 Host 上跑 nvidia-smi，截圖
# 預期：GPU 3 佔用降回接近 0
# 對比兩張截圖 → 證明 Ray Serve 可動態釋放 GPU 資源


########################################################################
# Phase 7：LiteLLM 整合測試（接續 Phase 3 或 Phase 5）
# 目的：證明 Client → LiteLLM → Ray Serve → Worker(GPU) 全鏈路可行
# 前提：Head + Worker 已啟動，serve deploy 完成，推理正常
########################################################################

# ==== Host（新 Tab）====

# ---- 步驟 7.0：確認 LiteLLM image 存在 ----
podman images | grep litellm
# 預期：看到 ghcr.io/berriai/litellm 或類似的 image
# 如果沒有 → 無法進行此測試，跳過

# ---- 步驟 7.1：建立 LiteLLM config ----
cat > /tmp/litellm_config_joey.yaml << 'EOF'
model_list:
  - model_name: opt-125m
    litellm_params:
      model: openai/opt-125m
      api_base: http://127.0.0.1:8000/v1
      api_key: "no-key"

general_settings:
  master_key: sk-joey-test-key
EOF

cat /tmp/litellm_config_joey.yaml   # 確認內容

# ---- 步驟 7.2：啟動 LiteLLM 容器 ----
# 注意：用 port 4001 避免跟同事的 4000 衝突
podman run -d --rm \
  --name joey-litellm \
  --network host \
  -v /tmp/litellm_config_joey.yaml:/app/config.yaml:ro \
  ghcr.io/berriai/litellm:main-latest \
  --config /app/config.yaml --port 4001

# 等待 LiteLLM 啟動
sleep 10

# ---- 步驟 7.3：確認 LiteLLM 啟動成功 ----
curl http://localhost:4001/health
# 預期：{"status":"healthy"} 或類似回應

# ---- 步驟 7.4：透過 LiteLLM 測試推理（全鏈路）----
curl http://localhost:4001/v1/completions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer sk-joey-test-key" \
  -d '{"model":"opt-125m","prompt":"Hello, my name is","max_tokens":50}'
# 預期：收到 opt-125m 的推理回應
# 鏈路：curl → LiteLLM(:4001) → Ray Head(:8000) → Worker(GPU 3)

# ---- 步驟 7.5：查看 LiteLLM 日誌（可選）----
podman logs --tail 20 joey-litellm

# ---- 步驟 7.6：清理 LiteLLM ----
podman stop joey-litellm
rm /tmp/litellm_config_joey.yaml


########################################################################
# Phase 8：GPU 共用測試
# 問題：「GPU 資源已分配完，加一個 Worker 是否能共用 GPU？」
# 目的：驗證兩個 Worker 容器能否共用同一顆 GPU（各限制記憶體比例）
# 架構：Head（無 GPU）+ Worker1(GPU 3, 40%) + Worker2(GPU 3, 40%)
# ⚠️ 此測試需要全新 Cluster，先清理所有 POC 容器
########################################################################

# ==== 清理舊環境 ====
# 確保沒有殘留的 joey-poc 容器
podman ps -a | grep joey-poc
podman rm -f $(podman ps -a | grep joey-poc | awk '{print $1}') 2>/dev/null

# ==== Tab 1：Head 容器（無 GPU）====

# ---- 步驟 8.1：啟動 Head ----
podman run -it --rm \
  --name joey-poc-head \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES="" \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === Head 容器內 ===
ray start --head --num-gpus=0 --port=6379 --dashboard-host=0.0.0.0 --dashboard-port=8265


# ==== Tab 2：Worker 1 容器（GPU 3，限制 40% 記憶體）====

# ---- 步驟 8.2：啟動 Worker 1 ----
podman run -it --rm \
  --name joey-poc-worker1 \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --device nvidia.com/gpu=all \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES=3 \
  -e VLLM_DISABLE_COMPILE_CACHE=1 \
  -v /DAT-NAS/models:/models:ro \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === Worker 1 容器內 ===
ray start --address=127.0.0.1:6379 --num-gpus=1


# ==== Tab 3：Worker 2 容器（也掛 GPU 3，限制 40% 記憶體）====

# ---- 步驟 8.3：啟動 Worker 2（共用同一顆 GPU）----
podman run -it --rm \
  --name joey-poc-worker2 \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --device nvidia.com/gpu=all \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES=3 \
  -e VLLM_DISABLE_COMPILE_CACHE=1 \
  -v /DAT-NAS/models:/models:ro \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === Worker 2 容器內 ===
ray start --address=127.0.0.1:6379 --num-gpus=1


# ==== 回到 Tab 1（Head 容器）====

# ---- 步驟 8.4：確認 3 nodes, 2 GPUs ----
ray status
# 預期：3 nodes, 2 GPUs（Ray 以為有 2 張 GPU，實際物理上都是 GPU 3）

# ======================================================================
# A-0：同一模型兩副本（multi-replica + load balancing）
# 目的：驗證同一個模型可以跑 2 個 replica，分散在兩個 Worker 上

##結論 : Head 自動把同一模型的多個 replica 分配到不同 Worker，並自動 load balance 推理請求。不需要手動指定。
# ======================================================================

# ---- 步驟 8.5：部署同一模型 2 replicas ----
cat > /tmp/config_multi_replica.yaml << 'EOF'
applications:
  - name: llm-app
    route_prefix: /
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: opt-125m
            model_source: /models/opt-125m
          deployment_config:
            autoscaling_config:
              min_replicas: 2
              max_replicas: 2
          engine_kwargs:
            tensor_parallel_size: 1
            max_model_len: 2048
            gpu_memory_utilization: 0.4
EOF

serve deploy /tmp/config_multi_replica.yaml
sleep 90
serve status
# 預期：HEALTHY，2 replicas running

# ---- 步驟 8.6：連續推理 4 次，觀察 load balancing ----
curl http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"opt-125m","prompt":"Request 1","max_tokens":10}'

curl http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"opt-125m","prompt":"Request 2","max_tokens":10}'

curl http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"opt-125m","prompt":"Request 3","max_tokens":10}'

curl http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"opt-125m","prompt":"Request 4","max_tokens":10}'
# 預期：4 次都成功，Ray Serve 自動 load balance 到兩個 replica

# ---- 步驟 8.7：Host 確認 GPU ----
# Host Tab:
nvidia-smi
# 預期：GPU 3 佔用約 40%+40%=80%（兩個 replica 各佔 40%）

# ---- 截圖 A-0 ----
# 1. serve status 顯示 2 replicas
# 2. 4 次 curl 都成功
# 3. nvidia-smi 顯示 GPU 3 雙份佔用
# 結論 A-0：同模型多副本 + load balancing 可行 ✅

# ---- 清理 A-0，準備 A-1 ----
serve shutdown
sleep 10

# ======================================================================
# A-1：兩個不同模型共用 GPU（0.4 + 0.4 = 80%）

## 問題: 「GPU 資源已分配完，加一個 Worker 是否能共用 GPU？」 「假設 GPU 只用了 25%，新 Worker 上去能不能指定同一顆 GPU？」
## 結論: 兩個不同模型共用同一顆 GPU，各佔 40%，都能推理 ✅
# ======================================================================

# ---- 步驟 8.8：部署兩個不同模型，各限制 gpu_memory_utilization=0.4 ----
cat > /tmp/config_gpu_share.yaml << 'EOF'
applications:
  - name: model-a
    route_prefix: /model-a
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: opt-125m
            model_source: /models/opt-125m
          deployment_config:
            autoscaling_config:
              min_replicas: 1
              max_replicas: 1
          engine_kwargs:
            tensor_parallel_size: 1
            max_model_len: 2048
            gpu_memory_utilization: 0.4

  - name: model-b
    route_prefix: /model-b
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: opt-125m-b
            model_source: /models/opt-125m
          deployment_config:
            autoscaling_config:
              min_replicas: 1
              max_replicas: 1
          engine_kwargs:
            tensor_parallel_size: 1
            max_model_len: 2048
            gpu_memory_utilization: 0.4
EOF

serve deploy /tmp/config_gpu_share.yaml
sleep 90
serve status
# 預期：兩個 application 都 HEALTHY

# ---- 步驟 8.6：測試兩個模型都能推理 ----
curl http://localhost:8000/model-a/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"opt-125m","prompt":"Hello from model A","max_tokens":20}'

curl http://localhost:8000/model-b/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"opt-125m-b","prompt":"Hello from model B","max_tokens":20}'
# 預期：兩個都回應 → GPU 共用成功 ✅

# ---- 步驟 8.7：在 Host 確認 GPU 記憶體 ----
# 開另一個 Tab 在 Host 跑：
nvidia-smi
# 預期：GPU 3 佔用約 40% + 40% ≈ 76GB（而不是 90%+90%=爆掉）

# ---- 步驟 8.8：截圖（A-1 理想情境）----
# 1. ray status 顯示 3 nodes, 2 GPUs
# 2. serve status 顯示兩個模型都 HEALTHY
# 3. 兩個 curl 都成功
# 4. nvidia-smi 顯示 GPU 3 記憶體分配合理（約 40%+40%=80%）
# 結論 A-1：GPU 共用技術上可行，但需要控制 gpu_memory_utilization ✅

# ---- 步驟 8.9：清理 A-1，準備 A-2 ----
serve shutdown
sleep 10

# ---- 步驟 8.10：A-2 爆掉情境（0.9 + 0.4 = 超過 100%）----
# 目的：驗證不控制記憶體比例時，第二個模型會部署失敗
## 結論 : A-2 結論：gpu_memory_utilization 總和超過 GPU 容量（0.9+0.4=130%），第二個模型部署失敗。
cat > /tmp/config_gpu_oom.yaml << 'EOF'
applications:
  - name: model-a
    route_prefix: /model-a
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: opt-125m
            model_source: /models/opt-125m
          deployment_config:
            autoscaling_config:
              min_replicas: 1
              max_replicas: 1
          engine_kwargs:
            tensor_parallel_size: 1
            max_model_len: 2048
            gpu_memory_utilization: 0.9

  - name: model-b
    route_prefix: /model-b
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: opt-125m-b
            model_source: /models/opt-125m
          deployment_config:
            autoscaling_config:
              min_replicas: 1
              max_replicas: 1
          engine_kwargs:
            tensor_parallel_size: 1
            max_model_len: 2048
            gpu_memory_utilization: 0.4
EOF

serve deploy /tmp/config_gpu_oom.yaml
sleep 120
serve status
# 預期：model-a HEALTHY，model-b UNHEALTHY 或 DEPLOYING（OOM 無法啟動）
# 截圖：serve status 顯示第二個模型失敗
# 結論 A-2：不控制 gpu_memory_utilization，GPU 共用會失敗 ❌

# ---- 步驟 8.11：清理 A-2，準備 A-3 ----
serve shutdown
sleep 10

# ---- 步驟 8.12：A-3 邊界情境（0.5 + 0.4 = 90%，剛好放得下）----
# 目的：模擬一個模型佔比較多，另一個佔比較少的真實情境
cat > /tmp/config_gpu_boundary.yaml << 'EOF'
applications:
  - name: model-a
    route_prefix: /model-a
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: opt-125m
            model_source: /models/opt-125m
          deployment_config:
            autoscaling_config:
              min_replicas: 1
              max_replicas: 1
          engine_kwargs:
            tensor_parallel_size: 1
            max_model_len: 2048
            gpu_memory_utilization: 0.5

  - name: model-b
    route_prefix: /model-b
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: opt-125m-b
            model_source: /models/opt-125m
          deployment_config:
            autoscaling_config:
              min_replicas: 1
              max_replicas: 1
          engine_kwargs:
            tensor_parallel_size: 1
            max_model_len: 2048
            gpu_memory_utilization: 0.4
EOF

serve deploy /tmp/config_gpu_boundary.yaml
sleep 90
serve status
# 預期：兩個都 HEALTHY（0.5+0.4=0.9，剛好不超過）

curl http://localhost:8000/model-a/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"opt-125m","prompt":"Boundary test A","max_tokens":20}'

curl http://localhost:8000/model-b/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"opt-125m-b","prompt":"Boundary test B","max_tokens":20}'
# 預期：兩個都成功
# 結論 A-3：只要總記憶體不超過 GPU 容量，不同比例也能共用 ✅

# ---- 步驟 8.13：Phase 8 總結截圖 ----
# A-1（0.4+0.4）：✅ 成功
# A-2（0.9+0.4）：❌ 第二個模型 OOM
# A-3（0.5+0.4）：✅ 成功（邊界情境）
# 結論：GPU 共用可行，但必須事先規劃 gpu_memory_utilization，總和不能超過 ~0.95

# ---- 步驟 8.14：清理（進入 Phase 9 前）----
serve shutdown
# Tab 2（Worker 1）: ray stop --force && exit
# Tab 3（Worker 2）: ray stop --force && exit
# Tab 1（Head）: ray stop --force && exit
podman rm -f joey-poc-head joey-poc-worker1 joey-poc-worker2 2>/dev/null


########################################################################
# Phase 9：Head 指定模型到特定 Worker（Resource Label）
# 問題：「Header 可以指定模型在哪一個 Worker 嗎？」
# 目的：用 custom resource label 控制模型部署到哪個 Worker
# 架構：Head + Worker-old（label: worker_v1）+ Worker-new（label: worker_v2）
# ⚠️ 此測試需要全新 Cluster
########################################################################

# ==== Tab 1：Head 容器（無 GPU）====

# ---- 步驟 9.1：啟動 Head ----
podman run -it --rm \
  --name joey-poc-head \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES="" \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === Head 容器內 ===
ray start --head --num-gpus=0 --port=6379 --dashboard-host=0.0.0.0 --dashboard-port=8265


# ==== Tab 2：Worker-old（模擬舊版 vLLM Worker）====

# ---- 步驟 9.2：啟動 Worker-old，加上 resource label ----
podman run -it --rm \
  --name joey-poc-worker-old \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --device nvidia.com/gpu=all \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES=3 \
  -e VLLM_DISABLE_COMPILE_CACHE=1 \
  -v /DAT-NAS/models:/models:ro \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === Worker-old 容器內 ===
# 注意：加上自定義 resource label "worker_v1"
ray start --address=127.0.0.1:6379 --num-gpus=1 --resources='{"worker_v1": 1}'


# ==== Tab 3：Worker-new（模擬新版 vLLM Worker）====

# ---- 步驟 9.3：啟動 Worker-new，加上不同 label ----
# ⚠️ 注意：此 Worker 也掛 GPU 3（共用），所以模型也要限制記憶體
podman run -it --rm \
  --name joey-poc-worker-new \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --device nvidia.com/gpu=all \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES=3 \
  -e VLLM_DISABLE_COMPILE_CACHE=1 \
  -v /DAT-NAS/models:/models:ro \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === Worker-new 容器內 ===
ray start --address=127.0.0.1:6379 --num-gpus=1 --resources='{"worker_v2": 1}'


# ==== 回到 Tab 1（Head 容器）====

# ---- 步驟 9.4：確認 3 nodes 和 resource labels ----
ray status
# 預期：3 nodes, 2 GPUs
# 應該能看到 worker_v1: 1 和 worker_v2: 1 在 resources 裡

# ---- 步驟 9.5：部署模型，指定跑在 worker_v2（新 Worker）上 ----
cat > /tmp/config_label.yaml << 'EOF'
applications:
  - name: llm-app
    route_prefix: /
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: opt-125m
            model_source: /models/opt-125m
          deployment_config:
            autoscaling_config:
              min_replicas: 1
              max_replicas: 1
            ray_actor_options:
              resources:
                worker_v2: 1
          engine_kwargs:
            tensor_parallel_size: 1
            max_model_len: 2048
            gpu_memory_utilization: 0.4
EOF

serve deploy /tmp/config_label.yaml
sleep 90
serve status
# 預期：HEALTHY

# ---- 步驟 9.6：測試推理 ----
curl http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"opt-125m","prompt":"Hello from targeted worker","max_tokens":20}'
# 預期：推理成功 → 模型跑在 Worker-new（worker_v2）上

# ---- 步驟 9.7：驗證模型確實在指定的 Worker 上 ----
# 在 Host 上跑 nvidia-smi 或檢查 ray dashboard
# 也可以在 Tab 2（Worker-old）看看有沒有吃 GPU → 應該沒有
# 在 Tab 3（Worker-new）看看有沒有吃 GPU → 應該有

# ---- 步驟 9.8：截圖 ----
# 1. ray status 顯示 worker_v1 和 worker_v2 labels
# 2. serve status HEALTHY
# 3. curl 成功
# 4. nvidia-smi 只有 Worker-new 吃了 GPU
# 結論：Head 可以透過 resource label 指定模型跑在哪個 Worker ✅

# ======================================================================
# 9-B：反向驗證 — 改指定 worker_v1，證明不是巧合
# ======================================================================

# ---- 步驟 9.9：清理 9-A ----
serve shutdown
sleep 10

# ---- 步驟 9.10：部署模型，改指定 worker_v1（舊 Worker）----
cat > /tmp/config_label_v1.yaml << 'EOF'
applications:
  - name: llm-app
    route_prefix: /
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: opt-125m
            model_source: /models/opt-125m
          deployment_config:
            autoscaling_config:
              min_replicas: 1
              max_replicas: 1
            ray_actor_options:
              resources:
                worker_v1: 1
          engine_kwargs:
            tensor_parallel_size: 1
            max_model_len: 2048
            gpu_memory_utilization: 0.4
EOF

serve deploy /tmp/config_label_v1.yaml
sleep 90
serve status
# 預期：HEALTHY

# ---- 步驟 9.11：確認模型跑在不同 node ----
ray list actors --filter "state=ALIVE"
# 預期：SERVE_REPLICA 的 NODE_ID 和 9-A 不同 → 確認 label 控制有效，不是隨機

# ---- 步驟 9.12：推理測試 ----
curl http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"opt-125m","prompt":"Hello from worker v1","max_tokens":20}'
# 預期：推理成功

# ---- 截圖 9-B ----
# 1. serve status HEALTHY
# 2. ray list actors → NODE_ID 和 9-A 不同
# 3. curl 成功
# 結論：指定 worker_v2 → 跑在 A，改指定 worker_v1 → 跑在 B → 不是巧合 ✅

# ---- 步驟 9.13：清理 Phase 9 ----
serve shutdown
# Tab 2（Worker-old）: ray stop --force && exit
# Tab 3（Worker-new）: ray stop --force && exit
# Tab 1（Head）: ray stop --force && exit
podman rm -f joey-poc-head joey-poc-worker-old joey-poc-worker-new 2>/dev/null


########################################################################
# Phase 10：Worker 下線後模型自動遷移測試
# 問題：「Worker 0 關掉，模型會自動跑到 Worker 1 嗎？」
# 目的：驗證 Worker 下線後，Ray 是否在其他 Worker 自動重建模型
# 架構：Head + Worker1(GPU 3, 40%) + Worker2(GPU 3, 40%)
#        模型部署在 Worker1 → 關掉 Worker1 → 觀察 Worker2
# ⚠️ 此測試需要全新 Cluster
########################################################################

# ==== Tab 1：Head 容器（無 GPU）====

# ---- 步驟 10.1：啟動 Head ----
podman run -it --rm \
  --name joey-poc-head \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES="" \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === Head 容器內 ===
ray start --head --num-gpus=0 --port=6379 --dashboard-host=0.0.0.0 --dashboard-port=8265


# ==== Tab 2：Worker 1（GPU 3, 40%）====

# ---- 步驟 10.2：啟動 Worker 1 ----
podman run -it --rm \
  --name joey-poc-worker1 \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --device nvidia.com/gpu=all \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES=3 \
  -e VLLM_DISABLE_COMPILE_CACHE=1 \
  -v /DAT-NAS/models:/models:ro \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === Worker 1 容器內 ===
ray start --address=127.0.0.1:6379 --num-gpus=1


# ==== Tab 3：Worker 2（GPU 3, 40%）====

# ---- 步驟 10.3：啟動 Worker 2 ----
podman run -it --rm \
  --name joey-poc-worker2 \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --device nvidia.com/gpu=all \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES=3 \
  -e VLLM_DISABLE_COMPILE_CACHE=1 \
  -v /DAT-NAS/models:/models:ro \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === Worker 2 容器內 ===
ray start --address=127.0.0.1:6379 --num-gpus=1


# ==== 回到 Tab 1（Head 容器）====

# ---- 步驟 10.4：確認 Cluster 正常 ----
ray status
# 預期：3 nodes, 2 GPUs

# ---- 步驟 10.5：部署模型（不指定 Worker，讓 Ray 自動分配）----
cat > /tmp/config_migrate.yaml << 'EOF'
applications:
  - name: llm-app
    route_prefix: /
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: opt-125m
            model_source: /models/opt-125m
          deployment_config:
            autoscaling_config:
              min_replicas: 1
              max_replicas: 1
          engine_kwargs:
            tensor_parallel_size: 1
            max_model_len: 2048
            gpu_memory_utilization: 0.4
EOF

serve deploy /tmp/config_migrate.yaml
sleep 90
serve status
# 預期：HEALTHY（模型自動分配到 Worker 1 或 Worker 2）

# ---- 步驟 10.6：確認推理正常 ----
curl http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"opt-125m","prompt":"Hello before failover","max_tokens":20}'
# 預期：推理成功 ✅
# 截圖：推理成功 + serve status HEALTHY

# ---- 步驟 10.7：★ 模擬 Worker 下線 ★ ----
# 找出模型跑在哪個 Worker（看 nvidia-smi 或 Ray Dashboard）
# 然後在那個 Worker 的 Tab 裡執行：
#   ray stop --force && exit
# 例如模型跑在 Worker 1 → 去 Tab 2 執行 ray stop --force

# ---- 步驟 10.8：回到 Tab 1 觀察 Ray 行為 ----
# 等 30 秒讓 Ray 偵測到 Worker 下線
sleep 30
ray status
# 預期：2 nodes, 1 GPU（Worker 1 消失了）

serve status
# 觀察模型狀態，可能的結果：
# A) DEPLOYING → Ray 正在嘗試在 Worker 2 重建 replica
# B) UNHEALTHY → 暫時不健康，等待重建
# C) HEALTHY → 已經在 Worker 2 重建完成

# ---- 步驟 10.9：等待重建完成 ----
sleep 120
serve status
# 如果變成 HEALTHY → 模型已自動遷移到 Worker 2 ✅

# ---- 步驟 10.10：測試推理是否恢復 ----
curl http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"opt-125m","prompt":"Hello after failover","max_tokens":20}'
# 如果成功 → Worker 下線後模型自動遷移到其他 Worker ✅
# 如果失敗 → 記錄錯誤訊息

# ---- 步驟 10.11：截圖 ----
# 1. 遷移前：serve status HEALTHY + 推理成功
# 2. Worker 下線後：ray status 2→1 nodes
# 3. 遷移後：serve status HEALTHY + 推理成功
# 結論：Worker 下線後 Ray 會自動在其他有資源的 Worker 重建模型

# ---- 步驟 10.12：清理 ----
serve shutdown
# 各 Tab: ray stop --force && exit
podman rm -f joey-poc-head joey-poc-worker1 joey-poc-worker2 2>/dev/null


########################################################################
# Phase 11：min_replicas:0 自動卸載 + GPU 資源自動回收
# 問題：「GPU 不夠了會怎樣？會自動踢掉沒在用的模型嗎？」
# 目的：驗證閒置模型自動卸載釋放 GPU，新請求觸發 cold start
# 架構：Head + Worker(GPU 3)，部署模型 min_replicas=0
# ⚠️ 此測試需要全新 Cluster
########################################################################

# ==== Tab 1：Head 容器 ====

# ---- 步驟 11.1：啟動 Head ----
podman run -it --rm \
  --name joey-poc-head \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES="" \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === Head 容器內 ===
ray start --head --num-gpus=0 --port=6379 --dashboard-host=0.0.0.0 --dashboard-port=8265


# ==== Tab 2：Worker（GPU 3）====

# ---- 步驟 11.2：啟動 Worker ----
podman run -it --rm \
  --name joey-poc-worker \
  --network host \
  --security-opt=label=disable \
  --pids-limit=-1 \
  --device nvidia.com/gpu=all \
  --shm-size=10g \
  -e CUDA_VISIBLE_DEVICES=3 \
  -e VLLM_DISABLE_COMPILE_CACHE=1 \
  -v /DAT-NAS/models:/models:ro \
  --entrypoint bash \
  joey-poc-ray-vllm:v3

# === Worker 容器內 ===
ray start --address=127.0.0.1:6379 --num-gpus=1


# ==== 回到 Tab 1（Head 容器）====

# ---- 步驟 11.3：部署模型 min_replicas=0, downscale 60 秒 ----
cat > /tmp/config_autoscale.yaml << 'EOF'
applications:
  - name: llm-app
    route_prefix: /
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: opt-125m
            model_source: /models/opt-125m
          deployment_config:
            autoscaling_config:
              min_replicas: 0
              max_replicas: 1
              downscale_delay_s: 60
              upscale_delay_s: 3
          engine_kwargs:
            tensor_parallel_size: 1
            max_model_len: 2048
            gpu_memory_utilization: 0.4
EOF

serve deploy /tmp/config_autoscale.yaml
sleep 10
serve status
# 預期：可能是 DEPLOYING 或 0 replicas（因為 min_replicas=0，沒有請求所以不載入）

# ---- 步驟 11.4：發送第一次請求（觸發 cold start）----
# 在 Host 上先截圖 nvidia-smi（GPU 應該是空的）
# nvidia-smi  ← Host Tab

time curl http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"opt-125m","prompt":"Cold start test","max_tokens":20}'
# 預期：等待 20~40 秒後回應（cold start 載入模型）
# time 指令會顯示耗時

# ---- 步驟 11.5：截圖 — 模型載入後 GPU 佔用 ----
# Host 上跑 nvidia-smi
# 預期：GPU 3 佔用約 40%（模型已載入）

# ---- 步驟 11.6：等待閒置自動卸載 ----
echo "等待 90 秒讓模型閒置自動卸載..."
sleep 90
# 每 30 秒檢查一次
serve status
# 預期：replicas 數量變 0

# ---- 步驟 11.7：截圖 — GPU 釋放 ----
# Host 上跑 nvidia-smi
# 預期：GPU 3 佔用降回接近 0

# ---- 步驟 11.8：再次發送請求（再次 cold start）----
time curl http://localhost:8000/v1/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"opt-125m","prompt":"Second cold start test","max_tokens":20}'
# 預期：再次等待 20~40 秒（cold start）→ 推理成功
# 結論：min_replicas=0 可自動卸載閒置模型 + 自動 cold start 重新載入

# ---- 步驟 11.9：截圖 ----
# 1. 第一次 cold start 前：nvidia-smi GPU 空
# 2. 第一次 cold start 後：nvidia-smi GPU 佔用 40%
# 3. 閒置 90 秒後：nvidia-smi GPU 釋放
# 4. 第二次 cold start：推理成功，GPU 又佔用
# 結論：min_replicas:0 實現了「不用的模型自動釋放 GPU」的需求

# ---- 步驟 11.10：清理 ----
serve shutdown
# Tab 2（Worker）: ray stop --force && exit
# Tab 1（Head）: ray stop --force && exit
podman rm -f joey-poc-head joey-poc-worker 2>/dev/null


########################################################################
# 最終清理（每次測試完都要跑）
########################################################################

# Tab 1（Head）: ray stop --force && exit
# Tab 2（Worker）: ray stop --force && exit

# 確認沒有殘留的 POC 容器
podman ps -a | grep joey-poc

# 如果有殘留，強制刪除
podman rm -f $(podman ps -a | grep joey-poc | awk '{print $1}')

# 確認 GPU 3 已釋放
nvidia-smi

# 確認現有服務正常
podman ps