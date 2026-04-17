"""
健康檢查器 - 檢查vLLM容器是否就緒
"""
import httpx
import asyncio
import logging
from typing import Optional

logger = logging.getLogger(__name__)


class HealthChecker:
    """vLLM容器健康檢查器"""
    
    def __init__(self, timeout: int = 2):
        self.timeout = timeout
    
    async def check_health(self, url: str) -> bool:
        """
        檢查vLLM服務是否健康
        
        Args:
            url: vLLM服務的URL
        
        Returns:
            是否健康
        """
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(f"{url}/health")
                return response.status_code == 200
        except Exception as e:
            logger.debug(f"健康檢查失敗: {url} - {e}")
            return False
    
    async def wait_for_healthy(
        self, 
        url: str, 
        max_wait: int = 120,
        check_interval: int = 5
    ) -> bool:
        """
        等待vLLM服務就緒
        
        Args:
            url: vLLM服務的URL
            max_wait: 最大等待時間（秒）
            check_interval: 檢查間隔（秒）
        
        Returns:
            是否成功啟動
        """
        logger.info(f"等待vLLM服務就緒: {url}")
        
        elapsed = 0
        attempt = 0
        while elapsed < max_wait:
            attempt += 1
            if await self.check_health(url):
                logger.info(f"vLLM服務已就緒: {url} (耗時: {elapsed}秒)")
                return True
            
            # 每隔一段時間顯示進度
            if attempt % 3 == 0:  # 每 15 秒顯示一次
                logger.info(f"等待容器就緒... ({elapsed}/{max_wait}秒)")
            
            await asyncio.sleep(check_interval)
            elapsed += check_interval
        
        logger.error(f"vLLM服務啟動超時: {url}")
        return False
