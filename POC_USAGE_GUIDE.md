# Ray Serve + vLLM GPU 資源管理 POC 使用手冊

> **測試日期**: 2026-04-09
> **測試環境**: SVA333 主機 / Podman / H100 GPU (GPU 3) / 內網離線環境
> **測試人員**: Joey

---

## 一、專案檔案說明

| 檔案 | 用途 | 說明 |
|:---|:---|:---|
| `poc_commands.sh` | 測試指令集 | 包含 Phase 0~11 的所有測試步驟，依序複製指令到終端機執行 |
| `Containerfile.joey-poc` | 容器映像檔定義 | 基於 `vllm/vllm-openai:v0.10.1.1`，離線安裝 Ray Serve + pyarrow |
| `ray_wheels.tar` | 離線安裝包 | 包含 Ray Serve 及其依賴的 `.whl` 檔案，供內網離線安裝使用 |

### Containerfile.joey-poc 內容

```dockerfile
FROM localhost/vllm/vllm-openai:v0.10.1.1
COPY ray_wheels/ /tmp/ray_wheels/
RUN pip install --no-index --find-links /tmp/ray_wheels/ "ray[serve]" && \
    pip install --no-index --find-links /tmp/ray_wheels/ pyarrow && \
    python3 -c "import pyarrow; print(f'pyarrow {pyarrow.__version__} OK')" && \
    python3 -c "import ray; print(f'ray {ray.__version__} OK')" && \
    rm -rf /tmp/ray_wheels/
```

### 建置映像檔

```bash
tar -xf ray_wheels.tar
podman build -t joey-poc-ray-vllm:v3 -f Containerfile.joey-poc .
```

---

## 二、環境架構

```
┌──────────────────────────────────────────────────────┐
│                    Host (SVA333)                      │
│                                                      │
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐  │
│  │  Head 容器   │  │ Worker 1    │  │ Worker 2    │  │
│  │  (無 GPU)    │  │ (GPU 3)     │  │ (GPU 3)     │  │
│  │  ray head    │  │ ray worker  │  │ ray worker  │  │
│  │  port: 8000  │  │ vLLM 推理   │  │ vLLM 推理   │  │
│  └─────────────┘  └─────────────┘  └─────────────┘  │
│                                                      │
│  GPU 0,1,2 = 正式服務（絕對不能動）                    │
│  GPU 3     = POC 測試專用                             │
└──────────────────────────────────────────────────────┘
```

### 安全規則

- **只能使用 GPU 3**（`CUDA_VISIBLE_DEVICES=3`）
- GPU 0, 1, 2 為正式服務，絕對不能動
- 所有容器名稱以 `joey-poc-` 開頭
- 所有容器需加 `--pids-limit=-1`（修復 pthread_create 問題）

### 必要的 Podman 參數

| 參數 | 用途 |
|:---|:---|
| `--security-opt=label=disable` | 解決 SELinux 權限問題 |
| `--pids-limit=-1` | 修復 Ray Worker pthread_create 失敗 |
| `--shm-size=10g` | 共享記憶體，避免 vLLM OOM |
| `--device nvidia.com/gpu=all` | GPU 存取（Worker 用） |
| `-e CUDA_VISIBLE_DEVICES=3` | 限制只用 GPU 3 |
| `-e VLLM_DISABLE_COMPILE_CACHE=1` | 避免離線環境編譯問題 |

---

## 三、測試階段總覽

### Phase 0~7：基礎環境驗證

| Phase | 驗證問題 | 結論 |
|:---:|:---|:---|
| **0** | 環境準備：映像檔能建成功嗎？ | 離線 wheel 安裝 Ray 2.48.0 + pyarrow 成功 ✅ |
| **1** | Ray Serve 的 HTTP 依賴齊全嗎？能啟動 echo 服務嗎？ | uvicorn、starlette、fastapi 齊全，echo 服務正常 ✅ |
| **2** | Head + Worker 分容器能組成 Cluster 嗎？ | 2 nodes + 1 GPU，Cluster 健康 ✅ |
| **3** | Cluster 上能用 `serve deploy` 部署 vLLM 模型推理嗎？ | 部署 opt-125m 成功，推理正常 ✅ |
| **4** | Worker 下線後 Head 會 crash 嗎？新 Worker 上線後服務會自動恢復嗎？ | Head 不 crash，新 Worker 加入後服務自動恢復 ✅ |
| **5** | Cluster 可以動態加入第 3 個 node 嗎？推理仍正常嗎？ | 3 nodes 動態擴展成功，推理自動調度到有 GPU 的 Worker ✅ |
| **6** | `serve shutdown` 後 GPU 記憶體會釋放嗎？ | GPU 佔用降回接近 0，資源完全釋放 ✅ |
| **7** | Client → LiteLLM → Ray Serve → Worker 全鏈路可行嗎？ | LiteLLM 整合成功，全鏈路推理正常 ✅ |

### Phase 8~11：進階 GPU 管理驗證

| Phase | 子測試 | 驗證問題 | 設定 | 結論 |
|:---:|:---:|:---|:---|:---|
| **8** | A-0 | 同一模型可以部署多個副本，讓 Head 自動分配推理工作嗎？ | `min_replicas: 2`，每個 replica `gpu_memory_utilization: 0.4` | 2 replicas 分散到 2 Worker，Head 自動 load balance ✅ |
| **8** | A-1 | 兩個不同模型可以共用同一顆 GPU 嗎？ | 兩模型各 `gpu_memory_utilization: 0.4`（合計 80%） | 兩模型同時 HEALTHY，推理正常 ✅ |
| **8** | A-2 | GPU 記憶體不夠時，第二個模型會怎樣？ | 模型 A: 0.9 + 模型 B: 0.4（合計 130%，超過 100%） | 第二個模型 DEPLOY_FAILED，Ray 不會讓 GPU 爆掉 ❌（預期行為） |
| **8** | A-3 | GPU 記憶體剛好在邊界（90%），兩個模型都能活嗎？ | 模型 A: 0.5 + 模型 B: 0.4（合計 90%） | 兩模型都 HEALTHY，推理正常 ✅ |
| **9** | 9-A | Head 可以指定模型跑在哪個 Worker 上嗎？ | Worker 註冊 `--resources='{"worker_v2": 1}'`，部署設定 `ray_actor_options.resources.worker_v2: 1` | 模型精準部署到指定 Worker ✅ |
| **9** | 9-B | 改指定另一個 Worker，證明不是巧合？ | 改指定 `worker_v1`，部署設定 `ray_actor_options.resources.worker_v1: 1` | 模型跑在不同 NODE_ID，確認 label 控制有效 ✅ |
| **10** | — | Worker 關掉後，模型會自動跑到其他 Worker 嗎？ | 2 Worker，關掉其中 1 個 | Worker 下線後服務維持 HEALTHY，推理不中斷 ✅ |
| **11** | — | 沒人在用的模型，會自動釋放 GPU 嗎？ | `min_replicas: 0`，`downscale_delay_s: 60` | 閒置 60 秒後自動卸載（DOWNSCALE_COMPLETED），GPU 歸零；新請求觸發 cold start（約 1m17s）重新載入 ✅ |

---

## 四、關鍵設定參數速查

### 部署 YAML 設定

```yaml
applications:
  - name: llm-app
    route_prefix: /
    import_path: ray.serve.llm:build_openai_app
    args:
      llm_configs:
        - model_loading_config:
            model_id: opt-125m              # 模型 ID（curl 時用）
            model_source: /models/opt-125m  # 容器內模型路徑
          deployment_config:
            autoscaling_config:
              min_replicas: 1               # 最少副本數（0=閒置自動卸載）
              max_replicas: 1               # 最多副本數
              downscale_delay_s: 60         # 閒置幾秒後縮減（min_replicas=0 時有效）
              upscale_delay_s: 3            # 幾秒後擴展
            ray_actor_options:
              resources:
                worker_v2: 1                # 指定部署到有此 label 的 Worker
          engine_kwargs:
            tensor_parallel_size: 1         # 張量並行（單 GPU 設 1）
            max_model_len: 2048             # 最大 context 長度
            gpu_memory_utilization: 0.4     # GPU 記憶體使用比例（關鍵！）
```

### Worker 註冊自訂標籤

```bash
# Worker 啟動時註冊 label
ray start --address=127.0.0.1:6379 --num-gpus=1 --resources='{"worker_v2": 1}'
```

### 常用指令

| 指令 | 用途 |
|:---|:---|
| `ray status` | 查看 Cluster 節點數、GPU 數 |
| `serve deploy /tmp/config.yaml` | 部署模型 |
| `serve status` | 查看模型部署狀態（HEALTHY / DEPLOYING / UNHEALTHY） |
| `serve shutdown` | 停止所有模型部署，釋放 GPU（不影響 Cluster） |
| `ray list actors --filter "state=ALIVE"` | 查看 replica 分佈在哪個 NODE_ID |
| `nvidia-smi` | 查看 GPU 記憶體實際使用量（在 Host 執行） |

---

## 五、Phase 8~11 結論摘要

### GPU 共用（Phase 8）

> **結論：GPU 共用可行，但必須事先規劃 `gpu_memory_utilization`，總和不能超過 ~0.95。**

### 指定 Worker 部署（Phase 9）

> **結論：透過 Ray 官方的 Custom Resource Scheduling（`ray_actor_options.resources`），Head 可以精準指定模型部署到特定 Worker。此機制為 Ray Serve API `RayActorOptionsSchema` 的 `resources` 參數，非巧合。**

### Worker 故障容錯（Phase 10）

> **結論：Worker 下線後，Ray 偵測到節點消失，服務維持 HEALTHY，推理不中斷。剩餘 Worker 自動接手服務。**

### 閒置自動卸載（Phase 11）

> **結論：`min_replicas: 0` 可實現「不用的模型自動釋放 GPU」。閒置超過設定時間後，Ray 自動 downscale，GPU 記憶體歸零。新請求觸發 cold start 重新載入（本次測試耗時約 1 分 17 秒）。適用於模型多但 GPU 不夠同時跑的場景。**

---

## 六、注意事項

1. **每個 Phase 測試前請先清理舊容器**：`podman rm -f $(podman ps -a | grep joey-poc | awk '{print $1}') 2>/dev/null`
2. **`/tmp` 內的 YAML 檔案會隨容器 `--rm` 一起消失**，`poc_commands.sh` 內每個 Phase 都會重建
3. **`serve shutdown` 只停模型，不停 Cluster**；`ray stop` 才會停整個 node
4. **模型部署後需等待 60~90 秒**才會變成 HEALTHY，請用 `serve status` 確認後再測試推理
5. **Cold start 耗時取決於模型大小**，小模型（opt-125m）約 1~2 分鐘，大模型會更久
