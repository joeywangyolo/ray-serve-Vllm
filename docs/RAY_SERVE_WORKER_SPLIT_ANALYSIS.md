# Ray Serve 與 Ray Worker 分容器架構可行性分析

> 產出日期：2026-03-24
> 分析目的：驗證是否可將 Ray Serve 與執行 vLLM 的 Ray Worker 拆分為不同容器，以提升更新與維運彈性

---

## 目錄

1. [核心訴求](#1-核心訴求)
2. [背景知識：Ray Cluster 架構](#2-背景知識ray-cluster-架構)
3. [可行性分析：兩種分容器方案](#3-可行性分析兩種分容器方案)
4. [功能完整性驗證](#4-功能完整性驗證)
5. [維運彈性分析：獨立更新可行性](#5-維運彈性分析獨立更新可行性)
6. [限制與風險](#6-限制與風險)
7. [正式環境驗證步驟規劃](#7-正式環境驗證步驟規劃)
8. [結論](#8-結論)

---

## 1. 核心訴求

### 主管的問題

> 是否可將 Ray Serve 與執行 vLLM / 模型的 Ray Worker 拆分為不同容器，並以 Ray Cluster 方式串接，藉此提升更新與維運彈性，避免未來更新 Ray Serve、vLLM 或模型時需要整包重部署。

### 需要驗證的具體問題

| # | 問題 | 關鍵字 |
|---|------|--------|
| A | Ray Serve 和 Ray Worker 能不能分成兩個 container？ | 分容器 |
| B | 分開後，功能跟一整包是不是完全一樣？ | 功能完整性 |
| C | 一個 Worker 能不能跨多顆 GPU？ | 多 GPU 支援 |
| D | 超大模型能不能跨 Worker / 跨 GPU 執行？ | 跨節點 TP/PP |
| E | 更新 vLLM 時，是不是只要動 Worker 那邊？ | 獨立更新 |
| F | 更新 Ray Serve 時，是不是不用動 Worker？ | 獨立更新 |

---

## 2. 背景知識：Ray Cluster 架構

Ray 原生就是一個分散式框架，天然支援多節點（多容器）架構：

```
┌─── Head Node（Container A）───┐    ┌─── Worker Node（Container B）───┐
│                               │    │                                │
│  ray start --head             │    │  ray start --address=<head>    │
│                               │    │                                │
│  角色：                        │    │  角色：                         │
│  - 叢集管理（GCS）             │◄──►│  - 提供運算資源（CPU/GPU）      │
│  - Ray Serve 控制層            │    │  - 執行 Actor / Task           │
│  - 路由 & 負載均衡             │    │  - 運行 vLLM engine            │
│  - 不需要 GPU                 │    │  - 需要 GPU                    │
│                               │    │                                │
└───────────────────────────────┘    └────────────────────────────────┘
```

### 文件佐證

**來源：[vLLM — Distributed Inference and Serving](https://docs.vllm.ai/en/v0.8.3/serving/distributed_serving.html)**

> *"Pick a node as the **head node**, and run the following command:*
> *`bash run_cluster.sh vllm/vllm-openai ip_of_head_node --head ...`"*
>
> *"On the rest of the **worker nodes**, run the following command:*
> *`bash run_cluster.sh vllm/vllm-openai ip_of_head_node --worker ...`"*

這是 vLLM 官方文件中明確展示的 **多容器 Ray Cluster** 做法。

---

## 3. 可行性分析：兩種分容器方案

### 方案 A：Ray Cluster 分節點（Head + Worker 分容器）

**架構**：

```
Container A（Head Node）            Container B（Worker Node）
┌──────────────────────┐           ┌──────────────────────┐
│ ray start --head     │           │ ray start            │
│   --num-gpus=0       │◄─ 網路 ─►│   --address=<head>   │
│                      │           │                      │
│ 安裝：               │           │ 安裝：               │
│ - Ray                │           │ - Ray（同版本）       │
│ - ray.serve.llm      │           │ - vLLM               │
│                      │           │ - 模型檔案            │
│ 執行：               │           │                      │
│ - serve deploy       │           │ 執行：               │
│   config.yaml        │           │ - vLLM engine actors │
│                      │           │ - GPU 運算            │
└──────────────────────┘           └──────────────────────┘
```

**可行性：✅ 可行（官方支援）**

**文件佐證**：

**來源：[vLLM — Distributed Inference and Serving](https://docs.vllm.ai/en/v0.8.3/serving/distributed_serving.html)**

> *"Then you get a **ray cluster of containers**."*

> *"In the container, you can use vLLM as usual, just as you have **all the GPUs on one node**: vLLM will be able to leverage GPU resources of **all nodes** in the Ray cluster"*

**來源：[Cross-node parallelism](https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html)**

> *"If workers **can't fit on a single node**, they automatically **spill to other nodes**. This enables cross-node deployments when single-node resources are insufficient."*

---

### 方案 B：Multi-App Container（同一 Cluster，不同 Image）

Ray Serve 有一個官方功能，可以讓不同 Application 跑在不同的 container image 裡。

**架構**：

```
Ray Cluster（可以是單節點或多節點）
│
├─ Application: llm-service
│    runtime_env:
│      image_uri: "treg.cathay-ins.com.tw/vllm-worker:v1"
│    → Replica actors 跑在 vLLM container 裡
│
└─ Ray Serve 控制層
     跑在 host 或 base container
```

**可行性：✅ 可行，但標記為實驗性（Experimental）**

**文件佐證**：

**來源：[Run Multiple Applications in Different Containers](https://docs.ray.io/en/latest/serve/advanced-guides/multi-app-container.html)**

> *"This section explains how to run multiple Serve applications on the same cluster in **separate containers with different images**."*

> *"This feature is **experimental** and the API is subject to change."*

> *"The **`image_uri`** runtime environment feature uses **Podman** to start and run containers."*

Config 範例（文件原文）：
```yaml
applications:
  - name: whisper
    import_path: whisper_example:entrypoint
    route_prefix: /whisper
    runtime_env:
      image_uri: {IMG1}
  - name: resnet
    import_path: resnet50_example:app
    route_prefix: /resnet
    runtime_env:
      image_uri: {IMG2}
```

**重要**：這個方案使用 **Podman**，而你們的環境正好也是用 Podman，所以技術上是相容的。

---

### 方案對比

| 比較項目 | 方案 A：Head + Worker 分容器 | 方案 B：Multi-App Container |
|---------|---------------------------|---------------------------|
| **官方支援度** | ✅ 正式支援 | ⚠️ 實驗性（Experimental） |
| **容器技術** | 任意（Podman/Docker） | 僅 Podman |
| **分離粒度** | 節點層級（Head vs Worker） | 應用層級（不同 Image） |
| **網路需求** | 容器間需網路互通 | 同機器，透過 Podman 管理 |
| **GPU 跨容器** | ✅ 支援 | ✅ 支援 |
| **適合場景** | 多機器 / 多節點部署 | 同機器、不同依賴的 App |
| **更新彈性** | Worker image 獨立更新 | 每個 App image 獨立更新 |

---

## 4. 功能完整性驗證

### 問題 C：一個 Worker 能不能使用多顆 GPU？

**答案：✅ 可以**

**文件佐證**：

**來源：[Cross-node parallelism](https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html)**

> *"Tensor parallelism splits model weights across **multiple GPUs**, with each GPU processing a portion of the model's tensors for each forward pass."*

一個 Worker Node 可以有多顆 GPU，透過 `tensor_parallel_size` 設定使用幾顆。

---

### 問題 D：超大模型能不能跨 Worker / 跨 GPU 執行？

**答案：✅ 可以**

**文件佐證**：

**來源：[Cross-node parallelism](https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html)**

> *"Ray Serve LLM supports **cross-node** tensor parallelism (TP) and pipeline parallelism (PP), allowing you to distribute model inference across **multiple GPUs and nodes**."*

> *"If workers can't fit on a single node, they **automatically spill to other nodes**."*

這表示：
- 如果一個模型需要 `tensor_parallel_size=4`，但一個 Worker Node 只有 2 顆 GPU
- Ray 會自動把另外 2 個 vLLM worker actor 分配到另一個 Worker Node
- 模型跨節點（跨容器）運行

**來源：[vLLM — Distributed Inference and Serving](https://docs.vllm.ai/en/v0.8.3/serving/distributed_serving.html)**

> *"In the container, you can use vLLM as usual, just as you have all the GPUs on one node: **vLLM will be able to leverage GPU resources of all nodes** in the Ray cluster"*

---

### 問題 B 總結：分開後功能是否完整？

| 功能 | 一整包 | 分容器（方案 A） | 備註 |
|------|--------|-----------------|------|
| 自動 GPU 分配 | ✅ | ✅ | Ray 跨節點排程 |
| 單模型多 GPU（TP） | ✅ | ✅ | 跨節點 TP 有文件支援 |
| 超大模型跨 GPU（PP） | ✅ | ✅ | 跨節點 PP 有文件支援 |
| Autoscaling | ✅ | ✅ | Ray Serve 控制層管理 |
| 模型路由 | ✅ | ✅ | Head Node 上的 Ray Serve |
| Placement Group | ✅ | ✅ | 跨節點 Placement Group |
| CUDA_VISIBLE_DEVICES 隔離 | ✅ | ✅ | 每個 actor 獨立設定 |

**結論：分容器後功能應與一整包相同。** 但需要實測確認。

---

## 5. 維運彈性分析：獨立更新可行性

### 問題 E：更新 vLLM 時，是否只需動 Worker？

| 場景 | 操作 | 影響範圍 |
|------|------|---------|
| vLLM 版本升級 | 重建 Worker container image → 重啟 Worker | ⚠️ Worker 需重啟，模型暫時不可用 |
| | Head 不用動 | ✅ Ray Serve 控制層不受影響 |

**可行，但有條件**：
- Worker image 包含新版 vLLM → 重建 image
- 重啟 Worker → Worker 上的模型需重新載入
- Head container 不需要重啟

### 問題 F：更新 Ray Serve 時，是否不用動 Worker？

| 場景 | 操作 | 影響範圍 |
|------|------|---------|
| Ray Serve config 更新（加減模型） | `serve deploy new_config.yaml` | ✅ 熱更新，Worker 不用動 |
| Ray 版本升級 | ⚠️ Head 和 Worker **都要更新** | ❌ 兩邊都要動 |

**文件佐證**：

**來源：[Ray Core — Resources](https://docs.ray.io/en/latest/ray-core/scheduling/resources.html)**

> *"Ray resources are logical"*

Ray Cluster 要求所有節點的 **Ray 版本必須一致**。因此 Ray 版本升級無法只動一邊。

**來源：[Run Multiple Applications in Different Containers](https://docs.ray.io/en/latest/serve/advanced-guides/multi-app-container.html)**

> *"The **Ray version and Python version** in the container must match those of the host environment **exactly**. Note that for Python, the versions must match **down to the patch number**."*

### 獨立更新可行性總結

| 更新項目 | 只動 Head？ | 只動 Worker？ | 說明 |
|---------|-----------|-------------|------|
| **新增/移除模型** | ✅ 只改 config | 不用動 | `serve deploy` 熱更新 |
| **模型檔案更新** | 不用動 | ✅ 更新模型檔 | 共享儲存可能不用重啟 |
| **vLLM 版本升級** | 不用動 | ✅ 重建 image | Worker 需重啟 |
| **Ray Serve config 調參** | ✅ 只改 config | 不用動 | 路由、autoscaling 等 |
| **Ray 版本升級** | ❌ 要動 | ❌ 要動 | 版本必須一致 |
| **Python 版本升級** | ❌ 要動 | ❌ 要動 | 版本必須一致（含 patch） |

---

## 6. 限制與風險

### 6.1 Ray 版本綁定

**Head 和 Worker 的 Ray 版本必須完全一致。**

> *"The Ray version and Python version in the container must match those of the host environment exactly."*
>
> 資料來源：[Run Multiple Applications in Different Containers](https://docs.ray.io/en/latest/serve/advanced-guides/multi-app-container.html)

### 6.2 Head Node 是否需要安裝 vLLM？

`ray.serve.llm` 模組屬於 Ray 的一部分，但其內部可能 import vLLM 相關模組做設定驗證。

- **如果 Head Node 跑 `serve deploy config.yaml`**：需確認 `ray.serve.llm` 是否在 Head 上需要 vLLM
- **這是需要實測的項目**

### 6.3 容器間網路

Head 和 Worker 容器之間需要網路互通：
- Ray 使用多個 port（GCS、Object Store、Dashboard 等）
- vLLM 的 NCCL 通訊需要高速網路（如果跨節點 TP）

### 6.4 模型檔案存取

Worker 容器需要能存取模型檔案：
- 可用 volume mount 掛載共享儲存
- 或在 Worker image 中內建模型

### 6.5 方案 B（Multi-App Container）的額外限制

- 標記為 **Experimental**，API 可能變動
- 目前 `image_uri` 只支援搭配 `config` 和 `env_vars`，不支援其他 runtime_env 功能
- 需要 `--privileged` 權限（如果 raylet 本身也在容器內）

---

## 7. 正式環境驗證步驟規劃

### 環境資訊

- 主機：RHEL 8.10
- GPU：4x H100 NVL, 95830 MiB each
- 容器化：Podman
- 網路：無法連外網，內部 registry: `treg.cathay-ins.com.tw`
- Ray：2.40.0（容器內已安裝）
- Python：3.12.9

---

### 階段 1：基礎 — Ray Cluster 分容器建立

**目的**：驗證 Head + Worker 分容器可以組成 Ray Cluster

```
步驟：
1. 準備兩個 container image
   - Image A（Head）：Ray + ray.serve.llm
   - Image B（Worker）：Ray + vLLM + 模型

2. 啟動 Head container（不分配 GPU）
   podman run --name ray-head \
     --network host \
     image-a \
     ray start --head --num-gpus=0 --dashboard-host=0.0.0.0

3. 啟動 Worker container（分配 GPU）
   podman run --name ray-worker \
     --device nvidia.com/gpu=all \
     --network host \
     image-b \
     ray start --address=<head_ip>:6379

4. 在 Head container 內確認叢集狀態
   ray status
   ray list nodes

驗證標準：
   ✅ ray status 顯示 2 個 nodes
   ✅ ray list nodes 顯示 Worker node 有 4 顆 GPU
```

---

### 階段 2：功能 — Ray Serve 部署模型到 Worker

**目的**：驗證 Ray Serve 在 Head 上部署，模型跑在 Worker 上

```
步驟：
1. 在 Head container 內執行
   serve deploy config.yaml

   config.yaml 內容：
   - 小模型（如 TinyLlama）
   - tensor_parallel_size=1

2. 觀察：
   - Head 上：Ray Dashboard 顯示 deployment 狀態
   - Worker 上：nvidia-smi 顯示模型載入到 GPU

3. 測試推理
   curl http://<head_ip>:8000/v1/chat/completions \
     -d '{"model": "tinyllama", "messages": [{"role": "user", "content": "hello"}]}'

驗證標準：
   ✅ 模型跑在 Worker container 的 GPU 上
   ✅ 推理請求從 Head 成功路由到 Worker
   ✅ Head container 本身不佔 GPU
```

---

### 階段 3：多 GPU — tensor_parallel_size=2

**目的**：驗證分容器後，單一模型跨多顆 GPU 仍然正常

```
步驟：
1. 部署一個模型，tensor_parallel_size=2

2. 觀察 nvidia-smi：
   - 預期有 2 顆 GPU 被使用
   - 各佔約一半的模型大小

驗證標準：
   ✅ 2 顆 GPU 都在 Worker container 上被使用
   ✅ 模型推理正常
```

---

### 階段 4：獨立更新 — 只重啟 Worker

**目的**：驗證更新 vLLM / 模型時，Head 不需要重啟

```
步驟：
1. 先完成階段 2（模型正常運行中）

2. 停止 Worker container
   podman stop ray-worker

3. 觀察 Head：
   - Ray Serve 是否還在？
   - Dashboard 是否顯示 Worker 離線？

4. 啟動新版 Worker container（可以是新 image）
   podman run --name ray-worker-v2 \
     --device nvidia.com/gpu=all \
     --network host \
     image-b-v2 \
     ray start --address=<head_ip>:6379

5. 重新 deploy 或等待 Ray Serve 自動恢復

驗證標準：
   ✅ Head container 在 Worker 下線期間不 crash
   ✅ 新 Worker 加入後，模型自動或手動恢復
   ✅ 整個過程 Head container 沒有重啟
```

---

### 階段 5：Head Node 是否需要 vLLM

**目的**：確認 Head container 是否可以不裝 vLLM

```
步驟：
1. 準備一個 Head image：只有 Ray，不裝 vLLM
2. 嘗試 serve deploy config.yaml（使用 ray.serve.llm）
3. 觀察是否報錯

可能結果：
   A. 成功 → Head 不需要 vLLM ✅（最佳情況）
   B. 失敗（ImportError）→ Head 仍需要 vLLM ❌
      → 但仍可用不同 image，只是兩邊都要裝 vLLM
      → 維運彈性降低，但分容器的其他好處仍在
```

---

### 階段 6（選做）：方案 B — Multi-App Container

**目的**：測試 `image_uri` 方式是否可行

```
步驟：
1. 確認 Podman 已安裝在 Host
2. 準備 config.yaml 使用 image_uri：
   applications:
     - name: llm-service
       import_path: ray.serve.llm:build_openai_app
       runtime_env:
         image_uri: "treg.cathay-ins.com.tw/vllm-worker:v1"

3. 嘗試 serve deploy config.yaml
4. 觀察 Podman 是否自動啟動容器

注意：此為 Experimental 功能，可能有未預期問題
```

---

## 8. 結論

### 可行性判斷

| 問題 | 結論 | 信心度 |
|------|------|--------|
| A. 能不能分容器？ | ✅ **可以** — Ray Cluster 原生支援 | 高（文件明確支援） |
| B. 功能跟一整包一樣嗎？ | ✅ **應該一樣** — 跨節點 TP/PP 有文件支援 | 中高（需實測確認） |
| C. Worker 能跨多 GPU？ | ✅ **可以** — tensor_parallel_size 設定 | 高（文件明確支援） |
| D. 超大模型跨 Worker？ | ✅ **可以** — 跨節點自動 spill | 中高（需實測確認） |
| E. 更新 vLLM 只動 Worker？ | ✅ **可以** | 中（需實測階段 4） |
| F. 更新 Ray Serve 不動 Worker？ | ⚠️ **部分可以** — config 熱更新可以，Ray 版本升級不行 | 中 |

### 建議

1. **優先測試方案 A（Head + Worker 分容器）**：這是正式支援的做法，風險較低
2. **方案 B（Multi-App Container）可作為備案**：它更優雅但是 Experimental
3. **最關鍵的實測項目**：階段 4（獨立更新）和 階段 5（Head 是否需要 vLLM）
4. **Ray 版本升級仍需兩邊同步**：這是無法繞過的限制

---

## 資料來源彙整

| 文件 | URL |
|------|-----|
| vLLM Distributed Serving | https://docs.vllm.ai/en/v0.8.3/serving/distributed_serving.html |
| Ray Serve LLM Cross-node parallelism | https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html |
| Ray Serve Multi-App Container | https://docs.ray.io/en/latest/serve/advanced-guides/multi-app-container.html |
| Ray Serve Custom Docker Images | https://docs.ray.io/en/latest/serve/production-guide/docker.html |
| Ray Core Resources | https://docs.ray.io/en/latest/ray-core/scheduling/resources.html |
