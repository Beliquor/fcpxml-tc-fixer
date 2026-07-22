#!/usr/bin/env python3
"""
FCPXML TC 修正工具

讀取 .fcpxmld 裡每個媒體檔案的嵌入 TC，修正 asset.start 值後輸出
DaVinci Resolve 可直接匯入的 FCPXML。

Sony 相機不論 DF/NDF，rtmd stream 的 TC string 都用冒號分隔，
必須讀取 M4ROOT M01.XML sidecar 的 LtcChange DF bit 才能正確判斷。
"""

import tkinter as tk
from tkinter import filedialog, scrolledtext
import subprocess, json, os, threading, re
from fractions import Fraction
import xml.etree.ElementTree as ET
from urllib.parse import unquote

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    HAS_DND = True
except ImportError:
    HAS_DND = False


# ── 工具路徑 ─────────────────────────────────────────────────────────────────

def _find(candidates):
    for p in candidates:
        if os.path.isfile(p):
            return p
    return candidates[-1]

FFPROBE = _find(['/opt/homebrew/bin/ffprobe', '/usr/local/bin/ffprobe', 'ffprobe'])


# ── 路徑計算 ─────────────────────────────────────────────────────────────────

def _paths(raw_path):
    p = os.path.abspath(raw_path.strip().strip('{}').strip('"'))
    if os.path.isdir(p):
        xml  = os.path.join(p, 'Info.fcpxml')
        base = p.rstrip('/')
        stem = base[:-8] if base.endswith('.fcpxmld') else base
    elif p.endswith('.fcpxml'):
        xml  = p
        stem = p[:-7]
    else:
        return None
    return {'xml': xml, 'stem': stem}


# ── TC 讀取 ───────────────────────────────────────────────────────────────────

def get_sidecar_drop_flag(filepath):
    """
    讀取 Sony M4ROOT M01.XML sidecar，偵測 Drop Frame 旗標。
    Sony 相機不論 DF/NDF，rtmd stream 的 TC 都用冒號分隔，
    必須從 sidecar 的 LtcChange value 首 byte bit 6（0x40）判斷。
    回傳 True(DF) / False(NDF) / None(無 sidecar)。
    """
    sidecar = os.path.splitext(filepath)[0] + 'M01.XML'
    if not os.path.isfile(sidecar):
        return None
    try:
        tree = ET.parse(sidecar)
        for elem in tree.getroot().iter():
            if elem.tag.split('}')[-1] == 'LtcChange' and elem.get('frameCount') == '0':
                value_hex = elem.get('value', '')
                if len(value_hex) >= 2:
                    return bool(int(value_hex[:2], 16) & 0x40)
    except Exception:
        pass
    return None


def get_embedded_tc(filepath):
    """
    讀取媒體嵌入 TC，回傳 (tc_string, seconds_as_Fraction, is_drop) 或 None。
    優先從 Sony M01.XML sidecar 取得 DF/NDF，無 sidecar 時以 ';' 判斷。
    DF 計算使用整數 nominal fps 避免 Fraction 精度問題。
    """
    try:
        result = subprocess.run(
            [FFPROBE, '-v', 'quiet', '-print_format', 'json',
             '-show_streams', '-show_format', filepath],
            capture_output=True, text=True, timeout=10
        )
        data = json.loads(result.stdout)
    except Exception:
        return None

    tc_str = None
    tc_fps = None

    # tmcd stream（部分相機，有正確的 r_frame_rate）
    for stream in data.get('streams', []):
        if stream.get('codec_tag_string') == 'tmcd':
            tc_str = tc_str or stream.get('tags', {}).get('timecode')
            r_fr = stream.get('r_frame_rate', '')
            if r_fr and '/' in r_fr and not r_fr.startswith('0/'):
                n, d = r_fr.split('/')
                if int(d) > 0:
                    tc_fps = Fraction(int(n), int(d))

    # Sony rtmd stream（r_frame_rate=0/0）
    if not tc_str:
        for stream in data.get('streams', []):
            t = stream.get('tags', {}).get('timecode')
            if t:
                tc_str = t
                break
    if not tc_str:
        tc_str = data.get('format', {}).get('tags', {}).get('timecode')
    if not tc_str:
        return None

    parts = re.split(r'[:;]', tc_str)
    if len(parts) != 4:
        return None
    try:
        h, m, s, f = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
    except ValueError:
        return None

    # DF 偵測：優先讀 Sony M01.XML sidecar；無 sidecar 才看 ';'
    sidecar_df = get_sidecar_drop_flag(filepath)
    drop = sidecar_df if sidecar_df is not None else (';' in tc_str)

    # 從視訊流推斷 tc_fps（tmcd 沒提供時）
    if tc_fps is None:
        for stream in data.get('streams', []):
            if stream.get('codec_type') == 'video':
                r_fr = stream.get('r_frame_rate', '')
                if r_fr and '/' in r_fr:
                    n, d = r_fr.split('/')
                    fps_raw = Fraction(int(n), int(d))
                    if fps_raw > Fraction(60):
                        # 高速攝影：Sony rtmd 以影片幀率計數 f
                        # f >= 60 → 原生高幀率；f < 30 → 折疊至 29.97fps；其餘 → 59.94fps
                        if f >= 60:
                            tc_fps = fps_raw
                        elif f < 30:
                            tc_fps = Fraction(30000, 1001)
                        else:
                            tc_fps = Fraction(60000, 1001)
                    else:
                        tc_fps = fps_raw
                    break
    if tc_fps is None:
        tc_fps = Fraction(30000, 1001)

    if drop:
        # DF 需用整數 nominal fps，避免 Fraction 乘法精度問題
        nom = round(float(tc_fps))
        total_frames = (h * 3600 + m * 60 + s) * nom + f
        total_minutes = h * 60 + m
        drop_per_min = 2 * (nom // 30)  # 29.97fps → 2，59.94fps → 4
        total_frames -= drop_per_min * (total_minutes - total_minutes // 10)
        seconds = Fraction(total_frames * 1001, nom * 1000)
    else:
        total_frames = h * 3600 * tc_fps + m * 60 * tc_fps + s * tc_fps + f
        seconds = Fraction(total_frames) / tc_fps

    return tc_str, seconds, drop


# ── 核心修正 ─────────────────────────────────────────────────────────────────

def fix_fcpxml_asset_starts(xml_path, output_path, log):
    """
    修正 FCPXML asset.start 為嵌入 TC，供 DaVinci 直接匯入。

    DaVinci 對 NDF fractional fps 素材的 asset.start 乘 1000/1001，
    DF 素材直接使用。NDF 預乘 ×1001/1000 讓校正抵銷；DF 直接寫入。
    """
    ET.register_namespace('', '')
    try:
        tree = ET.parse(xml_path)
    except ET.ParseError as e:
        log(f'❌ XML 解析錯誤：{e}')
        return False

    root = tree.getroot()
    resources = root.find('.//resources')
    if resources is None:
        log('❌ 找不到 <resources>')
        return False

    # format id → fps 對應表
    format_fps = {}
    for fmt in resources.findall('format'):
        fd = fmt.get('frameDuration')
        if fd:
            format_fps[fmt.get('id')] = Fraction(1) / Fraction(fd.rstrip('s'))

    modified = 0
    skipped = 0

    for asset in resources.findall('asset'):
        mr = asset.find('media-rep')
        if mr is None:
            continue
        src = mr.get('src', '')
        if not src.startswith('file://'):
            continue
        filepath = unquote(src[7:])

        if not os.path.isfile(filepath):
            log(f'  ⚠ 找不到檔案：{os.path.basename(filepath)}')
            skipped += 1
            continue

        tc_info = get_embedded_tc(filepath)
        if tc_info is None:
            log(f'  ⚠ 無 TC：{os.path.basename(filepath)}')
            skipped += 1
            continue

        tc_str, tc_secs, is_drop = tc_info
        if tc_secs == 0:
            skipped += 1
            continue

        asset_fps = format_fps.get(asset.get('format', ''), Fraction(0))
        apply_pulldown = (asset_fps.denominator % 1001 == 0) and not is_drop
        if apply_pulldown:
            tc_secs = tc_secs * Fraction(1001, 1000)

        new_start = f'{tc_secs.numerator}/{tc_secs.denominator}s'
        asset.set('start', new_start)

        note = ' [×1001/1000]' if apply_pulldown else (' [DF]' if is_drop else '')
        log(f'  ✓ {os.path.basename(filepath)} ({tc_str}){note}')
        modified += 1

    log(f'\n修正了 {modified} 個 asset，跳過 {skipped} 個')

    try:
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write('<?xml version="1.0" encoding="UTF-8"?>\n')
            f.write('<!DOCTYPE fcpxml>\n')
            f.write(ET.tostring(root, encoding='unicode'))
        log(f'✅ 完成！已輸出：')
        log(f'   {output_path}')
        log('')
        log('→ 在 DaVinci Resolve 中：')
        log('   File → Import → Timeline... → 選擇這個 .fcpxml 檔')
        return True
    except OSError as e:
        log(f'❌ 寫出失敗：{e}')
        return False


def run_convert(raw_path, log):
    paths = _paths(raw_path)
    if not paths:
        log('❌ 不支援的格式（請拖入 .fcpxmld 資料夾或 .fcpxml 檔案）')
        return
    xml_path = paths['xml']
    if not os.path.exists(xml_path):
        log('❌ 找不到 Info.fcpxml')
        return

    out_xml = paths['stem'] + '_tc_fixed.fcpxml'

    log('─' * 44)
    log(f'輸出：{os.path.basename(out_xml)}')
    log('')

    def task():
        fix_fcpxml_asset_starts(xml_path, out_xml, log)

    threading.Thread(target=task, daemon=True).start()


# ── GUI ──────────────────────────────────────────────────────────────────────

class App:
    BG        = '#f5f5f7'
    CARD      = '#ffffff'
    ACCENT    = '#0071e3'
    TEXT      = '#1d1d1f'
    SECONDARY = '#86868b'
    BORDER    = '#d2d2d7'
    DARK_BG   = '#1c1c1e'
    DARK_FG   = '#f5f5f7'

    def __init__(self):
        self.root = TkinterDnD.Tk() if HAS_DND else tk.Tk()
        self.root.title('FCPXML TC 修正工具')
        self.root.geometry('580x580')
        self.root.resizable(False, False)
        self.root.configure(bg=self.BG)
        self._pending = None
        self._build_ui()

    def _build_ui(self):
        r = self.root
        BG, CARD, ACCENT = self.BG, self.CARD, self.ACCENT
        TEXT, SECONDARY, BORDER = self.TEXT, self.SECONDARY, self.BORDER
        DARK_BG, DARK_FG = self.DARK_BG, self.DARK_FG

        # ── Header ──────────────────────────────────────────────
        tk.Label(r, text='FCPXML TC 修正工具',
                 font=('Helvetica Neue', 22, 'bold'),
                 bg=BG, fg=TEXT).pack(pady=(32, 5))
        tk.Label(r, text='FCP → DaVinci 時間碼轉換',
                 font=('Helvetica Neue', 13),
                 bg=BG, fg=SECONDARY).pack(pady=(0, 22))

        # ── Drop zone card ──────────────────────────────────────
        drop_border = tk.Frame(r, bg=BORDER)
        drop_border.pack(padx=32, fill='x', pady=(0, 18))
        drop_card = tk.Frame(drop_border, bg=CARD)
        drop_card.pack(fill='both', padx=1, pady=1)

        arrow = tk.Label(drop_card, text='↓',
                         font=('Helvetica Neue', 36),
                         bg=CARD, fg=ACCENT)
        arrow.pack(pady=(24, 6))

        drop_lbl = tk.Label(drop_card, text='將 .fcpxmld 拖曳至此',
                            font=('Helvetica Neue', 14),
                            bg=CARD, fg=TEXT)
        drop_lbl.pack()

        pick_lbl = tk.Label(drop_card, text='或點擊選擇檔案…',
                            font=('Helvetica Neue', 11),
                            bg=CARD, fg=ACCENT, cursor='hand2')
        pick_lbl.pack(pady=(5, 24))
        pick_lbl.bind('<Button-1>', lambda e: self._pick())

        if HAS_DND:
            for w in [drop_border, drop_card, arrow, drop_lbl, pick_lbl]:
                w.drop_target_register(DND_FILES)
                w.dnd_bind('<<Drop>>', self._on_drop)

        # ── Convert button ──────────────────────────────────────
        self.btn = tk.Button(
            r,
            text='修正並輸出 FCPXML',
            font=('Helvetica Neue', 15, 'bold'),
            bg=ACCENT, fg='white',
            activebackground='#0077ed', activeforeground='white',
            disabledforeground='#8ab4d8',
            relief='flat', padx=16, pady=14,
            cursor='hand2',
            command=self._run, state='disabled')
        self.btn.pack(padx=32, fill='x')

        # ── Log header ──────────────────────────────────────────
        log_bar = tk.Frame(r, bg=BG)
        log_bar.pack(padx=32, fill='x', pady=(18, 5))
        tk.Label(log_bar, text='記錄',
                 font=('Helvetica Neue', 11, 'bold'),
                 bg=BG, fg=SECONDARY).pack(side='left')
        tk.Button(log_bar, text='清除',
                  font=('Helvetica Neue', 11),
                  bg=BG, fg=ACCENT, relief='flat',
                  bd=0, padx=0, pady=0, cursor='hand2',
                  activebackground=BG, activeforeground='#0077ed',
                  command=self._clear).pack(side='right')

        # ── Log area ────────────────────────────────────────────
        self.log_w = scrolledtext.ScrolledText(
            r, font=('Menlo', 11), height=10, state='disabled',
            bg=DARK_BG, fg=DARK_FG, insertbackground=DARK_FG,
            relief='flat', borderwidth=0,
            padx=14, pady=12)
        self.log_w.pack(padx=32, pady=(0, 28), fill='both', expand=True)

        if not HAS_DND:
            self._write('⚠  tkinterdnd2 未安裝，請用「選擇檔案」')
            self._write('')

    def _write(self, msg):
        self.log_w.configure(state='normal')
        self.log_w.insert('end', msg + '\n')
        self.log_w.configure(state='disabled')
        self.log_w.see('end')
        self.root.update_idletasks()

    def _clear(self):
        self.log_w.configure(state='normal')
        self.log_w.delete('1.0', 'end')
        self.log_w.configure(state='disabled')

    def _set_file(self, path):
        self._pending = path
        name = os.path.basename(path.strip().strip('{}').strip('"'))
        self._write(f'📂 已選：{name}\n')
        self.btn.configure(state='normal')

    def _on_drop(self, event):
        self._clear()
        self._set_file(event.data)

    def _pick(self):
        path = filedialog.askdirectory(title='選擇 .fcpxmld 資料夾')
        if not path:
            path = filedialog.askopenfilename(
                title='選擇 .fcpxml 檔案',
                filetypes=[('FCPXML', '*.fcpxml'), ('所有檔案', '*.*')]
            )
        if path:
            self._clear()
            self._set_file(path)

    def _run(self):
        if not self._pending:
            return
        self.btn.configure(state='disabled')
        path = self._pending

        def done():
            self.btn.configure(state='normal')

        def task():
            run_convert(path, self._write)
            self.root.after(0, done)

        threading.Thread(target=task, daemon=True).start()

    def run(self):
        self.root.mainloop()


if __name__ == '__main__':
    App().run()
