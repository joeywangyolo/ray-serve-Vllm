# vLLM CPU 版本 - 從源碼構建
# 參考: https://github.com/vllm-project/vllm/blob/main/docker/Dockerfile.cpu
#
# 為什麼不能用 pip install vllm？
# - PyPI 上的 vllm 套件是 GPU 版本，會下載 2GB+ CUDA 套件
# - CPU 版本必須從源碼構建，設定 VLLM_TARGET_DEVICE=cpu

FROM python:3.12-slim

WORKDIR /app

# 安裝構建和運行時系統依賴
RUN apt-get update && apt-get install -y --no-install-recommends \
    git gcc g++ cmake ccache libnuma-dev ninja-build \
    && rm -rf /var/lib/apt/lists/*

# 強制使用 CPU PyTorch 索引（避免下載 CUDA 套件）
ENV PIP_EXTRA_INDEX_URL=https://download.pytorch.org/whl/cpu

# 第 1 步：安裝 PyTorch CPU 版本（~200MB，而非 GPU 版本的 ~2GB）
RUN pip install --no-cache-dir \
    torch torchvision torchaudio \
    --index-url https://download.pytorch.org/whl/cpu

# 第 2 步：安裝 Python 構建工具
RUN pip install --no-cache-dir \
    setuptools wheel ninja packaging build

# 第 3 步：淺克隆 vLLM 源碼（只取最新版本，節省空間）
RUN git clone --depth 1 https://github.com/vllm-project/vllm.git /tmp/vllm

# 第 4 步：安裝 vLLM 的運行時依賴（分步安裝，避免超時）
RUN cd /tmp/vllm && \
    pip install --no-cache-dir -r requirements/common.txt || true

RUN cd /tmp/vllm && \
    if [ -f requirements/cpu.txt ]; then \
        pip install --no-cache-dir -r requirements/cpu.txt; \
    fi || true

# 第 5 步：安裝 vLLM 的構建依賴
RUN cd /tmp/vllm && \
    if [ -f requirements/cpu-build.txt ]; then \
        pip install --no-cache-dir -r requirements/cpu-build.txt; \
    elif [ -f requirements/build.txt ]; then \
        pip install --no-cache-dir -r requirements/build.txt; \
    fi || true

# 第 6 步：從源碼構建 vLLM CPU wheel
# MAX_JOBS=2 限制並行編譯數，減少記憶體使用，避免 Docker 崩潰
ENV VLLM_TARGET_DEVICE=cpu
ENV MAX_JOBS=2
RUN cd /tmp/vllm && \
    python3 setup.py bdist_wheel --dist-dir=dist

# 第 7 步：安裝構建好的 wheel
RUN pip install --no-cache-dir /tmp/vllm/dist/*.whl

# 清理構建文件
RUN rm -rf /tmp/vllm /root/.cache

EXPOSE 8000

ENTRYPOINT ["vllm", "serve"]
