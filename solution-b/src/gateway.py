"""
VLLMGateway - Ray Serve Ingress Deployment (FastAPI)
統一的 HTTP 入口，路由請求到 VLLMModelManager

對應 Solution A 的:
- main.py（FastAPI 應用 + 路由定義）
- gateway.py（請求轉發邏輯）

關鍵差異: 不再用 httpx 轉發 HTTP 請求到 Docker 容器，
而是透過 Ray DeploymentHandle 直接呼叫 VLLMModelManager
"""
import logging
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import Optional
from ray import serve

logger = logging.getLogger("ray.serve")

app = FastAPI(title="Solution B - Ray Serve vLLM Gateway", version="1.0.0")


class CompletionRequest(BaseModel):
    """推理請求（格式與 Solution A 相同）"""
    model: str
    prompt: str
    max_tokens: int = 50
    temperature: float = 0.7


class CompletionResponse(BaseModel):
    """推理回應（格式與 Solution A 相同）"""
    model: str
    text: str
    elapsed_ms: Optional[float] = None


@serve.deployment(
    max_ongoing_requests=10,
)
@serve.ingress(app)
class VLLMGateway:
    """
    API Gateway - Ray Serve Ingress

    Solution A 的請求流程:
      HTTP 請求 → FastAPI → Gateway → httpx.post() → Docker 容器內的 vLLM

    Solution B 的請求流程:
      HTTP 請求 → Ray Serve HTTP Proxy → VLLMGateway → DeploymentHandle → VLLMModelManager
    """

    def __init__(self, model_manager_handle):
        # Ray Serve 自動將綁定的 deployment 轉為 DeploymentHandle
        self.manager = model_manager_handle
        logger.info("VLLMGateway 初始化完成")

    @app.get("/")
    async def root(self):
        """根路徑"""
        return {
            "message": "Solution B - Ray Serve vLLM Gateway",
            "version": "1.0.0",
            "docs": "/docs",
        }

    @app.post("/v1/completions")
    async def create_completion(self, request: CompletionRequest):
        """
        推理請求

        對應 Solution A: gateway.py → generate()
        差異: 不用 httpx 發 HTTP 請求，而是透過 Ray handle 直接呼叫
        """
        logger.info(f"收到請求: model={request.model}, prompt={request.prompt[:50]}...")
        try:
            # 透過 DeploymentHandle 呼叫 VLLMModelManager.generate()
            # .remote() 是 Ray 的非同步呼叫方式
            result = await self.manager.generate.remote(
                model_name=request.model,
                prompt=request.prompt,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
            )
            return CompletionResponse(**result)
        except Exception as e:
            logger.error(f"推理失敗: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @app.get("/status")
    async def get_status(self):
        """
        系統狀態

        對應 Solution A: main.py → /status
        """
        return await self.manager.get_status.remote()
