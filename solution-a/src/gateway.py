"""
API Gateway - 統一的請求入口
負責路由請求到對應的vLLM容器
"""
import httpx
import logging
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import Optional
from autoscaler import AutoScaler

logger = logging.getLogger(__name__)

app = FastAPI(title="Simple AutoScaling vLLM Gateway")


class CompletionRequest(BaseModel):
    """推理請求"""
    model: str
    prompt: str
    max_tokens: int = 50
    temperature: float = 0.7


class CompletionResponse(BaseModel):
    """推理回應"""
    model: str
    text: str
    elapsed_ms: Optional[float] = None


class StatusResponse(BaseModel):
    """狀態回應"""
    autoscaler_running: bool
    models_registered: list[str]
    models_running: list[str]
    idle_timeout: int
    gpu_memory: Optional[dict] = None


class Gateway:
    """API Gateway"""
    
    def __init__(self, autoscaler: AutoScaler):
        self.autoscaler = autoscaler
        self.http_client = httpx.AsyncClient(timeout=300.0)  # CPU 推理需要更長超時
    
    async def generate(self, request: CompletionRequest) -> CompletionResponse:
        """
        處理推理請求
        
        Args:
            request: 推理請求
        
        Returns:
            推理回應
        """
        import time
        start_time = time.time()
        
        # 確保模型容器運行中
        logger.info(f"收到請求: model={request.model}, prompt={request.prompt[:50]}...")
        container = await self.autoscaler.ensure_running(request.model)
        
        if not container:
            raise HTTPException(
                status_code=503,
                detail=f"模型啟動失敗: {request.model}"
            )
        
        # 轉發請求到vLLM（使用 /v1/chat/completions 端點）
        try:
            url = f"{container.get_url()}/v1/chat/completions"
            payload = {
                "model": request.model,
                "messages": [{"role": "user", "content": request.prompt}],
                "max_tokens": request.max_tokens,
                "temperature": request.temperature,
            }
            
            logger.debug(f"轉發請求到: {url}")
            response = await self.http_client.post(url, json=payload)
            response.raise_for_status()
            
            result = response.json()
            text = result["choices"][0]["message"]["content"]
            
            elapsed_ms = (time.time() - start_time) * 1000
            logger.info(f"請求完成: {request.model} (耗時: {elapsed_ms:.0f}ms)")
            
            return CompletionResponse(
                model=request.model,
                text=text,
                elapsed_ms=elapsed_ms
            )
            
        except Exception as e:
            logger.error(f"請求失敗: {e}")
            raise HTTPException(
                status_code=500,
                detail=f"推理失敗: {str(e)}"
            )
    
    def get_status(self) -> StatusResponse:
        """取得系統狀態"""
        status = self.autoscaler.get_status()
        return StatusResponse(
            autoscaler_running=status["running"],
            models_registered=status["models_registered"],
            models_running=status["models_running"],
            idle_timeout=status["idle_timeout"],
            gpu_memory=status.get("gpu_memory"),
        )
    
    async def cleanup(self):
        """清理資源"""
        await self.http_client.aclose()
