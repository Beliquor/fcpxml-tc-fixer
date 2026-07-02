# FCPXML TC 修正工具

將 Final Cut Pro 11 專案（`.fcpxmld`）轉換為 XMEML（FCP7 XML），供 DaVinci Resolve 匯入使用。

## 背景

Sony 攝影機的 MP4 檔案內嵌了開始時間碼（rtmd 格式）。Final Cut Pro 匯入時會將 `asset start` 歸零，但 DaVinci Resolve 直接讀取嵌入 TC，導致所有 clip 的位置在 timeline 上全部偏移。

此工具解析 FCPXML，重新計算正確的 source in/out 位置，輸出可正確匯入 DaVinci 的 XMEML 檔案。

## 功能

- 正確計算 clip 的 source in/out（補正 Sony 嵌入 TC 偏移）
- 支援加速、減速、倒放 clip（透過 graphdict keyframe 傳遞）
- 讀取序列的解析度與幀率（支援 23.98p、59.94p 等）
- 保留 clip 的 enabled/disabled 狀態
- 支援多軌道（lane）
- 支援含多個 sequence 的 FCPXML 專案

## 系統需求

- macOS 10.15 以上
- [ffprobe](https://ffmpeg.org/download.html)（用於讀取嵌入時間碼，需已安裝 FFmpeg）

安裝 FFmpeg（使用 Homebrew）：

```bash
brew install ffmpeg
```

## 使用方式

### 使用 .app（推薦）

1. 從 [Releases](../../releases) 下載 `FCPXML TC修正工具.app`
2. 將 `.app` 拖入 `/Applications`
3. **第一次開啟**：在 Finder 中對 `.app` 按右鍵 → 選「開啟」→ 在跳出的警告視窗按「開啟」
   > macOS Gatekeeper 會封鎖未簽署的 App，右鍵開啟可繞過此限制。之後直接雙擊即可。
4. 拖入 `.fcpxmld` 專案資料夾，選擇輸出位置，按「轉換」

### 從原始碼執行

```bash
pip install -r requirements.txt
python fcpxml_tc_fixer.py
```

## 從原始碼打包 .app

```bash
pip install py2app
python setup.py py2app
```

打包完成後在 `dist/` 資料夾內。

## 已知限制

| 功能 | 狀態 |
|---|---|
| 固定速率加速/減速 | ✅ 支援 |
| 倒放 | ✅ 支援 |
| Time Ramp（可變速率曲線） | ⚠️ 僅傳遞平均速率，曲線線性化 |
| Blend Mode（色彩混合模式） | ❌ DaVinci Resolve XMEML 匯入器忽略此標籤 |
| 音訊 | ❌ 目前不轉換音訊 clip |

## 授權

MIT License — 詳見 [LICENSE](LICENSE)
