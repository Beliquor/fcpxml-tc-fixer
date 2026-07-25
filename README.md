# FCPXML TC 修正工具

修正 Final Cut Pro 11 專案（`.fcpxmld`）的時間碼偏移問題，使其能正確匯入 DaVinci Resolve。

## 背景

Sony 攝影機的 MP4 檔案內嵌了開始時間碼（rtmd 格式）。Final Cut Pro 匯入時會將 `asset.start` 歸零，但 DaVinci Resolve 直接讀取嵌入 TC，導致所有 clip 的位置在 timeline 上全部偏移。

此工具解析 FCPXML，將 `asset.start` 修正為各檔案的實際嵌入 TC，讓 DaVinci Resolve 能正確匯入。

## 功能

- 直接修正 FCPXML 的 `asset.start`，保留完整時間軸結構
- 讀取 Sony M4ROOT M01.XML sidecar，正確判斷 Drop Frame / Non-Drop Frame
- 支援 DF 與 NDF 混合的專案（逐檔偵測）
- 支援 29.97fps、59.94fps、119.88fps 等 Sony 常見幀率
- 自動補正 DaVinci 對 NDF fractional fps 的 pulldown 行為

## 系統需求

- macOS 10.15 以上
- [ffprobe](https://ffmpeg.org/download.html)（用於讀取嵌入時間碼，需已安裝 FFmpeg）

安裝 FFmpeg（使用 Homebrew）：

```bash
brew install ffmpeg
```

## 使用方式

### 使用 .app（推薦）

1. 從 [Releases](https://github.com/Beliquor/fcpxml-tc-fixer/releases) 下載最新版 zip，解壓縮後將 `.app` 拖入 `/Applications`
2. **第一次開啟**：在 Finder 中對 `.app` 按右鍵 → 選「開啟」→ 在跳出的警告視窗按「開啟」
   > macOS Gatekeeper 會封鎖未簽署的 App，右鍵開啟可繞過此限制。之後直接雙擊即可。
3. 拖入 `.fcpxmld` 專案資料夾，選擇輸出位置，按「執行」

### 從原始碼執行

```bash
python3 fcpxml_tc_fixer.py
```

## 授權

MIT License — 詳見 [LICENSE](LICENSE)
