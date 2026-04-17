"""
Docker容器管理器 - 負責啟動/停止vLLM容器
"""
import docker
import time
import logging
import subprocess
from typing import Optional

logger = logging.getLogger(__name__)


class VLLMContainer:
    """vLLM容器包裝類"""
    
    def __init__(self, model_name: str, container, port: int):
        self.model_name = model_name
        self.container = container
        self.port = port
        self.last_access_time = time.time()
        self.is_ready = False  # 標記容器是否已通過健康檢查，啟動期間不計算閒置時間
    
    def update_access_time(self):
        """更新最後存取時間"""
        self.last_access_time = time.time()
    
    def get_idle_seconds(self) -> float:
        """取得閒置時間（秒）"""
        return time.time() - self.last_access_time
    
    def get_url(self) -> str:
        """取得容器的URL"""
        return f"http://localhost:{self.port}"


class ContainerManager:
    """Docker容器管理器"""
    
    def __init__(self):
        self.client = docker.from_env()
        self.containers: dict[str, VLLMContainer] = {}
    
    def start_vllm(
        self, 
        model_name: str, 
        hf_model: str, 
        port: int,
        max_model_len: int = 512,
        mem_limit_mb: int = 0,
    ) -> VLLMContainer:
        """
        啟動vLLM容器
        
        Args:
            model_name: 模型名稱（用於標識）
            hf_model: HuggingFace模型路徑
            port: 映射到主機的連接埠
            max_model_len: 最大模型長度
            mem_limit_mb: 容器 RAM 上限（MB），0 表示不限制
        
        Returns:
            VLLMContainer實例
        """
        logger.info(f"啟動vLLM容器: {model_name} (連接埠: {port})")
        
        try:
            # 使用自己構建的 vLLM CPU 映像
            vllm_cpu_image = "vllm-cpu:latest"
            logger.info(f"使用 vLLM CPU 映像: {vllm_cpu_image}")
            logger.info(f"模型: {hf_model}")
            
            # 檢查映像是否存在（使用 docker images -q 檢查，避免 Docker SDK 與 containerd image store 的相容性問題）
            result = subprocess.run(
                ["docker", "images", "-q", vllm_cpu_image],
                capture_output=True, text=True
            )
            image_id = result.stdout.strip()
            if result.returncode != 0 or not image_id:
                logger.error(f"vLLM CPU 映像不存在，請先構建映像")
                logger.error(f"執行: cd vllm-cpu && docker build -t vllm-cpu:latest .")
                if result.stderr.strip():
                    logger.error(f"docker 錯誤: {result.stderr.strip()}")
                raise RuntimeError("vLLM CPU 映像不存在，請先構建")
            logger.info(f"vLLM CPU 映像已存在 (ID: {image_id[:12]})")
            
            # Docker mem_limit: 真實限制容器 RAM，模擬 GPU VRAM 限制
            mem_limit = f"{mem_limit_mb}m" if mem_limit_mb > 0 else None
            if mem_limit:
                logger.info(f"正在啟動 vLLM 容器，模型: {hf_model} (RAM限制: {mem_limit_mb}MB)")
            else:
                logger.info(f"正在啟動 vLLM 容器，模型: {hf_model} (無RAM限制)")
            
            container = self.client.containers.run(
                image=vllm_cpu_image,
                name=f"vllm-{model_name}-{int(time.time())}",
                command=[
                    "--model", hf_model,
                    "--served-model-name", model_name,
                    "--max-model-len", str(max_model_len),
                    "--host", "0.0.0.0",
                    "--port", "8000",
                ],
                detach=True,
                ports={"8000/tcp": port},
                environment={},
                volumes={
                    "vllm-hf-cache": {"bind": "/root/.cache/huggingface", "mode": "rw"},
                },
                mem_limit=mem_limit,
                remove=False,
            )
            
            vllm_container = VLLMContainer(model_name, container, port)
            self.containers[model_name] = vllm_container
            
            logger.info(f"容器已啟動: {container.id[:12]}, 名稱: {container.name}")
            return vllm_container
            
        except Exception as e:
            logger.error(f"啟動容器失敗: {type(e).__name__}: {e}")
            import traceback
            logger.error(f"詳細錯誤:\n{traceback.format_exc()}")
            raise
    
    def stop_vllm(self, model_name: str) -> bool:
        """
        停止vLLM容器
        
        Args:
            model_name: 模型名稱
        
        Returns:
            是否成功停止
        """
        if model_name not in self.containers:
            logger.warning(f"容器不存在: {model_name}")
            return False
        
        vllm_container = self.containers[model_name]
        logger.info(f"停止vLLM容器: {model_name}")
        
        try:
            vllm_container.container.stop(timeout=10)
            del self.containers[model_name]
            logger.info(f"容器已停止: {model_name}")
            return True
        except Exception as e:
            logger.error(f"停止容器失敗: {e}")
            return False
    
    def get_container(self, model_name: str) -> Optional[VLLMContainer]:
        """取得容器實例"""
        return self.containers.get(model_name)
    
    def is_running(self, model_name: str) -> bool:
        """檢查容器是否運行中"""
        if model_name not in self.containers:
            return False
        
        try:
            container = self.containers[model_name].container
            container.reload()
            return container.status == "running"
        except:
            return False
    
    def list_running(self) -> list[str]:
        """列出所有運行中的容器"""
        return list(self.containers.keys())
    
    def get_container_stats(self, model_name: str) -> dict:
        """讀取容器的真實資源使用情況"""
        if model_name not in self.containers:
            return {}
        
        try:
            container = self.containers[model_name].container
            container.reload()
            if container.status != "running":
                return {}
            
            stats = container.stats(stream=False)
            memory_stats = stats.get("memory_stats", {})
            memory_usage_bytes = memory_stats.get("usage", 0)
            memory_limit_bytes = memory_stats.get("limit", 0)
            
            return {
                "memory_usage_mb": round(memory_usage_bytes / (1024 * 1024), 1),
                "memory_limit_mb": round(memory_limit_bytes / (1024 * 1024), 1),
                "memory_percent": round(
                    memory_usage_bytes / memory_limit_bytes * 100, 1
                ) if memory_limit_bytes > 0 else 0,
            }
        except Exception as e:
            logger.debug(f"讀取容器統計失敗: {model_name} - {e}")
            return {}
    
    def cleanup_all(self):
        """清理所有容器"""
        logger.info("清理所有vLLM容器")
        for model_name in list(self.containers.keys()):
            self.stop_vllm(model_name)
