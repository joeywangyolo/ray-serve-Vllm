# vLLM CPU 映像构建指南

## 📋 说明

这是基于官方 vLLM Dockerfile.cpu 的简化版本，用于在没有 GPU 的环境下运行 vLLM。

参考：https://github.com/vllm-project/vllm/blob/main/docker/Dockerfile.cpu

---

## 🔨 构建步骤

### 1. 构建 Docker 映像

```powershell
cd c:\Users\wits\Desktop\vllm-gpu-memory-scheduler-poc\solution-a\vllm-cpu
docker build -t vllm-cpu:latest .
```

**预期时间**：10-20 分钟（首次构建）

**预期输出**：
```
Successfully built ...
Successfully tagged vllm-cpu:latest
```

---

## ⚠️ 重要说明

### 系统要求
- **RAM**：至少 8GB（推荐 16GB）
- **磁盘空间**：至少 10GB
- **CPU**：支持 AVX2 指令集

### 已知限制
1. **启动较慢**：CPU 模式下模型载入需要 2-5 分钟
2. **推理速度慢**：CPU 推理速度远慢于 GPU（约 1-10 tokens/s）
3. **资源占用高**：每个模型实例约占用 2-4GB RAM

---

## 🧪 测试映像

构建完成后，可以单独测试映像：

```powershell
# 启动测试容器
docker run -d -p 8001:8000 \
  vllm-cpu:latest \
  --model TinyLlama/TinyLlama-1.1B-Chat-v1.0 \
  --max-model-len 512

# 等待 2-5 分钟让模型载入

# 测试健康检查
curl http://localhost:8001/health

# 测试推理
curl -X POST http://localhost:8001/v1/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "TinyLlama/TinyLlama-1.1B-Chat-v1.0",
    "prompt": "Hello",
    "max_tokens": 10
  }'
```

---

## 🔧 故障排查

### 问题 1：构建失败

**错误**：`Failed to install vllm`

**解决**：
```powershell
# 使用更多内存构建
docker build --memory=8g -t vllm-cpu:latest .
```

### 问题 2：容器启动后立即停止

**排查**：
```powershell
docker logs <container_id>
```

**常见原因**：
- RAM 不足
- 模型下载失败（网络问题）
- CPU 不支持 AVX2

### 问题 3：健康检查超时

**原因**：模型载入需要时间

**解决**：
- 增加 `startup_timeout` 配置（修改 `config/models.yaml`）
- 使用更小的模型（如 gpt2）

---

## 📊 性能参考

| 模型 | 启动时间 | 推理速度 | RAM 占用 |
|-----|---------|---------|---------|
| TinyLlama-1.1B | 2-3 分钟 | 2-5 tokens/s | ~2GB |
| Qwen2-0.5B | 1-2 分钟 | 3-8 tokens/s | ~1.5GB |
| GPT-2 | 30-60 秒 | 5-10 tokens/s | ~1GB |

---

## 🚀 与 Gateway 集成

构建完成后，直接启动 Gateway 即可：

```powershell
cd ..\src
python main.py
```

Gateway 会自动使用 `vllm-cpu:latest` 映像启动容器。
