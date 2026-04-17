# Solution A 完整測試指南

## 🎯 測試目標

這個測試將驗證以下核心功能：
1. **按需啟動**：模型容器只在收到請求時才啟動
2. **自動停止**：閒置超過設定時間後自動停止容器
3. **資源釋放**：停止容器後 CPU/RAM 資源被釋放
4. **多模型管理**：可以管理多個模型的生命週期
5. **健康檢查**：確保容器就緒後才轉發請求

---

## 📋 測試前準備

### 1. 確認環境

**⚠️ 重要：先啟動 Docker Desktop**

在開始測試前，請確保：
1. Docker Desktop 已安裝
2. Docker Desktop 正在運行（系統托盤有鯨魚圖標）
3. 等待 Docker 完全啟動（圖標不再旋轉）

```powershell
# 檢查 Docker 是否運行
docker ps

# 檢查 Python 版本
python --version  # 應該是 3.10+

# 確認依賴已安裝
pip list | findstr "docker fastapi"
```

### 2. 啟動 Gateway

```powershell
# 在 solution-a/src 目錄下
cd c:\Users\wits\Desktop\vllm-gpu-memory-scheduler-poc\solution-a\src
python main.py
```

**預期輸出**：
```
============================================================
啟動 Solution A - 自製 AutoScaling Gateway
============================================================
✅ 應用啟動完成
📋 已註冊模型: ['tinyllama', 'qwen']
⏱️  閒置超時: 300秒
🔍 健康檢查間隔: 10秒
INFO:     Uvicorn running on http://0.0.0.0:8000
```

---

## 🧪 測試場景 1：冷啟動（Cold Start）

### 目的
驗證按需啟動機制，測量首次請求的延遲。

### 步驟

#### 1.1 確認初始狀態（無容器）

```powershell
# 新開一個 PowerShell 終端
docker ps
```

**預期結果**：沒有任何 vLLM 容器運行

#### 1.2 發送第一個推理請求

```powershell
# 使用 curl 或 Invoke-WebRequest
curl -X POST http://localhost:8000/v1/completions `
  -H "Content-Type: application/json" `
  -d '{
    "model": "tinyllama",
    "prompt": "Hello, how are you?",
    "max_tokens": 50
  }'
```

**或使用 PowerShell 原生命令**：
```powershell
$body = @{
    model = "tinyllama"
    prompt = "Hello, how are you?"
    max_tokens = 50
} | ConvertTo-Json

Invoke-RestMethod -Uri "http://localhost:8000/v1/completions" `
  -Method POST `
  -ContentType "application/json" `
  -Body $body
```

#### 1.3 觀察啟動過程

**Gateway 日誌應該顯示**：
```
收到請求: model=tinyllama, prompt=Hello, how are you?...
啟動模型容器: tinyllama
等待容器就緒: tinyllama
容器已就緒: tinyllama (耗時: XX秒)
```

**同時在另一個終端監控**：
```powershell
# 終端 2：查看容器
docker ps

# 終端 3：查看資源使用
docker stats
```

#### 1.4 記錄數據

| 指標 | 數值 | 說明 |
|-----|------|------|
| **冷啟動時間** | ___ 秒 | 從請求到容器就緒 |
| **首次推理時間** | ___ 秒 | 完整請求響應時間 |
| **容器 RAM 使用** | ___ MB | docker stats 中的 MEM USAGE |
| **容器 CPU 使用** | ___ % | docker stats 中的 CPU % |

### 預期結果

✅ **成功標準**：
- 容器自動啟動
- 請求成功返回生成文本
- 冷啟動時間：30-120 秒（首次需下載模型）
- 後續冷啟動：20-60 秒

❌ **失敗情況**：
- 超時錯誤（超過 120 秒）
- 容器啟動失敗
- 返回錯誤響應

---

## 🧪 測試場景 2：熱請求（Warm Request）

### 目的
驗證容器運行時的推理性能。

### 步驟

#### 2.1 連續發送多個請求

```powershell
# 請求 1
curl -X POST http://localhost:8000/v1/completions `
  -H "Content-Type: application/json" `
  -d '{"model": "tinyllama", "prompt": "What is AI?", "max_tokens": 30}'

# 等待 5 秒

# 請求 2
curl -X POST http://localhost:8000/v1/completions `
  -H "Content-Type: application/json" `
  -d '{"model": "tinyllama", "prompt": "Explain machine learning", "max_tokens": 30}'
```

#### 2.2 記錄數據

| 請求編號 | 響應時間 | 容器狀態 |
|---------|---------|---------|
| 1 | ___ 秒 | 已運行 |
| 2 | ___ 秒 | 已運行 |
| 3 | ___ 秒 | 已運行 |

### 預期結果

✅ **成功標準**：
- 響應時間：1-10 秒（取決於 CPU 性能）
- 容器持續運行，不會重啟
- 每次請求後 `last_access_time` 更新

---

## 🧪 測試場景 3：閒置超時（Idle Timeout）

### 目的
驗證自動停止機制和資源釋放。

### 步驟

#### 3.1 發送請求後等待

```powershell
# 1. 發送一個請求
curl -X POST http://localhost:8000/v1/completions `
  -H "Content-Type: application/json" `
  -d '{"model": "tinyllama", "prompt": "Test", "max_tokens": 10}'

# 2. 記錄當前時間
# 當前時間：___________

# 3. 不再發送任何請求，等待 5 分鐘
```

#### 3.2 監控容器狀態

```powershell
# 每 30 秒檢查一次
docker ps

# 或使用 watch（需要安裝 Git Bash）
watch -n 30 docker ps
```

#### 3.3 查看 Gateway 狀態

```powershell
# 查看運行中的模型
curl http://localhost:8000/status
```

**預期響應**：
```json
{
  "status": "running",
  "models_running": ["tinyllama"],  // 5分鐘內
  "models_available": ["tinyllama", "qwen"]
}
```

#### 3.4 記錄停止時間

| 時間點 | 容器狀態 | 說明 |
|-------|---------|------|
| T+0 分鐘 | 運行中 | 剛發送請求 |
| T+2 分鐘 | 運行中 | 仍在閒置超時內 |
| T+4 分鐘 | 運行中 | 即將超時 |
| T+5 分鐘 | **已停止** | 超過 300 秒閒置 |

### 預期結果

✅ **成功標準**：
- 閒置 5 分鐘後容器自動停止
- `docker ps` 不再顯示該容器
- Gateway 日誌顯示：`停止閒置容器: tinyllama (閒置時間: 300秒)`
- RAM 使用量下降（可用 `docker stats` 確認）

❌ **失敗情況**：
- 容器未停止（檢查 AutoScaler 循環是否運行）
- 提前停止（檢查 `idle_timeout_seconds` 配置）

---

## 🧪 測試場景 4：多模型切換

### 目的
驗證多個模型的生命週期管理。

### 步驟

#### 4.1 啟動第一個模型

```powershell
curl -X POST http://localhost:8000/v1/completions `
  -H "Content-Type: application/json" `
  -d '{"model": "tinyllama", "prompt": "Hello", "max_tokens": 10}'
```

#### 4.2 啟動第二個模型

```powershell
curl -X POST http://localhost:8000/v1/completions `
  -H "Content-Type: application/json" `
  -d '{"model": "qwen", "prompt": "你好", "max_tokens": 10}'
```

#### 4.3 檢查同時運行

```powershell
docker ps
# 應該看到兩個容器：vllm-tinyllama-xxx 和 vllm-qwen-xxx

curl http://localhost:8000/status
# 應該顯示：{"models_running": ["tinyllama", "qwen"]}
```

#### 4.4 記錄資源使用

```powershell
docker stats --no-stream
```

| 容器 | CPU % | RAM 使用 |
|-----|-------|---------|
| vllm-tinyllama | ___ % | ___ MB |
| vllm-qwen | ___ % | ___ MB |
| **總計** | ___ % | ___ MB |

### 預期結果

✅ **成功標準**：
- 兩個容器可以同時運行
- 各自獨立管理生命週期
- 總資源使用 = 兩個容器之和

---

## 🧪 測試場景 5：資源監控

### 目的
觀察容器啟動/停止時的資源變化。

### 步驟

#### 5.1 記錄基準資源使用

```powershell
# 無容器運行時
docker stats --no-stream
# 或使用 Windows 任務管理器查看 Docker Desktop 的資源使用
```

**基準數據**：
- Docker Desktop RAM：___ MB
- Docker Desktop CPU：___ %

#### 5.2 啟動容器後測量

```powershell
# 發送請求啟動容器
curl -X POST http://localhost:8000/v1/completions `
  -H "Content-Type: application/json" `
  -d '{"model": "tinyllama", "prompt": "Test", "max_tokens": 10}'

# 等待容器就緒後測量
docker stats --no-stream
```

**運行時數據**：
- vLLM 容器 RAM：___ MB
- vLLM 容器 CPU：___ %
- 增量：RAM +___ MB, CPU +___ %

#### 5.3 停止容器後測量

```powershell
# 等待 5 分鐘自動停止，或手動停止
docker stop $(docker ps -q --filter "name=vllm-tinyllama")

# 測量資源
docker stats --no-stream
```

**停止後數據**：
- Docker Desktop RAM：___ MB（應接近基準）
- 釋放的 RAM：___ MB

### 預期結果

✅ **資源釋放驗證**：
- 停止容器後 RAM 使用量明顯下降
- CPU 使用率降為 0%
- 證明資源確實被釋放

---

## 🧪 測試場景 6：錯誤處理

### 目的
驗證異常情況的處理。

### 步驟

#### 6.1 請求不存在的模型

```powershell
curl -X POST http://localhost:8000/v1/completions `
  -H "Content-Type: application/json" `
  -d '{"model": "nonexistent", "prompt": "Test", "max_tokens": 10}'
```

**預期響應**：
```json
{
  "detail": "模型未註冊或啟動失敗: nonexistent"
}
```

#### 6.2 容器啟動超時

修改配置文件 `config/models.yaml`：
```yaml
autoscaling:
  startup_timeout: 5  # 改為 5 秒（故意設太短）
```

重啟 Gateway 並發送請求，觀察超時處理。

#### 6.3 Docker 服務停止

```powershell
# 停止 Docker Desktop
# 然後發送請求
curl -X POST http://localhost:8000/v1/completions `
  -H "Content-Type: application/json" `
  -d '{"model": "tinyllama", "prompt": "Test", "max_tokens": 10}'
```

**預期**：返回錯誤信息，不會崩潰。

---

## 📊 測試數據收集表

### 性能指標

| 指標 | 目標值 | 實測值 | 通過 |
|-----|-------|-------|------|
| 冷啟動時間（首次） | < 120s | ___ s | ☐ |
| 冷啟動時間（後續） | < 60s | ___ s | ☐ |
| 熱請求響應時間 | < 10s | ___ s | ☐ |
| 閒置超時準確性 | 300s ± 10s | ___ s | ☐ |
| 資源釋放率 | > 90% | ___ % | ☐ |

### 功能驗證

| 功能 | 預期行為 | 實際行為 | 通過 |
|-----|---------|---------|------|
| 按需啟動 | 收到請求才啟動 | ___ | ☐ |
| 自動停止 | 閒置 5 分鐘停止 | ___ | ☐ |
| 多模型管理 | 可同時運行多個 | ___ | ☐ |
| 健康檢查 | 就緒後才轉發 | ___ | ☐ |
| 錯誤處理 | 優雅降級 | ___ | ☐ |

---

## 🎓 這個測試模擬了什麼？

### 1. 生產環境的資源動態分配

```
模擬場景：
- 白天高峰：多個模型被頻繁調用 → 容器保持運行
- 夜間低谷：無請求 → 容器自動停止，釋放 GPU/RAM
- 突發請求：新模型被調用 → 自動啟動容器
```

**對應真實場景**：
- 企業內部 LLM 服務，不同部門使用不同模型
- 模型使用有明顯的時間規律
- 需要節省 GPU 資源成本

### 2. vLLM 的資源佔用行為

```
模擬內容：
- vLLM 啟動時預分配記憶體（真實：GPU VRAM，測試：RAM）
- 進程停止才釋放資源（真實：CUDA 行為，測試：Docker 行為）
- 無法動態調整單個進程的資源上限
```

**驗證的核心假設**：
- ✅ 通過停止進程可以釋放資源
- ✅ 按需啟動可以避免資源浪費
- ❌ 無法限制單個 vLLM 進程的資源使用（這是設計限制）

### 3. 自製 AutoScaling 的可行性

```
驗證問題：
- 手動實現調度器的複雜度如何？
- 需要多少代碼量？（~500 行）
- 需要處理哪些邊界情況？
- 監控和除錯的難度？
```

**為對比 Ray Serve 做準備**：
- Solution A：手動實現所有邏輯
- Solution B（Ray Serve）：使用內建 AutoScaling
- 對比開發成本、維護成本、功能完整性

### 4. 控制平面 vs 數據平面

```
控制平面（測試重點）：
✅ 決策邏輯：何時啟動/停止容器
✅ 路由邏輯：請求轉發到正確的容器
✅ 監控邏輯：健康檢查、閒置檢測

數據平面（不是測試重點）：
❌ 實際 GPU 性能
❌ 真實推理速度
❌ 模型準確度
```

**POC 的價值**：
- 驗證控制邏輯是否可行
- 不需要真實 GPU 也能測試
- 可以快速迭代設計

---

## 🎯 從測試中獲得的有效數據

### 1. 量化指標

| 數據類型 | 用途 |
|---------|------|
| **冷啟動時間** | 評估用戶體驗影響 |
| **資源使用量** | 計算成本節省 |
| **閒置檢測準確性** | 驗證算法正確性 |
| **併發處理能力** | 評估系統容量 |

### 2. 定性發現

- **開發複雜度**：實現自製調度器需要多少工作量
- **除錯難度**：出問題時如何定位
- **擴展性**：添加新功能的難度
- **穩定性**：邊界情況的處理

### 3. 對比基準

為 Solution B（Ray Serve）提供對比基準：

| 對比維度 | Solution A（自製） | Solution B（Ray Serve） |
|---------|-------------------|------------------------|
| 開發時間 | ___ 小時 | ___ 小時 |
| 代碼行數 | ~500 行 | ~100 行 |
| 功能完整性 | 基本功能 | 內建監控/日誌 |
| 學習曲線 | 低（純 Python） | 中（需學 Ray） |

---

## 🚀 快速測試腳本

如果想自動化測試，可以使用這個腳本：

```powershell
# test_solution_a.ps1

Write-Host "=== Solution A 自動化測試 ===" -ForegroundColor Green

# 測試 1：冷啟動
Write-Host "`n[測試 1] 冷啟動測試..." -ForegroundColor Yellow
$start = Get-Date
$response = Invoke-RestMethod -Uri "http://localhost:8000/v1/completions" `
  -Method POST -ContentType "application/json" `
  -Body '{"model":"tinyllama","prompt":"Hello","max_tokens":10}'
$duration = (Get-Date) - $start
Write-Host "✅ 冷啟動時間: $($duration.TotalSeconds) 秒" -ForegroundColor Green

# 測試 2：熱請求
Write-Host "`n[測試 2] 熱請求測試..." -ForegroundColor Yellow
$start = Get-Date
$response = Invoke-RestMethod -Uri "http://localhost:8000/v1/completions" `
  -Method POST -ContentType "application/json" `
  -Body '{"model":"tinyllama","prompt":"Test","max_tokens":10}'
$duration = (Get-Date) - $start
Write-Host "✅ 熱請求時間: $($duration.TotalSeconds) 秒" -ForegroundColor Green

# 測試 3：狀態檢查
Write-Host "`n[測試 3] 狀態檢查..." -ForegroundColor Yellow
$status = Invoke-RestMethod -Uri "http://localhost:8000/status"
Write-Host "✅ 運行中的模型: $($status.models_running -join ', ')" -ForegroundColor Green

# 測試 4：容器檢查
Write-Host "`n[測試 4] Docker 容器檢查..." -ForegroundColor Yellow
docker ps --filter "name=vllm" --format "table {{.Names}}\t{{.Status}}"

Write-Host "`n=== 測試完成 ===" -ForegroundColor Green
```

保存為 `test_solution_a.ps1`，然後執行：
```powershell
.\test_solution_a.ps1
```

---

## 📝 測試報告模板

測試完成後，可以用這個模板整理結果：

```markdown
# Solution A 測試報告

## 測試環境
- 作業系統：Windows 11
- Python 版本：3.13
- Docker 版本：___
- CPU：___
- RAM：___

## 測試結果

### 功能測試
- [x] 按需啟動
- [x] 自動停止
- [x] 多模型管理
- [x] 健康檢查
- [x] 錯誤處理

### 性能數據
- 冷啟動時間：___ 秒
- 熱請求時間：___ 秒
- 資源使用：___ MB RAM
- 資源釋放率：___ %

### 發現的問題
1. ___
2. ___

### 結論
___
```

---

## ✅ 測試完成檢查清單

- [ ] Gateway 成功啟動
- [ ] 冷啟動測試完成
- [ ] 熱請求測試完成
- [ ] 閒置超時測試完成
- [ ] 多模型測試完成
- [ ] 資源監控數據收集
- [ ] 錯誤處理測試
- [ ] 測試數據已記錄
- [ ] 準備好對比 Solution B

---

## 🔗 相關文檔

- `README.md` - 項目概述
- `ARCHITECTURE.md` - 架構詳解
- `tests/test_autoscaling.py` - 自動化測試腳本（可選）

---

**祝測試順利！有問題隨時詢問。** 🚀
