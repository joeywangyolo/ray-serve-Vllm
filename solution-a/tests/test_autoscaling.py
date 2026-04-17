"""
測試腳本 - 驗證AutoScaling功能
"""
import httpx
import time
import asyncio


async def test_basic_flow():
    """測試基本流程：啟動 -> 推理 -> 閒置 -> 停止"""
    
    base_url = "http://localhost:8000"
    client = httpx.AsyncClient(timeout=300.0)
    
    print("\n" + "="*60)
    print("測試1: 基本流程")
    print("="*60)
    
    # 1. 檢查初始狀態
    print("\n1️⃣ 檢查初始狀態...")
    response = await client.get(f"{base_url}/status")
    status = response.json()
    print(f"   運行中的模型: {status['models_running']}")
    assert len(status['models_running']) == 0, "初始應該沒有運行的模型"
    print("   ✅ 初始狀態正確（無運行模型）")
    
    # 2. 發送第一個請求（冷啟動）
    print("\n2️⃣ 發送第一個請求（冷啟動）...")
    print("   ⏳ 這可能需要30-60秒（下載模型 + 啟動vLLM）...")
    start_time = time.time()
    
    response = await client.post(
        f"{base_url}/v1/completions",
        json={
            "model": "tinyllama",
            "prompt": "Hello, my name is",
            "max_tokens": 20,
        }
    )
    
    cold_start_time = time.time() - start_time
    result = response.json()
    print(f"   ✅ 冷啟動成功！耗時: {cold_start_time:.1f}秒")
    print(f"   📝 生成文字: {result['text'][:100]}...")
    
    # 3. 驗證模型已啟動
    print("\n3️⃣ 驗證模型已啟動...")
    response = await client.get(f"{base_url}/status")
    status = response.json()
    print(f"   運行中的模型: {status['models_running']}")
    assert "tinyllama" in status['models_running'], "tinyllama應該在運行"
    print("   ✅ 模型已啟動")
    
    # 4. 發送第二個請求（熱啟動）
    print("\n4️⃣ 發送第二個請求（熱啟動）...")
    start_time = time.time()
    
    response = await client.post(
        f"{base_url}/v1/completions",
        json={
            "model": "tinyllama",
            "prompt": "The capital of France is",
            "max_tokens": 10,
        }
    )
    
    hot_start_time = time.time() - start_time
    result = response.json()
    print(f"   ✅ 熱啟動成功！耗時: {hot_start_time:.1f}秒")
    print(f"   📝 生成文字: {result['text'][:100]}...")
    print(f"   ⚡ 對比: 冷啟動 {cold_start_time:.1f}秒 vs 熱啟動 {hot_start_time:.1f}秒")
    
    # 5. 等待閒置超時（預設300秒，測試環境可以調短）
    idle_timeout = status['idle_timeout']
    print(f"\n5️⃣ 等待閒置超時（{idle_timeout}秒）...")
    print("   💡 提示: 在config/models.yaml中可以調整idle_timeout_seconds")
    print(f"   ⏳ 等待中...")
    
    # 每30秒檢查一次
    for i in range(0, idle_timeout + 60, 30):
        await asyncio.sleep(30)
        response = await client.get(f"{base_url}/status")
        status = response.json()
        running = status['models_running']
        print(f"   [{i+30}s] 運行中: {running if running else '無'}")
        
        if len(running) == 0:
            print("   ✅ 模型已自動停止（閒置超時）")
            break
    
    await client.aclose()
    print("\n" + "="*60)
    print("✅ 測試完成")
    print("="*60)


async def test_multi_model():
    """測試多模型並發"""
    
    base_url = "http://localhost:8000"
    client = httpx.AsyncClient(timeout=300.0)
    
    print("\n" + "="*60)
    print("測試2: 多模型並發")
    print("="*60)
    
    # 同時請求兩個模型
    print("\n1️⃣ 同時啟動兩個模型...")
    
    async def request_model(model_name: str):
        start = time.time()
        response = await client.post(
            f"{base_url}/v1/completions",
            json={
                "model": model_name,
                "prompt": "Hello!",
                "max_tokens": 10,
            }
        )
        elapsed = time.time() - start
        print(f"   ✅ {model_name} 完成 (耗時: {elapsed:.1f}秒)")
        return response.json()
    
    # 並發請求
    results = await asyncio.gather(
        request_model("tinyllama"),
        request_model("qwen"),
    )
    
    # 檢查狀態
    print("\n2️⃣ 檢查運行狀態...")
    response = await client.get(f"{base_url}/status")
    status = response.json()
    print(f"   運行中的模型: {status['models_running']}")
    assert len(status['models_running']) == 2, "應該有2個模型在運行"
    print("   ✅ 兩個模型都在運行")
    
    await client.aclose()
    print("\n" + "="*60)
    print("✅ 測試完成")
    print("="*60)


async def test_quick_check():
    """快速檢查 - 不等待閒置超時"""
    
    base_url = "http://localhost:8000"
    client = httpx.AsyncClient(timeout=300.0)
    
    print("\n" + "="*60)
    print("快速測試 - 驗證基本功能")
    print("="*60)
    
    # 檢查狀態
    print("\n📊 系統狀態:")
    response = await client.get(f"{base_url}/status")
    status = response.json()
    print(f"   已註冊模型: {status['models_registered']}")
    print(f"   運行中模型: {status['models_running']}")
    print(f"   閒置超時: {status['idle_timeout']}秒")
    
    # 發送請求
    print("\n📝 發送測試請求...")
    print("   ⏳ 冷啟動中（可能需要30-60秒）...")
    
    start = time.time()
    response = await client.post(
        f"{base_url}/v1/completions",
        json={
            "model": "tinyllama",
            "prompt": "Once upon a time",
            "max_tokens": 30,
        }
    )
    elapsed = time.time() - start
    
    result = response.json()
    print(f"\n✅ 請求成功！")
    print(f"   耗時: {elapsed:.1f}秒")
    print(f"   模型: {result['model']}")
    print(f"   生成: {result['text']}")
    
    await client.aclose()
    print("\n" + "="*60)


if __name__ == "__main__":
    import sys
    
    if len(sys.argv) > 1 and sys.argv[1] == "quick":
        asyncio.run(test_quick_check())
    elif len(sys.argv) > 1 and sys.argv[1] == "multi":
        asyncio.run(test_multi_model())
    else:
        asyncio.run(test_basic_flow())
