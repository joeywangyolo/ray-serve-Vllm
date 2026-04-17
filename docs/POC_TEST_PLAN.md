# POC 測試計畫：Ray Serve + Worker 分容器架構

> 產出日期：2026-03-25（更新：2026-03-25 安全隔離版）
> 目的：在正式環境中驗證 Ray Serve 與 vLLM 分容器架構的可行性
> 前提：正式環境目前沒有 Ray Serve，需從零開始
> **⚠️ 約束：不可停止或影響任何現有服務**

---

## 目錄

1. [環境資訊與安全約束](#1-環境資訊與安全約束)
2. [測試總覽](#2-測試總覽)
3. [Phase 0：環境準備](#phase-0環境準備)
4. [Phase 1：基線測試 — 一整包先跑起來](#phase-1基線測試--一整包先跑起來)
5. [Phase 2：方案 A — Head + Worker 分容器](#phase-2方案-a--head--worker-分容器)
6. [Phase 3：方案 A — 獨立更新測試](#phase-3方案-a--獨立更新測試)
7. [Phase 4：方案 A — 多 GPU 模型測試](#phase-4方案-a--多-gpu-模型測試)
8. [Phase 5：方案 B — Multi-App Container](#phase-5方案-b--multi-app-container)
9. [收尾清理](#收尾清理)
10. [測試結果記錄表](#測試結果記錄表)

---

## 1. 環境資訊與安全約束

### 主機資訊

| 項目 | 值 |
|------|-----|
| 主機名稱 | SVA333 |
| OS | RHEL 8.10 |
| GPU | 4x NVIDIA H100 NVL, 95830 MiB each |
| CUDA | 12.7 |
| Driver | 565.57.01 |
| Podman | 4.9.4-rhel |
| 磁碟剩餘 | ~106 GB |
| 網路 | 無法連外網 |
| 內部 Registry | treg.cathay-ins.com.tw（需認證） |

### GPU 使用現況（不可變動）

| GPU | 已用 VRAM | 剩餘 VRAM | 現有服務 | POC 可用？ |
|-----|----------|----------|---------|-----------|
| GPU 0 | 88,537 MiB | ~7 GB | python3 + VLLM::EngineCore | ❌ 不碰 |
| GPU 1 | 94,239 MiB | ~1.5 GB | 2x VLLM::EngineCore | ❌ 不碰 |
| GPU 2 | 40,368 MiB | **~54 GB** | 1x VLLM::EngineCore | ⚠️ Phase 4 小心使用 |
| GPU 3 | 4 MiB | **~93 GB** | 無 | ✅ **主要測試區** |

### 🔴 安全規則（必須遵守）

1. **絕對不停止任何現有容器**
2. **所有測試容器只能使用 GPU 3**（Phase 4 多 GPU 測試時才額外用 GPU 2）
3. **使用 `NVIDIA_VISIBLE_DEVICES` 環境變數隔離 GPU**，防止 Ray 看到其他 GPU
4. **使用不衝突的 port**：Ray Serve 用 `8099`，Ray Dashboard 用 `8265`，Ray GCS 用 `6379`
5. **所有測試容器命名加 `joey-poc-` 前綴**，方便識別和清理
6. **測試完畢立即清理**，釋放 GPU 3

### 現有可用 Image

本機已有 vLLM image，**不需要從零建**：

```
localhost/vllm/vllm-openai:v0.10.1.1    20.3 GB  ← 建議用這個當 base
localhost/vllm/vllm-openai:latest        19.6 GB
docker.io/vllm/vllm-openai:latest       19.6 GB
```

---

## 2. 測試總覽

```
Phase 0 → Phase 1 → Phase 2 → Phase 3 → Phase 4 → Phase 5 → 清理
 準備      基線       分容器    獨立更新   多GPU     方案B      收尾
 (30 min) (30 min)  (30 min) (15 min)  (15 min) (30 min)  (5 min)
```

**所有 Phase 只用 GPU 3**（除了 Phase 4 額外用 GPU 2）。
**測試用模型**：TinyLlama-1.1B（~2 GB），不會影響 GPU 2 上現有的 ~40 GB 服務。

---

## Phase 0：環境準備

### 步驟 0.1：確認現有 image 裡有沒有 Ray

```bash
podman run --rm localhost/vllm/vllm-openai:v0.10.1.1 pip list 2>/dev/null | grep -i ray
```

**如果有 Ray 輸出** → 直接用這個 image，跳到步驟 0.3
**如果沒有** → 需要建 image，繼續步驟 0.2

### 步驟 0.2：建立測試用 Image（如果現有 image 沒有 Ray）

需要建 2 個 image：

**Image 1：All-in-One（Ray Serve + vLLM，Phase 1 和方案 A Worker 用）**

```dockerfile
# 檔名：Containerfile.joey-poc-allinone
FROM localhost/vllm/vllm-openai:v0.10.1.1

# 加裝 Ray Serve（vLLM 已經在 base image 裡）
# 注意：無法連外網，需要離線安裝方式
# 方式 A：如果有內部 PyPI mirror
#   RUN pip install --index-url <internal-pypi> "ray[serve]"
# 方式 B：如果用離線 wheel 包
#   COPY ray_wheels/ /tmp/ray_wheels/
#   RUN pip install /tmp/ray_wheels/*.whl

RUN pip install "ray[serve]"

CMD ["bash"]
```

```bash
podman build -t joey-poc-ray-vllm:v1 -f Containerfile.joey-poc-allinone .
```

**Image 2：Head-Only（只有 Ray Serve，Phase 2 Head 用）**

```dockerfile
# 檔名：Containerfile.joey-poc-head
FROM localhost/vllm/vllm-openai:v0.10.1.1

# 同樣加裝 Ray Serve
# （先用跟 Worker 一樣的 image，Phase 5 再測試能不能拿掉 vLLM）
RUN pip install "ray[serve]"

CMD ["bash"]
```

```bash
podman build -t joey-poc-ray-head:v1 -f Containerfile.joey-poc-head .
```

> **注意**：如果 `pip install` 因為無法連外網而失敗，你需要先在可以連外網的機器上
> 下載 wheel 包，再帶到這台機器上安裝。需要什麼 wheel 包可以跟我說。

### 步驟 0.3：確認模型檔案位置

```bash
# 查看現有容器掛載了哪些模型路徑
podman inspect --format='{{range .Mounts}}{{.Source}} -> {{.Destination}}{{"\n"}}{{end}}' $(podman ps -q | head -1)

# 或直接找模型檔案
find / -maxdepth 3 -name "config.json" -path "*/TinyLlama*" 2>/dev/null
find / -maxdepth 3 -name "config.json" -path "*/Qwen*" 2>/dev/null
ls /model/ 2>/dev/null || ls /models/ 2>/dev/null || ls /DAT-NAS/ 2>/dev/null
```

> 從截圖看到現有容器的 COMMAND 裡有 `--model /DAT-NAS/...` 的路徑，
> 模型可能在 `/DAT-NAS/` 下面。請確認路徑並記錄下來。

### 步驟 0.4：確認 port 沒有衝突

```bash
# 確認我們要用的 port 是否空閒
ss -tlnp | grep -E '8099|8265|6379'
```

如果有衝突，需要改用其他 port。

### Phase 0 完成標準

- [ ] 知道現有 image 有沒有 Ray
- [ ] 測試用 image 準備好（或確認現有 image 可直接用）
- [ ] 知道模型檔案在哪裡（記錄路徑：____________）
- [ ] 確認 port 8099、8265、6379 沒有衝突

---

## Phase 1：基線測試 — 一整包先跑起來

### 目標

用 **一個容器** 在 **GPU 3** 上跑 Ray Serve + vLLM，確認基本功能正常。

### 步驟 1.1：啟動容器（只給 GPU 3）

```bash
podman run -it --rm \
  --name joey-poc-allinone \
  --network host \
  --device nvidia.com/gpu=3 \
  --shm-size=4g \
  -e NVIDIA_VISIBLE_DEVICES=3 \
  -v <模型路徑>:/models:ro \
  joey-poc-ray-vllm:v1 \
  bash
```

> **替換 `<模型路徑>`**：例如 `/DAT-NAS/models` 或 Phase 0 找到的路徑。
>
> **關鍵安全措施**：
> - `--device nvidia.com/gpu=3` → 容器只能看到 GPU 3
> - `-e NVIDIA_VISIBLE_DEVICES=3` → 雙重保險，確保只用 GPU 3
> - `--shm-size=4g` → 單 GPU 不需要太大共享記憶體

### 步驟 1.2：確認容器內只看到 1 顆 GPU

```bash
# 在容器內
nvidia-smi
# 預期：只看到 1 顆 GPU（顯示為 GPU 0，但實際對應 Host 的 GPU 3）

python3 -c "import torch; print(f'可見 GPU 數量: {torch.cuda.device_count()}')"
# 預期：可見 GPU 數量: 1
```

**⚠️ 如果看到超過 1 顆 GPU，立即停止，不要繼續。**

### 步驟 1.3：啟動 Ray（只告訴它有 1 顆 GPU）

```bash
ray start --head --num-gpus=1 --dashboard-host=0.0.0.0 --port=6379 --dashboard-port=8265

ray status
# 預期：1 node, 1 GPU
```

### 步驟 1.4：建立 config 並部署

```bash
cat > /tmp/config.yaml << 'EOF'
applications:
  - name: llm-app
    route_prefix: /
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: tinyllama
            model_source: /models/TinyLlama-1.1B-Chat-v1.0
          deployment_config:
            autoscaling_config:
              min_replicas: 1
              max_replicas: 1
          engine_kwargs:
            tensor_parallel_size: 1
            max_model_len: 2048
    runtime_env:
      env_vars:
        RAY_SERVE_HTTP_PORT: "8099"
EOF
```

> **注意**：`model_source` 路徑需要根據實際模型位置調整。
> 如果沒有 TinyLlama，可以用機器上已有的任何小模型替代。

```bash
# 設定 Ray Serve 使用 port 8099（避免跟現有服務衝突）
export RAY_SERVE_HTTP_PORT=8099

serve deploy /tmp/config.yaml

# 等待模型載入
sleep 60
serve status
```

> **⚠️ 如果 `serve deploy` 失敗**：
> - 如果是 `ImportError` → 記錄錯誤訊息，可能需要額外安裝依賴
> - 如果是模型路徑找不到 → 修正 `model_source` 路徑
> - 如果是 port 衝突 → 換一個 port

### 步驟 1.5：測試推理

```bash
curl http://localhost:8099/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "tinyllama",
    "messages": [{"role": "user", "content": "Say hello in one sentence."}],
    "max_tokens": 50
  }'
```

### 步驟 1.6：確認沒有影響現有服務

**在 Host 上**（開另一個 SSH session）：

```bash
# 確認現有服務還正常
nvidia-smi
# GPU 0, 1, 2 的使用量應該跟測試前一樣
# GPU 3 應該多了一個新的 vLLM process

# 測試現有服務還能回應（用你們現有的模型 endpoint）
# 例如：curl http://localhost:8002/v1/models
```

### 步驟 1.7：測試完畢，清理

```bash
# 在容器內
ray stop
exit
# 容器會自動刪除（因為用了 --rm）
```

在 Host 上確認 GPU 3 釋放：

```bash
nvidia-smi
# GPU 3 應該回到接近 0 MiB
```

### Phase 1 完成標準

- [ ] 容器內只看到 1 顆 GPU
- [ ] `ray status` 顯示 1 node, 1 GPU
- [ ] `curl` 推理請求得到正常回應
- [ ] GPU 3 被使用，GPU 0/1/2 沒有變化
- [ ] 現有服務不受影響
- [ ] 清理完成，GPU 3 釋放

---

## Phase 2：方案 A — Head + Worker 分容器

### 目標

拆成 Head（Ray Serve）+ Worker（vLLM）兩個容器，驗證功能與 Phase 1 一致。
**需要 2 個 SSH session（MobaXterm 開 2 個 tab）。**

### 步驟 2.1：啟動 Head 容器（不給 GPU）— Tab 1

```bash
podman run -it --rm \
  --name joey-poc-head \
  --network host \
  -e NVIDIA_VISIBLE_DEVICES="" \
  -e RAY_SERVE_HTTP_PORT=8099 \
  joey-poc-ray-vllm:v1 \
  bash
```

> **注意**：Head 不給任何 GPU。`NVIDIA_VISIBLE_DEVICES=""` 確保看不到 GPU。

在 Head 容器內：

```bash
ray start --head --num-gpus=0 --port=6379 --dashboard-host=0.0.0.0 --dashboard-port=8265

ray status
# 預期：1 node, 0 GPUs
```

### 步驟 2.2：啟動 Worker 容器（只給 GPU 3）— Tab 2

```bash
podman run -it --rm \
  --name joey-poc-worker \
  --network host \
  --device nvidia.com/gpu=3 \
  --shm-size=4g \
  -e NVIDIA_VISIBLE_DEVICES=3 \
  -v <模型路徑>:/models:ro \
  joey-poc-ray-vllm:v1 \
  bash
```

在 Worker 容器內：

```bash
# 先確認只看到 1 顆 GPU
nvidia-smi

# 加入 Head 的 Cluster
# 因為用 --network host，Head IP 就是 127.0.0.1
ray start --address=127.0.0.1:6379 --num-gpus=1
```

### 步驟 2.3：確認叢集狀態

回到 **Tab 1（Head 容器）**：

```bash
ray status
# 預期：
#   2 nodes
#   Head: 0 GPUs
#   Worker: 1 GPU
```

### 步驟 2.4：在 Head 上部署模型

在 Head 容器內：

```bash
cat > /tmp/config.yaml << 'EOF'
applications:
  - name: llm-app
    route_prefix: /
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: tinyllama
            model_source: /models/TinyLlama-1.1B-Chat-v1.0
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
```

> **⚠️ 如果 Head 報 ImportError（找不到 vLLM）**：
> 這代表 `ray.serve.llm` 在 Head 上也需要 vLLM。
> 解法：我們的 poc-ray-vllm image 已經包含 vLLM，所以 Head 也用這個 image 就好。
> Head 不會實際使用 GPU，只是需要 vLLM 做 config 解析。
> **記錄這個結果到測試記錄表。**

### 步驟 2.5：測試推理

```bash
curl http://localhost:8099/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "tinyllama",
    "messages": [{"role": "user", "content": "Say hello in one sentence."}],
    "max_tokens": 50
  }'
```

### 步驟 2.6：確認隔離

在 **Host 上**（Tab 3）：

```bash
nvidia-smi
# 確認：
#   GPU 0, 1, 2 使用量沒變
#   GPU 3 有新的 vLLM process
```

### 步驟 2.7：清理（如果不繼續 Phase 3）

如果要休息或中斷，先清理：

```bash
# Tab 1（Head）
ray stop && exit

# Tab 2（Worker）
ray stop && exit
```

### Phase 2 完成標準

- [ ] `ray status` 顯示 2 nodes（Head 0 GPU + Worker 1 GPU）
- [ ] `serve deploy` 成功
- [ ] `curl` 推理正常回應
- [ ] 模型跑在 Worker 容器（GPU 3）上
- [ ] 現有服務 GPU 0/1/2 不受影響

---

## Phase 3：方案 A — 獨立更新測試

### 目標

驗證停掉 Worker、換新 Worker 後，Head 不用重啟，模型能恢復。
**接續 Phase 2，不要清理。**

### 步驟 3.1：確認目前服務正常

```bash
# Tab 1（Head 容器內）
serve status
# 預期：HEALTHY

curl http://localhost:8099/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model": "tinyllama", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10}'
```

### 步驟 3.2：模擬 Worker 下線

在 **Tab 2（Worker 容器內）**：

```bash
ray stop
exit
# Worker 容器結束
```

### 步驟 3.3：觀察 Head 容器反應

在 **Tab 1（Head 容器內）**：

```bash
# 等 10 秒讓 Ray 偵測到 Worker 離線
sleep 10

ray status
# 預期：只剩 1 node（Head），Worker 消失

serve status
# 預期：UNHEALTHY

# 重要：Head 容器本身有沒有 crash？你還能打指令嗎？
# 記錄：Head 存活 = ✅ / Head crash = ❌
```

### 步驟 3.4：啟動新 Worker

在 **Tab 2**（新 session）：

```bash
podman run -it --rm \
  --name joey-poc-worker-v2 \
  --network host \
  --device nvidia.com/gpu=3 \
  --shm-size=4g \
  -e NVIDIA_VISIBLE_DEVICES=3 \
  -v <模型路徑>:/models:ro \
  joey-poc-ray-vllm:v1 \
  bash
```

```bash
ray start --address=127.0.0.1:6379 --num-gpus=1
```

### 步驟 3.5：檢查服務恢復

回到 **Tab 1（Head 容器）**：

```bash
sleep 10
ray status
# 預期：2 nodes 恢復

serve status
# 可能結果：
#   A. 自動恢復 HEALTHY → 最佳情況 ✅
#   B. 仍然 UNHEALTHY → 嘗試手動 redeploy：
serve deploy /tmp/config.yaml
sleep 60
serve status
```

```bash
curl http://localhost:8099/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model": "tinyllama", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10}'
```

### 步驟 3.6：清理

```bash
# Tab 1（Head）: ray stop && exit
# Tab 2（Worker）: ray stop && exit
```

### Phase 3 完成標準

- [ ] Worker 下線後，Head 容器沒有 crash
- [ ] 新 Worker 加入叢集成功
- [ ] 服務恢復（自動 or 手動 redeploy）
- [ ] 推理正常
- [ ] 整個過程 **Head 容器不需要重啟**

---

## Phase 4：方案 A — 多 GPU 模型測試

### 目標

驗證 tensor_parallel_size=2，模型跨 GPU 2 + GPU 3。

### ⚠️ 安全評估

- GPU 2 目前已用 ~40 GB，剩 ~54 GB
- TinyLlama 1.1B 約 2 GB，TP=2 時每顆 GPU 只用 ~1 GB
- **影響極小**，不會影響 GPU 2 上現有服務
- 但如果擔心，**可以跳過此 Phase**

### 步驟 4.1：啟動 Head（Tab 1）

```bash
podman run -it --rm \
  --name joey-poc-head-tp2 \
  --network host \
  -e NVIDIA_VISIBLE_DEVICES="" \
  -e RAY_SERVE_HTTP_PORT=8099 \
  joey-poc-ray-vllm:v1 \
  bash
```

```bash
ray start --head --num-gpus=0 --port=6379 --dashboard-host=0.0.0.0 --dashboard-port=8265
```

### 步驟 4.2：啟動 Worker（給 GPU 2 + GPU 3）— Tab 2

```bash
podman run -it --rm \
  --name joey-poc-worker-tp2 \
  --network host \
  --device nvidia.com/gpu=2 \
  --device nvidia.com/gpu=3 \
  --shm-size=8g \
  -e NVIDIA_VISIBLE_DEVICES=2,3 \
  -v <模型路徑>:/models:ro \
  joey-poc-ray-vllm:v1 \
  bash
```

```bash
nvidia-smi
# 預期：看到 2 顆 GPU

ray start --address=127.0.0.1:6379 --num-gpus=2
```

### 步驟 4.3：部署 TP=2 模型

在 Head 容器內：

```bash
cat > /tmp/config_tp2.yaml << 'EOF'
applications:
  - name: llm-app
    route_prefix: /
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: tinyllama
            model_source: /models/TinyLlama-1.1B-Chat-v1.0
          deployment_config:
            autoscaling_config:
              min_replicas: 1
              max_replicas: 1
          engine_kwargs:
            tensor_parallel_size: 2
            max_model_len: 2048
EOF

serve deploy /tmp/config_tp2.yaml
sleep 60
serve status
```

### 步驟 4.4：驗證

```bash
# 推理
curl http://localhost:8099/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model": "tinyllama", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10}'

# Host 上確認 GPU 使用
# nvidia-smi 應該看到 GPU 2 和 GPU 3 都有新的 vLLM process
```

### 步驟 4.5：清理

```bash
# 立即清理，釋放 GPU 2
# Tab 1: ray stop && exit
# Tab 2: ray stop && exit
```

### Phase 4 完成標準

- [ ] Worker 看到 2 顆 GPU
- [ ] TP=2 部署成功
- [ ] 推理正常
- [ ] GPU 2 上現有服務不受影響
- [ ] 清理完成

---

## Phase 5：方案 B — Multi-App Container

### 目標

測試 `image_uri` 方式讓 Ray 自動管理 vLLM 容器。

### 前提

- Phase 1 已成功
- **此功能標記為 Experimental，可能失敗是正常的**

### 步驟 5.1：啟動 Ray Cluster 容器（只給 GPU 3）

```bash
podman run -it --rm \
  --name joey-poc-planb \
  --network host \
  --device nvidia.com/gpu=3 \
  --shm-size=4g \
  --privileged \
  -e NVIDIA_VISIBLE_DEVICES=3 \
  -v <模型路徑>:/models:ro \
  joey-poc-ray-vllm:v1 \
  bash
```

> `--privileged` 是方案 B 必要的，因為 Ray 需要在容器內用 Podman 啟動子容器。

```bash
ray start --head --num-gpus=1 --port=6379 --dashboard-host=0.0.0.0 --dashboard-port=8265
```

### 步驟 5.2：確認容器內有 Podman

```bash
podman --version
# 如果找不到 → 方案 B 無法在此環境測試，跳過
```

### 步驟 5.3：部署（使用 image_uri）

```bash
cat > /tmp/config_planb.yaml << 'EOF'
applications:
  - name: llm-app
    route_prefix: /
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: tinyllama
            model_source: /models/TinyLlama-1.1B-Chat-v1.0
          deployment_config:
            autoscaling_config:
              min_replicas: 1
              max_replicas: 1
          engine_kwargs:
            tensor_parallel_size: 1
            max_model_len: 2048
    runtime_env:
      image_uri: "joey-poc-ray-vllm:v1"
EOF

serve deploy /tmp/config_planb.yaml
sleep 90
serve status
```

### 步驟 5.4：驗證

```bash
# 在 Host 上
podman ps | grep joey-poc
# 預期：看到 joey-poc-planb + 一個被 Ray 自動建立的子容器

curl http://localhost:8099/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model": "tinyllama", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10}'
```

### 步驟 5.5：清理

```bash
ray stop && exit
```

### Phase 5 完成標準

- [ ] 容器內 Podman 可用
- [ ] Ray 自動建立子容器
- [ ] 推理正常
- [ ] 或記錄失敗原因

---

## 收尾清理

**每個 Phase 結束後都要確認清理乾淨。**

```bash
# 在 Host 上確認沒有殘留的 POC 容器
podman ps -a | grep joey-poc
# 如果有殘留：
podman rm -f $(podman ps -a | grep joey-poc | awk '{print $1}')

# 確認 GPU 3 已釋放
nvidia-smi
# GPU 3 應該回到 ~4 MiB

# 確認現有服務正常
podman ps | grep -v poc
# 所有現有容器都還在跑
```

---

## 測試結果記錄表

### Phase 0：環境準備

| 項目 | 結果 | 備註 |
|------|------|------|
| 現有 image 有 Ray？ | ⬜ 有 / ⬜ 沒有 | `pip list \| grep ray` |
| 測試 image 建立 | ⬜ 成功 / ⬜ 失敗 | |
| 模型檔案路徑 | | |
| Port 8099 可用？ | ⬜ 是 / ⬜ 否 | |

### Phase 1：基線測試（一整包，只用 GPU 3）

| 項目 | 結果 | 備註 |
|------|------|------|
| 容器只看到 1 顆 GPU | ⬜ 是 / ⬜ 否 | |
| ray start 成功 | ⬜ 成功 / ⬜ 失敗 | |
| serve deploy 成功 | ⬜ 成功 / ⬜ 失敗 | |
| curl 推理成功 | ⬜ 成功 / ⬜ 失敗 | |
| 現有服務未受影響 | ⬜ 是 / ⬜ 否 | |
| 清理完成 | ⬜ 是 | |

### Phase 2：方案 A — 分容器（只用 GPU 3）

| 項目 | 結果 | 備註 |
|------|------|------|
| Head 啟動成功（0 GPU） | ⬜ 成功 / ⬜ 失敗 | |
| Worker 加入叢集（1 GPU） | ⬜ 成功 / ⬜ 失敗 | |
| ray status 顯示 2 nodes | ⬜ 成功 / ⬜ 失敗 | |
| serve deploy 成功 | ⬜ 成功 / ⬜ 失敗 | |
| Head 需要 vLLM 嗎？ | ⬜ 需要 / ⬜ 不需要 | |
| curl 推理成功 | ⬜ 成功 / ⬜ 失敗 | |
| GPU 只用到 GPU 3 | ⬜ 是 / ⬜ 否 | |
| 現有服務未受影響 | ⬜ 是 / ⬜ 否 | |

### Phase 3：獨立更新

| 項目 | 結果 | 備註 |
|------|------|------|
| Worker 下線後 Head 存活 | ⬜ 是 / ⬜ 否 | |
| 新 Worker 加入成功 | ⬜ 成功 / ⬜ 失敗 | |
| 服務恢復方式 | ⬜ 自動 / ⬜ 手動 redeploy | |
| 推理恢復正常 | ⬜ 成功 / ⬜ 失敗 | |
| Head 全程不重啟 | ⬜ 是 / ⬜ 否 | |

### Phase 4：多 GPU（GPU 2 + GPU 3）

| 項目 | 結果 | 備註 |
|------|------|------|
| Worker 看到 2 顆 GPU | ⬜ 成功 / ⬜ 失敗 | |
| TP=2 部署成功 | ⬜ 成功 / ⬜ 失敗 | |
| 推理成功 | ⬜ 成功 / ⬜ 失敗 | |
| GPU 2 現有服務未受影響 | ⬜ 是 / ⬜ 否 | |

### Phase 5：方案 B

| 項目 | 結果 | 備註 |
|------|------|------|
| 容器內 Podman 可用 | ⬜ 是 / ⬜ 否 | |
| Ray 自動建立子容器 | ⬜ 成功 / ⬜ 失敗 | |
| 推理成功 | ⬜ 成功 / ⬜ 失敗 | ||
