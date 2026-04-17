"""
壓力測試腳本 — 用來觸發 EchoService 的 Replica Autoscaling

使用方式：
  1. 先啟動 Solution B 容器
  2. 在本機執行：python load_test.py
  3. 同時打開 Ray Dashboard (http://localhost:8265) 觀察 Replica 數量變化

觀察重點：
  - 開始壓測 → EchoService Replica 從 1 逐漸增加到 2, 3, 4...
  - 壓測結束 → 等 30 秒後 Replica 自動縮回 1
  - 每個回應裡的 replica_pid 不同 → 代表請求被分到不同 Replica
"""
import time
import urllib.request
import urllib.error
import json
import concurrent.futures

BASE_URL = "http://localhost:8000/echo-service/echo"


def send_request(request_id):
    """發送一個請求到 EchoService"""
    url = f"{BASE_URL}?msg=request-{request_id}"
    start = time.time()
    try:
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode())
            elapsed = time.time() - start
            print(
                f"  ✅ 請求 #{request_id:02d} 完成 | "
                f"Replica PID: {data['replica_pid']} | "
                f"耗時: {elapsed:.1f}s"
            )
            return data
    except Exception as e:
        elapsed = time.time() - start
        print(f"  ❌ 請求 #{request_id:02d} 失敗 | {e} | 耗時: {elapsed:.1f}s")
        return None


def main():
    print("=" * 60)
    print("🚀 EchoService 壓力測試 — 觀察 Replica Autoscaling")
    print("=" * 60)

    # 先測一個請求確認服務正常
    print("\n📡 測試連線...")
    result = send_request(0)
    if result is None:
        print("❌ 無法連線到 EchoService，請確認容器已啟動")
        return

    print(f"\n✅ 連線成功！目前只有 1 個 Replica (PID: {result['replica_pid']})")
    print("\n" + "=" * 60)
    print("📊 現在打開 Ray Dashboard: http://localhost:8265")
    print("   找到 echo-autoscaling-demo → 觀察 Replica 數量")
    print("=" * 60)

    input("\n按 Enter 開始壓測（同時發送 15 個請求）...")

    # === 第一波壓測 ===
    print("\n🔥 第一波：同時發送 15 個請求")
    print("   每個請求要 sleep 2 秒，1 個 Replica 忙不過來")
    print("   → Ray 應該會自動擴增 Replica")
    print("-" * 60)

    start_time = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=15) as pool:
        futures = [pool.submit(send_request, i) for i in range(1, 16)]
        results = [f.result() for f in concurrent.futures.as_completed(futures)]

    total_time = time.time() - start_time
    success = sum(1 for r in results if r is not None)

    # 統計用了幾個不同的 Replica
    pids = set(r["replica_pid"] for r in results if r is not None)

    print("-" * 60)
    print(f"📊 第一波結果：")
    print(f"   成功: {success}/15")
    print(f"   總耗時: {total_time:.1f}s")
    print(f"   使用了 {len(pids)} 個不同的 Replica: {pids}")
    if len(pids) > 1:
        print(f"   🎉 Autoscaling 生效！從 1 個擴增到了 {len(pids)} 個 Replica")
    else:
        print(f"   ⚠️ 只用了 1 個 Replica（可能擴增還沒來得及）")

    # === 第二波壓測 ===
    print("\n" + "=" * 60)
    input("按 Enter 開始第二波壓測（再發 15 個請求，這次 Replica 應該已經多了）...")

    print("\n🔥 第二波：再次同時發送 15 個請求")
    print("-" * 60)

    start_time = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=15) as pool:
        futures = [pool.submit(send_request, i) for i in range(16, 31)]
        results = [f.result() for f in concurrent.futures.as_completed(futures)]

    total_time = time.time() - start_time
    success = sum(1 for r in results if r is not None)
    pids = set(r["replica_pid"] for r in results if r is not None)

    print("-" * 60)
    print(f"📊 第二波結果：")
    print(f"   成功: {success}/15")
    print(f"   總耗時: {total_time:.1f}s")
    print(f"   使用了 {len(pids)} 個不同的 Replica: {pids}")
    if len(pids) > 1:
        print(f"   🎉 {len(pids)} 個 Replica 分擔工作，比只有 1 個快很多")

    # === 等待縮回 ===
    print("\n" + "=" * 60)
    print("⏳ 壓測結束。不再發請求。")
    print("   觀察 Ray Dashboard — 約 30 秒後 Replica 會自動縮回 1")
    print("   這就是 downscale：流量下降 → 不需要那麼多分身 → 自動收掉")
    print("=" * 60)


if __name__ == "__main__":
    main()
