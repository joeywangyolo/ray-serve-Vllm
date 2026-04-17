# Ray Serve + vLLM 分容器架構 POC 簡報
# 複製每頁內容到 Google Slides 對應模板中

========================================================================
# 第 0 頁（標題投影片）
# 模板：標題投影片
========================================================================

標題：Ray Serve + vLLM 分容器架構 POC
副標題：可行性驗證報告

報告人：Joey
日期：2026-03-27


========================================================================
# 第 1 頁 — 遇到什麼問題
# 模板：標題與內文
========================================================================

標題：問題背景

內文：

評估中的架構 — Ray Serve + vLLM 全包在同一個容器

  ┌──── Container A ───────────────┐   ┌──── Container B ───────────────┐
  │ Ray Serve（調度層）             │   │ Ray Serve（調度層）             │
  │ vLLM（推理引擎）                │   │ vLLM（推理引擎）                │
  │ 模型 A / GPU 0 / Port 8001     │   │ 模型 B / GPU 1 / Port 8002      │ 
  └────────────────────────────────┘   └────────────────────────────────┘

痛點：
  - 更新 vLLM → 整個容器（含 Ray Serve）都要重建、重啟
  - 每個容器各自一套 Ray，無法統一調度
  - 無法跨容器 Autoscaling
  - Ray Serve 和 vLLM 版本綁在同一個 image，無法獨立更新

核心問題：
  是否可將 Ray Serve（調度層）與 vLLM（推理引擎）拆分為不同容器，
  讓兩者可以獨立更新、統一調度？


========================================================================
# 第 2 頁 — 預計使用什麼技術
# 模板：標題與兩欄（左文字、右放截圖）
========================================================================

標題：技術方案 — Ray Cluster 分容器架構

左欄（文字）：

使用技術：Ray Cluster + Ray Serve

  - Ray 是分散式運算框架，天然支援多容器架構
  - Head Node：負責調度、路由、Autoscaling（不需 GPU）
  - Worker Node：負責模型推理（需 GPU）
  - 兩者透過網路組成叢集

官方文件佐證：

  vLLM 官方：
  "Then you get a ray cluster of containers."
  📄 https://docs.vllm.ai/en/v0.8.3/serving/distributed_serving.html

  Ray Serve 官方：
  "If workers can't fit on a single node, they automatically
   spill to other nodes."
  📄 https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html

右欄（放截圖）：

  【截圖建議】
  1. vLLM 官方文件中 "run_cluster.sh" 的多容器示範頁面截圖
     URL: https://docs.vllm.ai/en/v0.8.3/serving/distributed_serving.html
  2. Ray Serve Cross-node Parallelism 頁面截圖
     URL: https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html


========================================================================
# 第 3 頁 — 使用後預計達到的效果
# 模板：標題與內文
========================================================================

標題：目標架構 — Ray Serve + Worker 分容器

內文：

目標架構圖：

  ┌── Head Container ────────┐       ┌── Worker Container ────────┐
  │                          │       │                            │
  │  Ray Serve（調度層）      │       │  vLLM（推理引擎）           │
  │  - 統一路由 & 負載均衡    │◄─────►│  - 模型推理 & GPU 運算      │
  │  - Autoscaling           │ 網路   │  - 可獨立更新 image        │
  │  - 不需要 GPU            │       │  - 需要 GPU                │
  │                          │       │                            │
  └──────────────────────────┘       └────────────────────────────┘

預計達到的效果：

  | 更新項目           | 需要動誰？         | 說明               |
  |-------------------|-------------------|-------------------|
  | 新增/移除模型       | Head（改 config）  | serve deploy 熱更新 |
  | vLLM 版本升級      | Worker 重建 image  | Head 不用動        |
  | Ray Serve 調參     | Head（改 config）  | Worker 不用動      |
  | Autoscaling       | 自動               | Ray Serve 管理     |
  | GPU 自動分配       | 自動               | 不用手動設 CUDA     |

  ⚠️ 限制：Ray 版本升級時 Head 和 Worker 都要動（版本必須一致）


========================================================================
# 第 4 頁 — 預計怎麼測試
# 模板：標題與內文
========================================================================

標題：POC 測試計畫

內文：

測試環境：
  - 主機 SVA333 / RHEL 8.10 / 4x H100 NVL GPU
  - 測試僅使用 GPU 3（不影響現有服務）
  - 容器化：Podman / 離線安裝 Ray Serve

測試流程：

  Phase 1：基線測試（單一容器）
  ┌────────────────────────────────┐
  │ Ray Serve + vLLM + opt-125m   │  → 確認基本功能正常
  │ GPU 3                          │
  └────────────────────────────────┘

  Phase 2：分容器測試
  ┌── Head ──────┐    ┌── Worker ─────┐
  │ Ray Serve    │◄──►│ vLLM + GPU 3  │  → 確認分開後功能一致
  │ 無 GPU       │    │               │
  └──────────────┘    └───────────────┘

  Phase 3：獨立更新測試
  t0: Head + Worker 正常運行
  t1: 關掉 Worker → 確認 Head 不 crash
  t2: 啟動新 Worker → 確認服務恢復      → 驗證獨立更新可行

驗證標準：
  ✅ 推理請求正常回應
  ✅ 分容器功能與一整包一致
  ✅ Worker 下線 → Head 存活 → 新 Worker 加入 → 服務恢復
  ✅ 全程 Head 不需要重啟
  ✅ 現有服務（GPU 0/1/2）不受影響


========================================================================
# 第 5 頁 — 測試結果 & 效果驗證
# 模板：標題與內文（⏳ 待測試完成後填入）
========================================================================

標題：測試結果與效果驗證

內文：

  測試日期：2026-03-31 ~ 2026-04-01
  測試環境：SVA333 / GPU 3（H100 NVL 95GB）/ Podman / Ray 2.48.0

  | 測試項目                          | 結果 | 備註                              |
  |----------------------------------|------|----------------------------------|
  | Phase 1：Ray Serve Echo 測試      | ✅   | 單容器內 Ray + HTTP proxy 正常     |
  | Phase 2：Head + Worker Cluster    | ✅   | 2 nodes, 1 GPU，ray status 正常   |
  | Phase 2：serve deploy 模型部署     | ✅   | opt-125m via ray.serve.llm API    |
  | Phase 2：/v1/completions 推理     | ✅   | Head 接收請求 → Worker GPU 推理    |
  | Phase 3：Worker 下線 Head 存活     | ✅   | Head 不 crash，可繼續操作          |
  | Phase 3：新 Worker 加入服務恢復    | ✅   | Worker 自動加入 Cluster，推理恢復  |
  | Phase 3：Head 全程不重啟          | ✅   | 整個過程 Head 零中斷               |
  | GPU 隔離：僅使用 GPU 3            | ✅   | GPU 0,1,2 全程未受影響            |
  | Phase 5：3 Nodes 動態擴展         | ⏳   | 加入無 GPU Worker，驗證水平擴展    |
  | Phase 6：GPU 釋放驗證             | ✅   | serve shutdown → 86GB→4MB，6 秒內釋放 |

  截圖說明（建議排版 2x2）：
  左上：ray status 顯示 2 nodes / 1 GPU（Cluster 建立成功）
  右上：nvidia-smi GPU 3 = 86802 MiB（模型載入佔用 GPU）
  左下：curl /v1/completions 推理成功 + serve shutdown 指令
  右下：nvidia-smi GPU 3 = 4 MiB（serve shutdown 後 GPU 釋放）

  踩到的坑 & 解法：
  - podman 容器內 Ray Worker crash → 需加 --pids-limit=-1（pthread 限制）
  - serve deploy 缺 pyarrow → 離線安裝 pyarrow wheel
  - opt-125m 無 chat template → 改用 /v1/completions 端點
  - vLLM 預設 gpu_memory_utilization=0.9 → 佔滿 GPU 90% 為 KV Cache

  結論：
  Ray Serve + vLLM 分容器架構可行。Head 與 Worker 可獨立部署、獨立更新，
  Worker 下線不影響 Head，新 Worker 上線後服務自動恢復。
  
  建議：
  1. 正式環境採用此架構，Head 和 Worker 分離部署
  2. 使用 serve deploy config.yaml 管理模型，支援熱更新
  3. Worker image 更新只需重建 Worker，Head 不用動
  4. 搭配 min_replicas: 0 可實現模型按需載入、閒置釋放 GPU


========================================================================
# 參考文件（可放在最後一頁或附錄）
# 模板：單欄文字
========================================================================

標題：參考文件

  1. vLLM Distributed Serving
     https://docs.vllm.ai/en/v0.8.3/serving/distributed_serving.html

  2. Ray Serve LLM Cross-node Parallelism
     https://docs.ray.io/en/latest/serve/llm/user-guides/cross-node-parallelism.html

  3. Ray Serve Multi-App Container
     https://docs.ray.io/en/latest/serve/advanced-guides/multi-app-container.html

  4. Ray Serve LLM Quickstart
     https://docs.ray.io/en/latest/serve/llm/quick-start.html

  5. ray.serve.llm.LLMConfig API
     https://docs.ray.io/en/latest/serve/api/doc/ray.serve.llm.LLMConfig.html
