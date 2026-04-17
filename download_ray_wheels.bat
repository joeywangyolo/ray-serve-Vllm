@echo off
REM ================================================================
REM 在有網路的電腦上執行此腳本，下載 ray[serve] 的離線安裝包
REM 目標環境：Linux x86_64, Python 3.12
REM ================================================================

echo === 下載 ray[serve] + pyarrow wheel 包 ===
echo 目標：Linux x86_64, Python 3.12

REM 建立資料夾
mkdir ray_wheels 2>nul

REM 下載 ray[serve] 及所有相依套件的 wheel 檔
REM --only-binary=:all: 確保只下載預編譯的 wheel（不需要在 Linux 上編譯）
pip download "ray[serve]" pyarrow ^
  --python-version 3.12 ^
  --platform manylinux2014_x86_64 ^
  --platform manylinux_2_17_x86_64 ^
  --platform linux_x86_64 ^
  --only-binary=:all: ^
  -d ray_wheels

if %ERRORLEVEL% NEQ 0 (
    echo.
    echo === 部分套件下載失敗，嘗試不限定平台下載 ===
    pip download "ray[serve]" pyarrow ^
      --python-version 3.12 ^
      --platform manylinux2014_x86_64 ^
      --platform manylinux_2_17_x86_64 ^
      --platform linux_x86_64 ^
      --platform any ^
      --only-binary=:all: ^
      -d ray_wheels
)

echo.
echo === 下載完成，打包成 tar ===
tar -cf ray_wheels.tar ray_wheels

echo.
echo === 完成！===
echo 檔案：ray_wheels.tar
echo 大小：
dir ray_wheels.tar | findstr ray_wheels.tar
echo.
echo 下一步：把 ray_wheels.tar 傳到內網主機上
pause
