#!/usr/bin/env python3
"""
FCPXML TC 修正工具

模式 D（新）：轉換為 FCP7 XML（XMEML）
  純 XML 轉換，不需要 DaVinci 開著，不複製任何媒體。
  讀取 .fcpxmld 並輸出 DaVinci 可以直接匯入的 FCP7 XML 格式。
  用 ffprobe 讀取每個 MP4 的嵌入 TC，寫進 XMEML 的 <timecode><frame>。
  DaVinci 匯入 XMEML 時以相對幀位置計算，TC 問題完全消失。

模式 C：DaVinci 腳本自動化
  不複製、不修改任何媒體檔案。需要 DaVinci 開著。

模式 B：重新封裝媒體
  用 ffmpeg -c copy 建立去除 RTMD/TC 軌道的副本。
  需要額外磁碟空間（副本與原始素材等大）。
"""

import tkinter as tk
from tkinter import filedialog, scrolledtext, messagebox
import subprocess, json, os, threading, re
from fractions import Fraction
import xml.etree.ElementTree as ET
from urllib.parse import unquote, quote
import subprocess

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

FFMPEG  = _find(['/opt/homebrew/bin/ffmpeg',  '/usr/local/bin/ffmpeg',  'ffmpeg'])
FFPROBE = _find(['/opt/homebrew/bin/ffprobe', '/usr/local/bin/ffprobe', 'ffprobe'])

DAVINCI_SCRIPT_PATH = (
    "/Library/Application Support/Blackmagic Design/"
    "DaVinci Resolve/Developer/Scripting/Modules/"
)


# ── FCPXML 解析工具 ──────────────────────────────────────────────────────────

def parse_time(s):
    s = s.strip().rstrip('s')
    if '/' in s:
        n, d = s.split('/', 1)
        return Fraction(int(n), int(d))
    return Fraction(int(s) if s else 0)

def fmt_time(f):
    if f == 0:
        return '0s'
    return f'{f.numerator}/{f.denominator}s'

def tc_hms(f):
    t = int(f)
    return f'{t//3600:02d}:{(t%3600)//60:02d}:{t%60:02d}'

def get_timecode(filepath):
    """讀取 Sony MP4 嵌入 TC，回傳 Fraction（秒）或 None。"""
    try:
        result = subprocess.run(
            [FFPROBE, '-v', 'quiet', '-print_format', 'json', '-show_streams', filepath],
            capture_output=True, text=True, timeout=30
        )
        if not result.stdout.strip():
            return None
        data = json.loads(result.stdout)
    except Exception:
        return None

    streams = data.get('streams', [])
    video_fps = Fraction(60)
    for s in streams:
        if s.get('codec_type') == 'video':
            fps_str = s.get('r_frame_rate') or s.get('avg_frame_rate')
            if fps_str:
                try:
                    video_fps = Fraction(fps_str)
                    break
                except Exception:
                    pass

    for s in streams:
        tc_str = s.get('tags', {}).get('timecode')
        if not tc_str:
            continue
        parts = tc_str.replace(';', ':').split(':')
        if len(parts) != 4:
            continue
        try:
            h, m, sec, f = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
        except ValueError:
            continue
        fps_str = s.get('r_frame_rate') or '0/0'
        try:
            fps = Fraction(fps_str)
            if fps == 0:
                fps = video_fps
        except Exception:
            fps = video_fps
        return Fraction(h * 3600 + m * 60 + sec) + Fraction(f) / fps

    return None

def get_video_assets(xml_path):
    """從 FCPXML 取得所有影片素材資訊。回傳 [(name, filepath), ...]"""
    try:
        tree = ET.parse(xml_path)
    except ET.ParseError:
        return []
    root = tree.getroot()
    resources = root.find('resources')
    if resources is None:
        return []
    assets = []
    for asset in resources.findall('asset'):
        if asset.get('hasVideo', '0') != '1':
            continue
        mr = asset.find('media-rep')
        if mr is None:
            continue
        src = mr.get('src', '')
        if not src.startswith('file://'):
            continue
        filepath = unquote(src[7:])
        name = asset.get('name', os.path.basename(filepath))
        assets.append((name, filepath))
    return assets


# ── 模式 D：FCPXML → XMEML 轉換 ─────────────────────────────────────────────

def _read_rtmd_tc(filepath):
    """
    讀取 Sony XAVC-S RTMD data stream 前 28 bytes。
    結構（固定偏移）：
      [12]: DF flag  (1 = drop frame, 0 = non-drop)
      [13]: hours    (plain binary)
      [14]: minutes
      [15]: seconds
      [17]: frames
    回傳 (df_flag, h, m, s, f) 或 None（非 RTMD 格式則 None）。
    """
    try:
        result = subprocess.run(
            [FFMPEG, '-v', 'quiet', '-i', filepath,
             '-map', '0:d:0', '-c', 'copy', '-f', 'data',
             '-frames:d', '1', 'pipe:1'],
            capture_output=True, timeout=10
        )
        data = result.stdout
    except Exception:
        return None
    if len(data) < 18:
        return None
    df_flag = bool(data[12])
    h, m, s, f = data[13], data[14], data[15], data[17]
    # 基本合理性檢查
    if h > 23 or m > 59 or s > 59 or f > 119:
        return None
    return df_flag, h, m, s, f


def get_tc_info(filepath):
    """
    讀取媒體檔案嵌入 TC。
    回傳 (tc_display_str, elapsed_fraction) 或 None。
    elapsed_fraction：從午夜算起的秒數（Fraction），fr(elapsed) = 60fps DF 幀號。

    策略：
    1. 優先讀取 Sony RTMD raw bytes，直接取得 DF/NDF flag + h/m/s/f。
       這樣可以正確區分 DF（如 FX9/FX6 的 wL0* 素材）
       和 NDF（如 AX700/FX3 的 C8* 素材），兩者在 ffprobe 文字輸出
       中都用 ':' 分隔，無法靠 fps 判斷。
    2. Fallback：用 ffprobe 文字 TC + fps 猜測 DF/NDF（舊方法）。
    """
    try:
        result = subprocess.run(
            [FFPROBE, '-v', 'quiet', '-print_format', 'json', '-show_streams', filepath],
            capture_output=True, text=True, timeout=30
        )
        if not result.stdout.strip():
            return None
        probe = json.loads(result.stdout)
    except Exception:
        return None

    streams = probe.get('streams', [])
    video_fps = Fraction(60000, 1001)
    for s in streams:
        if s.get('codec_type') == 'video':
            fps_str = s.get('r_frame_rate') or s.get('avg_frame_rate')
            if fps_str:
                try:
                    video_fps = Fraction(fps_str)
                    break
                except Exception:
                    pass

    fps_int = round(float(video_fps))

    # ── 方法 1：RTMD raw bytes（Sony XAVC-S）──────────────────────────────
    rtmd = _read_rtmd_tc(filepath)
    if rtmd is not None:
        df_flag, h, m, s_sec, f = rtmd
        ndf_count = (h * 3600 + m * 60 + s_sec) * fps_int + f
        if df_flag:
            drops_per_min = {60: 4, 30: 2}.get(fps_int, 0)
            total_min = h * 60 + m
            drops = drops_per_min * (total_min - total_min // 10)
            actual_frames = ndf_count - drops
        else:
            actual_frames = ndf_count
        sep = ';' if df_flag else ':'
        tc_display = f"{h:02d}{sep}{m:02d}{sep}{s_sec:02d}{sep}{f:02d}"
        elapsed = Fraction(actual_frames) / video_fps
        return tc_display, elapsed

    # ── 方法 2：ffprobe 文字 TC（非 RTMD 格式的 fallback）────────────────
    for s in streams:
        tc_str = s.get('tags', {}).get('timecode')
        if not tc_str:
            continue
        parts = tc_str.replace(';', ':').split(':')
        if len(parts) != 4:
            continue
        try:
            h, m, s_sec, f = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
        except ValueError:
            continue
        # 用 fps 推斷 DF/NDF（僅在無 RTMD 時使用）
        is_df = abs(float(video_fps) - fps_int) > 0.01
        drops_per_min = {60: 4, 30: 2}.get(fps_int, 0) if is_df else 0
        total_min = h * 60 + m
        drops = drops_per_min * (total_min - total_min // 10) if drops_per_min else 0
        sep = ';' if drops_per_min else ':'
        tc_display = f"{h:02d}{sep}{m:02d}{sep}{s_sec:02d}{sep}{f:02d}"
        actual_frames = (h * 3600 + m * 60 + s_sec) * fps_int + f - drops
        elapsed = Fraction(actual_frames) / video_fps
        return tc_display, elapsed

    return None


_BLEND_MODE_MAP = {
    'normal': 'normal', 'add': 'add', 'subtract': 'subtract',
    'difference': 'difference', 'multiply': 'multiply', 'screen': 'screen',
    'overlay': 'overlay', 'hard light': 'hardlight', 'soft light': 'softlight',
    'darken': 'darken', 'lighten': 'lighten', 'color burn': 'colorburn',
    'color dodge': 'colordodge', 'exclusion': 'exclusion',
    'hue': 'hue', 'saturation': 'saturation', 'color': 'color',
    'luminosity': 'luminosity', 'linear burn': 'add', 'linear dodge': 'add',
}

def _parse_blend_mode(mode_str):
    """'11 (Color Dodge)' → 'colordodge'，找不到對應就回 None（normal 不輸出）"""
    if not mode_str:
        return None
    m = re.search(r'\(([^)]+)\)', mode_str)
    name = m.group(1).lower() if m else mode_str.lower()
    result = _BLEND_MODE_MAP.get(name)
    return result if result and result != 'normal' else None


def _fcpxml_to_frames(seconds_fraction, out_fps):
    """Convert Fraction seconds to integer frame count, rounding to nearest."""
    return int(seconds_fraction * out_fps + Fraction(1, 2))


def _timemap_src(output_time, timepts):
    """
    Map output_time (in timeMap output space) to source time via linear interpolation.
    timepts: list of (time_fraction, value_fraction) tuples from <timept> elements.
    """
    for i in range(len(timepts) - 1):
        t0, v0 = timepts[i]
        t1, v1 = timepts[i + 1]
        if t1 > t0 and t0 <= output_time <= t1:
            return v0 + (output_time - t0) * (v1 - v0) / (t1 - t0)
    if len(timepts) >= 2:
        t0, v0 = timepts[-2]
        t1, v1 = timepts[-1]
        if t1 > t0:
            return v0 + (output_time - t0) * (v1 - v0) / (t1 - t0)
    return timepts[-1][1] if timepts else output_time


def _parse_fcpxml_clips(xml_path, log):
    """
    從 FCPXML 解析時間軸，回傳:
    (seq_name, seq_duration_frac, clips, assets_dict, width, height)
    clips: list of {asset_id, tl_in, tl_out, src_in, src_out}  (Fraction 秒)
    assets_dict: {id: {name, path, duration, has_video, has_audio}}
    """
    try:
        tree = ET.parse(xml_path)
    except ET.ParseError as e:
        log(f'❌ XML 解析錯誤：{e}')
        return None

    root = tree.getroot()
    resources = root.find('resources')
    if resources is None:
        log('❌ 找不到 <resources>')
        return None

    # 解析 format 表
    formats = {}
    for fmt in resources.findall('format'):
        fid = fmt.get('id')
        fd = fmt.get('frameDuration')
        w = fmt.get('width')
        h = fmt.get('height')
        formats[fid] = {
            'frame_dur': parse_time(fd) if fd else Fraction(1001, 60000),
            'width': int(w) if w else 3840,
            'height': int(h) if h else 2160,
        }

    # 解析 asset 表
    assets = {}
    for asset in resources.findall('asset'):
        aid = asset.get('id')
        mr = asset.find('media-rep')
        if mr is None:
            continue
        src = mr.get('src', '')
        if not src.startswith('file://'):
            continue
        filepath = unquote(src[7:])
        assets[aid] = {
            'id': aid,
            'name': asset.get('name', os.path.basename(filepath)),
            'path': filepath,
            'duration': parse_time(asset.get('duration', '0s')),
            'start': parse_time(asset.get('start', '0s')),  # asset TC origin (subtract for relative offset)
            'format_id': asset.get('format', ''),
            'has_video': asset.get('hasVideo', '0') == '1',
            'has_audio': asset.get('hasAudio', '0') == '1',
        }

    # 找 project 裡的 sequence（跳過 <media> 複合 clip 裡的 sequence）
    project = root.find('.//project')
    if project is not None:
        sequence = project.find('sequence')
    else:
        sequence = root.find('.//sequence')
    if sequence is None:
        log('❌ 找不到 <sequence>')
        return None

    seq_name = project.get('name', 'Sequence') if project is not None else 'Sequence'
    seq_duration = parse_time(sequence.get('duration', '0s'))
    seq_fmt = formats.get(sequence.get('format', ''), {})
    width = seq_fmt.get('width', 3840)
    height = seq_fmt.get('height', 2160)
    seq_frame_dur = seq_fmt.get('frame_dur', Fraction(1001, 24000))
    seq_fps = Fraction(1) / seq_frame_dur  # e.g. 24000/1001 for 23.976p

    # 儲存每個 asset 的原生 fps
    for aid, a in assets.items():
        fmt = formats.get(a['format_id'], {})
        fd = fmt.get('frame_dur', seq_frame_dur)
        a['fps'] = Fraction(1) / fd

    # 遞迴解析 spine
    video_clips = []
    audio_clips = []

    def _collect(element, tl_base, parent_lane='0'):
        """
        tl_base: 加到 element.offset 就是絕對 timeline 位置（秒）
        parent_lane: 繼承自父層的 lane（用於巢狀 spine 內的 asset-clip）
        """
        for child in element:
            tag = child.tag
            child_offset = parse_time(child.get('offset', '0s'))
            child_duration = parse_time(child.get('duration', '0s'))

            if tag == 'gap':
                gap_start = parse_time(child.get('start', '0s'))
                gap_tl_pos = child_offset + tl_base
                _collect(child, gap_tl_pos - gap_start, child.get('lane', parent_lane))

            elif tag == 'spine':
                spine_tl_pos = child_offset + tl_base
                _collect(child, spine_tl_pos, child.get('lane', parent_lane))

            elif tag == 'asset-clip':
                ref = child.get('ref', '')
                if not ref or ref not in assets:
                    continue
                a = assets[ref]
                lane = child.get('lane', parent_lane)
                tl_in = child_offset + tl_base
                tl_out = tl_in + child_duration
                enabled = child.get('enabled', '1') != '0'
                tm = child.find('timeMap')
                if tm is not None:
                    # With timeMap, asset-clip.start becomes the OUTPUT trim offset
                    # (same semantics as <clip> with timeMap). timept values are
                    # source positions relative to asset start.
                    clip_start = parse_time(child.get('start', '0s'))
                    timepts = [(parse_time(tp.get('time', '0s')), parse_time(tp.get('value', '0s')))
                               for tp in tm.findall('timept')]
                    if len(timepts) >= 2:
                        src_in  = _timemap_src(clip_start, timepts)
                        src_out = _timemap_src(clip_start + child_duration, timepts)
                    else:
                        src_in  = clip_start
                        src_out = clip_start + child_duration
                else:
                    # Without timeMap, start = absolute source TC; subtract asset TC origin
                    src_in  = parse_time(child.get('start', '0s')) - a['start']
                    src_out = src_in + child_duration
                ab = child.find('adjust-blend')
                blend_mode = _parse_blend_mode(ab.get('mode', '')) if ab is not None else None
                entry = {'asset_id': ref, 'tl_in': tl_in, 'tl_out': tl_out,
                         'src_in': src_in, 'src_out': src_out, 'lane': lane,
                         'enabled': enabled, 'blend_mode': blend_mode}
                if a.get('has_video'):
                    video_clips.append(entry)
                elif a.get('has_audio'):
                    audio_clips.append(entry)

            elif tag == 'clip':
                # clip 的影片 ref 在子元素 <video ref="..."> 裡
                video_el = child.find('video')
                if video_el is None:
                    continue
                ref = video_el.get('ref', '')
                if not ref or ref not in assets or not assets[ref].get('has_video'):
                    continue
                lane = child.get('lane', parent_lane)
                tl_in = child_offset + tl_base
                tl_out = tl_in + child_duration
                clip_start = parse_time(child.get('start', '0s'))

                tm = child.find('timeMap')
                if tm is not None:
                    # For timeMap clips, clip_start is the OUTPUT trim offset (not source TC).
                    # Timept values are source positions relative to the asset start.
                    timepts = [(parse_time(tp.get('time', '0s')), parse_time(tp.get('value', '0s')))
                               for tp in tm.findall('timept')]
                    if len(timepts) >= 2:
                        src_in = _timemap_src(clip_start, timepts)
                        src_out = _timemap_src(clip_start + child_duration, timepts)
                    else:
                        src_in = clip_start
                        src_out = clip_start + child_duration
                else:
                    # clip_start is absolute TC in source; subtract asset TC origin for relative offset
                    asset_start = assets[ref]['start']
                    src_in = clip_start - asset_start
                    src_out = src_in + child_duration

                enabled = child.get('enabled', '1') != '0'
                ab = child.find('adjust-blend')
                blend_mode = _parse_blend_mode(ab.get('mode', '')) if ab is not None else None
                video_clips.append({'asset_id': ref, 'tl_in': tl_in, 'tl_out': tl_out,
                                    'src_in': src_in, 'src_out': src_out, 'lane': lane,
                                    'enabled': enabled, 'blend_mode': blend_mode})

    spine = sequence.find('spine')
    if spine is None:
        log('❌ 找不到 <spine>')
        return None

    _collect(spine, Fraction(0))
    video_clips.sort(key=lambda c: c['tl_in'])
    audio_clips.sort(key=lambda c: c['tl_in'])

    return seq_name, seq_duration, video_clips, audio_clips, assets, width, height, seq_fps


def _build_xmeml(seq_name, seq_duration, video_clips, audio_clips, assets, file_tcs, width, height, seq_fps):
    """生成 XMEML（FCP7 XML）字串。seq_fps 來自 FCPXML sequence format。"""
    OUT_FPS = seq_fps  # e.g. Fraction(24000, 1001) for 23.976p

    def fr(secs):
        return _fcpxml_to_frames(secs, OUT_FPS)

    def _fps_rate_elem(fps):
        tb = round(float(fps))
        ntsc = 'TRUE' if abs(float(fps) - tb) > 0.001 else 'FALSE'
        return f'<rate><timebase>{tb}</timebase><ntsc>{ntsc}</ntsc></rate>'

    def rate_elem():
        return _fps_rate_elem(OUT_FPS)

    def file_rate_elem(asset):
        return _fps_rate_elem(asset.get('fps', OUT_FPS))

    def file_fr(secs, asset):
        return _fcpxml_to_frames(secs, asset.get('fps', OUT_FPS))

    all_clips = video_clips + audio_clips
    seq_dur_fr = fr(seq_duration)
    if all_clips:
        last_end = max(c['tl_out'] for c in all_clips)
        seq_dur_fr = max(seq_dur_fr, fr(last_end))

    lines = []
    lines.append('<?xml version="1.0" encoding="UTF-8"?>')
    lines.append('<!DOCTYPE xmeml>')
    lines.append('<xmeml version="4">')
    lines.append('  <sequence>')
    lines.append(f'    <name>{seq_name}</name>')
    lines.append(f'    <duration>{seq_dur_fr}</duration>')
    lines.append(f'    {rate_elem()}')
    lines.append('    <timecode>')
    seq_is_df = abs(float(OUT_FPS) - round(float(OUT_FPS))) > 0.001
    seq_tc_sep = ';' if seq_is_df else ':'
    lines.append(f'      {rate_elem()}')
    lines.append(f'      <string>00{seq_tc_sep}00{seq_tc_sep}00{seq_tc_sep}00</string>')
    lines.append('      <frame>0</frame>')
    lines.append(f'      <displayformat>{"DF" if seq_is_df else "NDF"}</displayformat>')
    lines.append('    </timecode>')
    lines.append('    <media>')
    lines.append('      <video>')
    lines.append('        <format>')
    lines.append('          <samplecharacteristics>')
    lines.append(f'            {rate_elem()}')
    lines.append(f'            <width>{width}</width>')
    lines.append(f'            <height>{height}</height>')
    lines.append('            <pixelaspectratio>square</pixelaspectratio>')
    lines.append('            <fielddominance>none</fielddominance>')
    lines.append('          </samplecharacteristics>')
    lines.append('        </format>')

    seen_files = {}  # asset_id → file_elem_id already emitted
    clip_counter = [0]

    def emit_video_clipitem(clip):
        aid = clip['asset_id']
        asset = assets[aid]
        filename = os.path.basename(asset['path'])
        tc_info = file_tcs.get(aid)
        tc_elapsed = tc_info[1] if tc_info else Fraction(0)

        src_dur = clip['src_out'] - clip['src_in']
        tl_dur  = clip['tl_out'] - clip['tl_in']
        is_reverse  = src_dur < 0
        speed_ratio = float(abs(src_dur) / tl_dur) if tl_dur else 1.0
        needs_filter = abs(speed_ratio - 1.0) > 0.005 or is_reverse

        src_in_fr   = fr(clip['src_in'])
        src_out_fr  = fr(clip['src_out'])
        file_dur_fr = fr(asset['duration'])

        if needs_filter:
            # in/out are OUTPUT frame positions (Premiere format for graphdict clips).
            # forward: out_pos = src_pos / speed_ratio
            # reverse: out_pos = (file_dur - src_pos) / speed_ratio  (src_in > src_out when reversed)
            if not is_reverse:
                in_fr  = round(src_in_fr  / speed_ratio)
                out_fr = round(src_out_fr / speed_ratio)
            else:
                in_fr  = round((file_dur_fr - src_in_fr)  / speed_ratio)
                out_fr = round((file_dur_fr - src_out_fr) / speed_ratio)
        else:
            in_fr  = src_in_fr
            out_fr = src_out_fr

        clip_counter[0] += 1
        i = clip_counter[0]
        clip_dur_fr = fr(clip['tl_out'] - clip['tl_in'])  # timeline duration
        start_fr = fr(clip['tl_in'])
        end_fr   = fr(clip['tl_out'])

        enabled_str = 'TRUE' if clip.get('enabled', True) else 'FALSE'
        lines.append(f'          <clipitem id="clipitem-{i}">')
        lines.append(f'            <name>{filename}</name>')
        lines.append(f'            <enabled>{enabled_str}</enabled>')
        if clip.get('blend_mode'):
            lines.append(f'            <compositemode>{clip["blend_mode"]}</compositemode>')
        lines.append(f'            <duration>{clip_dur_fr}</duration>')
        lines.append(f'            {rate_elem()}')
        lines.append(f'            <in>{in_fr}</in>')
        lines.append(f'            <out>{out_fr}</out>')
        lines.append(f'            <start>{start_fr}</start>')
        lines.append(f'            <end>{end_fr}</end>')

        if aid in seen_files:
            lines.append(f'            <file id="{seen_files[aid]}"/>')
        else:
            file_id = f'file-{len(seen_files)+1}'
            seen_files[aid] = file_id
            asset_dur_fr = file_fr(asset['duration'], asset)
            pathurl = 'file://' + asset['path'].replace(' ', '%20')
            lines.append(f'            <file id="{file_id}">')
            lines.append(f'              <name>{filename}</name>')
            lines.append(f'              <pathurl>{pathurl}</pathurl>')
            lines.append(f'              {file_rate_elem(asset)}')
            lines.append(f'              <duration>{asset_dur_fr}</duration>')
            if tc_info:
                tc_str, tc_el = tc_info
                tc_fr = file_fr(tc_el, asset)
                displayfmt = 'DF' if ';' in tc_str else 'NDF'
                lines.append('              <timecode>')
                lines.append(f'                {file_rate_elem(asset)}')
                lines.append(f'                <string>{tc_str}</string>')
                lines.append(f'                <frame>{tc_fr}</frame>')
                lines.append(f'                <displayformat>{displayfmt}</displayformat>')
                lines.append('              </timecode>')
            else:
                lines.append('              <timecode>')
                lines.append(f'                {file_rate_elem(asset)}')
                lines.append('                <string>00:00:00:00</string>')
                lines.append('                <frame>0</frame>')
                lines.append('                <displayformat>NDF</displayformat>')
                lines.append('              </timecode>')
            lines.append('              <media>')
            lines.append('                <video/>')
            if asset.get('has_audio'):
                lines.append('                <audio>')
                lines.append('                  <channelcount>2</channelcount>')
                lines.append('                </audio>')
            lines.append('              </media>')
            lines.append('            </file>')

        if needs_filter:
            speed_pct = speed_ratio * 100.0
            file_out_dur = round(file_dur_fr / speed_ratio)
            # graphdict: maps output frame positions to source frame positions (Premiere format).
            # DaVinci uses this to seek correctly; without it DaVinci plays from frame 0.
            if not is_reverse:
                gd_kf = [
                    (0,            0,            'speedkfstart'),
                    (in_fr,        src_in_fr,    'speedkfin'),
                    (out_fr,       src_out_fr,   'speedkfout'),
                    (file_out_dur, file_dur_fr,  'speedkfend'),
                ]
            else:
                # reversed: output 0 = last source frame; kfin/kfout swap src roles
                gd_kf = [
                    (0,                                      file_dur_fr,              'speedkfstart'),
                    (round(src_out_fr / speed_ratio),        file_dur_fr - src_out_fr, 'speedkfin'),
                    (round(src_in_fr  / speed_ratio),        file_dur_fr - src_in_fr,  'speedkfout'),
                    (file_out_dur,                           1,                         'speedkfend'),
                ]
            lines.append('            <filter>')
            lines.append('              <effect>')
            lines.append('                <name>Time Remap</name>')
            lines.append('                <effectid>timeremap</effectid>')
            lines.append('                <effectcategory>motion</effectcategory>')
            lines.append('                <effecttype>motion</effecttype>')
            lines.append('                <mediatype>video</mediatype>')
            lines.append('                <parameter authoringApp="PremierePro">')
            lines.append('                  <parameterid>variablespeed</parameterid>')
            lines.append('                  <name>variablespeed</name>')
            lines.append('                  <valuemin>0</valuemin>')
            lines.append('                  <valuemax>1</valuemax>')
            lines.append('                  <value>0</value>')
            lines.append('                </parameter>')
            lines.append('                <parameter authoringApp="PremierePro">')
            lines.append('                  <parameterid>speed</parameterid>')
            lines.append('                  <name>speed</name>')
            lines.append('                  <valuemin>-100000</valuemin>')
            lines.append('                  <valuemax>100000</valuemax>')
            lines.append(f'                  <value>{speed_pct:.4f}</value>')
            lines.append('                </parameter>')
            lines.append('                <parameter authoringApp="PremierePro">')
            lines.append('                  <parameterid>reverse</parameterid>')
            lines.append('                  <name>reverse</name>')
            lines.append(f'                  <value>{"TRUE" if is_reverse else "FALSE"}</value>')
            lines.append('                </parameter>')
            lines.append('                <parameter authoringApp="PremierePro">')
            lines.append('                  <parameterid>frameblending</parameterid>')
            lines.append('                  <name>frameblending</name>')
            lines.append('                  <value>FALSE</value>')
            lines.append('                </parameter>')
            lines.append('                <parameter authoringApp="PremierePro">')
            lines.append('                  <parameterid>graphdict</parameterid>')
            lines.append('                  <name>graphdict</name>')
            lines.append('                  <valuemin>0</valuemin>')
            lines.append(f'                  <valuemax>{file_dur_fr}</valuemax>')
            lines.append('                  <value>0</value>')
            for (wh, val, tag_name) in gd_kf:
                lines.append('                  <keyframe>')
                lines.append(f'                    <when>{wh}</when>')
                lines.append(f'                    <value>{val}</value>')
                lines.append('                    <speedvirtualkf>TRUE</speedvirtualkf>')
                lines.append(f'                    <{tag_name}>TRUE</{tag_name}>')
                lines.append('                  </keyframe>')
            lines.append('                  <interpolation>')
            lines.append('                    <name>FCPCurve</name>')
            lines.append('                  </interpolation>')
            lines.append('                </parameter>')
            lines.append('              </effect>')
            lines.append('            </filter>')

        lines.append('          </clipitem>')

    # 影片軌：依 lane 分組，每個 lane 一條 track
    # lane 數值由小到大（lane=1 是主軌，lane=2 是疊圖軌 …）
    video_lanes = sorted({c.get('lane', '1') for c in video_clips},
                         key=lambda x: int(x) if x.lstrip('-').isdigit() else 1)
    for lane_key in video_lanes:
        lane_clips = sorted(
            [c for c in video_clips if c.get('lane', '1') == lane_key],
            key=lambda c: c['tl_in'])
        if not lane_clips:
            continue
        lines.append('        <track>')
        for clip in lane_clips:
            emit_video_clipitem(clip)
        lines.append('        </track>')

    lines.append('      </video>')

    # 音訊軌道：依 lane 分組，每個 lane 一條 track
    if audio_clips:
        # 收集所有 lane，依 lane 數值排序（負數 lane 先輸出）
        lanes_order = sorted({c.get('lane', '0') for c in audio_clips},
                             key=lambda x: int(x) if x.lstrip('-').isdigit() else 0)
        lines.append('      <audio>')
        clip_counter = [0]

        for lane_key in lanes_order:
            lane_clips = [c for c in audio_clips if c.get('lane', '0') == lane_key]
            if not lane_clips:
                continue
            lines.append('        <track>')

            for clip in sorted(lane_clips, key=lambda c: c['tl_in']):
                clip_counter[0] += 1
                i = clip_counter[0]
                aid = clip['asset_id']
                asset = assets[aid]
                filename = os.path.basename(asset['path'])
                clip_dur_fr = fr(clip['tl_out'] - clip['tl_in'])
                in_fr = fr(clip['src_in'])
                out_fr = fr(clip['src_out'])
                start_fr = fr(clip['tl_in'])
                end_fr = fr(clip['tl_out'])

                lines.append(f'          <clipitem id="audioclip-{i}">')
                lines.append(f'            <name>{filename}</name>')
                lines.append(f'            <duration>{clip_dur_fr}</duration>')
                lines.append(f'            {rate_elem()}')
                lines.append(f'            <in>{in_fr}</in>')
                lines.append(f'            <out>{out_fr}</out>')
                lines.append(f'            <start>{start_fr}</start>')
                lines.append(f'            <end>{end_fr}</end>')

                if aid in seen_files:
                    lines.append(f'            <file id="{seen_files[aid]}"/>')
                else:
                    file_id = f'file-{len(seen_files)+1}'
                    seen_files[aid] = file_id
                    asset_dur_fr = fr(asset['duration'])
                    pathurl = 'file://' + asset['path'].replace(' ', '%20')
                    lines.append(f'            <file id="{file_id}">')
                    lines.append(f'              <name>{filename}</name>')
                    lines.append(f'              <pathurl>{pathurl}</pathurl>')
                    lines.append(f'              {rate_elem()}')
                    lines.append(f'              <duration>{asset_dur_fr}</duration>')
                    lines.append('              <media>')
                    lines.append('                <audio>')
                    lines.append('                  <channelcount>2</channelcount>')
                    lines.append('                </audio>')
                    lines.append('              </media>')
                    lines.append('            </file>')

                lines.append('          </clipitem>')

            lines.append('        </track>')
        lines.append('      </audio>')

    lines.append('    </media>')
    lines.append('  </sequence>')
    lines.append('</xmeml>')
    return '\n'.join(lines)


def convert_to_xmeml(xml_path, out_xml_path, log):
    """FCPXML → XMEML 主轉換函式。"""
    result = _parse_fcpxml_clips(xml_path, log)
    if result is None:
        return False

    seq_name, seq_duration, video_clips, audio_clips, assets, width, height, seq_fps = result

    if not video_clips:
        log('❌ 找不到任何影片 clip')
        return False

    log(f'找到 {len(video_clips)} 個影片 clip，{len(audio_clips)} 個音訊 clip')
    log('')

    # 讀取每個影片檔案的嵌入 TC（音訊不需要 TC）
    unique_video_assets = {c['asset_id'] for c in video_clips}
    file_tcs = {}
    for aid in unique_video_assets:
        asset = assets[aid]
        path = asset['path']
        name = asset['name']
        if not os.path.exists(path):
            log(f'  ⚠ 找不到檔案：{name}')
            file_tcs[aid] = None
            continue
        info = get_tc_info(path)
        if info:
            tc_str, elapsed = info
            log(f'  ✓ {name}  TC={tc_str}')
            file_tcs[aid] = info
        else:
            log(f'  ⚠ {name}  無法讀取 TC，改用 00;00;00;00')
            file_tcs[aid] = None

    log('')
    log('生成 FCP7 XML...')
    xmeml = _build_xmeml(seq_name, seq_duration, video_clips, audio_clips, assets, file_tcs, width, height, seq_fps)

    try:
        with open(out_xml_path, 'w', encoding='utf-8') as f:
            f.write(xmeml)
    except OSError as e:
        log(f'❌ 寫出失敗：{e}')
        return False

    log(f'✅ 完成！已輸出：')
    log(f'   {out_xml_path}')
    log('')
    log('→ 在 DaVinci Resolve 中：')
    log('   File → Import → Timeline... → 選擇這個 .xml 檔')
    return True


def run_mode_d(raw_path, log):
    """執行 FCPXML → XMEML 轉換。"""
    paths = _paths(raw_path, '_placeholder')
    if not paths:
        log('❌ 不支援的格式')
        return
    xml_path = paths['xml']
    if not os.path.exists(xml_path):
        log('❌ 找不到 Info.fcpxml')
        return

    # 輸出路徑：同一層，副檔名改為 _fcp7.xml
    stem = paths['stem']
    out_xml = stem + '_fcp7.xml'

    log('─' * 44)
    log('模式 D：轉換為 FCP7 XML（DaVinci 直接匯入）')
    log(f'輸出：{os.path.basename(out_xml)}')
    log('')

    def task():
        convert_to_xmeml(xml_path, out_xml, log)

    threading.Thread(target=task, daemon=True).start()


# ── 模式 C：DaVinci 腳本 ─────────────────────────────────────────────────────

DAVINCI_SCRIPT_TEMPLATE = '''\
# =============================================================
# FCPXML TC 修正腳本 — 貼進 DaVinci Script Console 執行
# 將媒體池中所有影片 clip 的起始 TC 設為 00:00:00:00
# =============================================================

import sys

# 連接 DaVinci（在 Console 中 bmd 已存在；外部執行時走 import）
try:
    resolve = bmd.scriptapp("Resolve")
except NameError:
    sys.path.insert(0, "/Library/Application Support/Blackmagic Design"
                        "/DaVinci Resolve/Developer/Scripting/Modules/")
    import DaVinciResolveScript as _dvr
    resolve = _dvr.scriptapp("Resolve")

if not resolve:
    print("❌ 找不到 DaVinci Resolve，請確認程式已開啟")
    sys.exit(1)

project = resolve.GetProjectManager().GetCurrentProject()
if not project:
    print("❌ 找不到開啟的專案，請先載入 FCPXML 專案")
    sys.exit(1)

print(f"專案：{project.GetName()}")

media_pool = project.GetMediaPool()

def fix_folder(folder, fixed=0):
    clips = folder.GetClipList() or []
    for clip in clips:
        props = clip.GetClipProperty() or {}
        t = props.get("Type", "")
        if "Video" not in t and "video" not in t:
            continue
        tc = props.get("Start TC", "").replace(";", ":")
        if tc == "00:00:00:00" or tc == "":
            continue
        clip.SetClipProperty("Start TC", "00:00:00:00")
        fixed += 1
        print(f"  ✓ {props.get('File Name', '?')}  {tc} → 00:00:00:00")
    for sub in folder.GetSubFolderList() or []:
        fixed = fix_folder(sub, fixed)
    return fixed

total = fix_folder(media_pool.GetRootFolder())
print(f"\\n完成！共修正 {total} 個 clip 的 TC")
print("請重新整理時間軸（Ctrl+Z 再 Ctrl+Y 或重開專案）確認效果")
'''

def generate_davinci_script(xml_path=None, log=None):
    """產生 DaVinci 修正腳本，回傳腳本文字。"""
    return DAVINCI_SCRIPT_TEMPLATE

def run_mode_c(raw_path, log, root_widget):
    """產生並嘗試執行 DaVinci 腳本。"""
    paths = _paths(raw_path, '_placeholder')
    if paths:
        xml_path = paths['xml']
        assets = get_video_assets(xml_path) if os.path.exists(xml_path) else []
    else:
        assets = []

    script = generate_davinci_script(log=log)

    log('─' * 44)
    log('模式 C：DaVinci 腳本自動化（零磁碟空間）')
    log('')

    if assets:
        log(f'FCPXML 內有 {len(assets)} 個影片素材：')
        for name, fp in assets:
            exists = '✓' if os.path.exists(fp) else '⚠'
            log(f'  {exists} {name}')
        log('')

    # 嘗試直接連接 DaVinci（需要 DaVinci 正在運行）
    log('嘗試直接連接 DaVinci Resolve...')

    def try_connect_and_run():
        try:
            import sys as _sys, importlib
            for p in [DAVINCI_SCRIPT_PATH,
                      "/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/"]:
                if p not in _sys.path:
                    _sys.path.insert(0, p)
            dvr = importlib.import_module('DaVinciResolveScript')
            resolve = dvr.scriptapp("Resolve")
            if not resolve:
                raise RuntimeError("DaVinci 未回應")

            project = resolve.GetProjectManager().GetCurrentProject()
            if not project:
                raise RuntimeError("找不到開啟的專案")

            log(f'✅ 已連接 DaVinci！專案：{project.GetName()}')
            log('正在修正媒體池 TC...')

            mp = project.GetMediaPool()

            def fix_folder(folder, count=0):
                for clip in folder.GetClipList() or []:
                    props = clip.GetClipProperty() or {}
                    t = props.get("Type", "")
                    if "Video" not in t and "video" not in t:
                        continue
                    tc = props.get("Start TC", "").replace(";", ":")
                    if tc == "00:00:00:00" or tc == "":
                        continue
                    clip.SetClipProperty("Start TC", "00:00:00:00")
                    count += 1
                    log(f'  ✓ {props.get("File Name", "?")}  {tc} → 00:00:00:00')
                for sub in folder.GetSubFolderList() or []:
                    count = fix_folder(sub, count)
                return count

            total = fix_folder(mp.GetRootFolder())
            log(f'\n✅ 完成！共修正 {total} 個 clip 的 TC')
            log('→ 在 DaVinci 中重新整理時間軸確認效果')

        except Exception as e:
            log(f'⚠️  無法直接連接 DaVinci：{e}')
            log('')
            log('請改用手動腳本方式：')
            log('─' * 44)
            log('步驟：')
            log('  1. 在 DaVinci Resolve 中開啟你的專案')
            log('  2. 匯入這份 .fcpxmld（若尚未匯入）')
            log('  3. 點選下方「複製腳本」按鈕')
            log('  4. 開啟 DaVinci 選單：Workspace → Scripts → Console')
            log('  5. 在 Console 中貼上腳本並按 Enter')
            log('  6. 腳本會自動把所有影片 clip TC 改為 00:00:00:00')
            log('')
            log('這與你現在手動改 TC 的效果完全相同，只是自動批次執行。')

            # 把腳本複製到剪貼簿
            root_widget.after(0, lambda: _copy_script_to_clipboard(root_widget, script, log))

    threading.Thread(target=try_connect_and_run, daemon=True).start()

def _copy_script_to_clipboard(root_widget, script, log):
    root_widget.clipboard_clear()
    root_widget.clipboard_append(script)
    log('\n📋 腳本已複製到剪貼簿，貼進 DaVinci Console 即可執行。')


# ── 模式 B：重新封裝媒體 ──────────────────────────────────────────────────────

def remux_reset_tc(src, dst, log):
    """移除 RTMD/TC 軌道，產生無 TC 的副本。不重新編碼。"""
    if os.path.exists(dst):
        log('  ↩ 副本已存在，跳過')
        return True
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    cmd = [FFMPEG, '-i', src, '-map', '0:v', '-map', '0:a', '-c', 'copy', '-y', dst]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=600)
        if result.returncode == 0:
            return True
        log(f'  ❌ {result.stderr.decode(errors="replace")[-150:]}')
        return False
    except subprocess.TimeoutExpired:
        log('  ❌ 超時')
        return False
    except Exception as e:
        log(f'  ❌ {e}')
        return False

def fix_remux(xml_path, media_out_dir, log):
    try:
        tree = ET.parse(xml_path)
    except ET.ParseError as e:
        log(f'❌ XML 解析錯誤：{e}')
        return None

    root = tree.getroot()
    resources = root.find('resources')
    if resources is None:
        log('❌ 找不到 <resources>')
        return None

    assets = []
    for asset in resources.findall('asset'):
        if asset.get('hasVideo', '0') != '1':
            continue
        mr = asset.find('media-rep')
        if mr is None:
            continue
        src = mr.get('src', '')
        if not src.startswith('file://'):
            continue
        assets.append((asset, mr, unquote(src[7:])))

    if not assets:
        log('❌ 找不到影片素材')
        return None

    log(f'找到 {len(assets)} 個影片素材\n')
    ok = 0
    for asset, mr, src_path in assets:
        name = asset.get('name', os.path.basename(src_path))
        log(f'🎬 {name}')
        if not os.path.exists(src_path):
            log(f'  ⚠️  找不到：{src_path}')
            continue
        dst = os.path.join(media_out_dir, os.path.basename(src_path))
        if remux_reset_tc(src_path, dst, log):
            mr.set('src', 'file://' + quote(dst, safe='/:@'))
            bm = mr.find('bookmark')
            if bm is not None:
                mr.remove(bm)
            log('  ✅ 完成')
            ok += 1
        else:
            log('  ⚠️  失敗，路徑不變')

    if ok == 0:
        log('\n❌ 沒有素材成功處理')
        return None

    log(f'\n✅ {ok}/{len(assets)} 個素材已處理')
    return tree


# ── 寫出 FCPXML ──────────────────────────────────────────────────────────────

def write_fcpxml(tree, out_path):
    try:
        ET.indent(tree, space='    ')
    except AttributeError:
        pass
    header = '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n\n'
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write(header + ET.tostring(tree.getroot(), encoding='unicode'))


# ── 路徑計算 ─────────────────────────────────────────────────────────────────

def _paths(raw_path, suffix):
    p = os.path.abspath(raw_path.strip().strip('{}').strip('"'))
    if os.path.isdir(p):
        xml = os.path.join(p, 'Info.fcpxml')
        base = p.rstrip('/')
        stem = base[:-8] if base.endswith('.fcpxmld') else base
        out_pkg  = stem + suffix + '.fcpxmld'
        out_xml  = os.path.join(out_pkg, 'Info.fcpxml')
        media_dir = stem + '_media'
    elif p.endswith('.fcpxml'):
        xml = p
        stem = p[:-7]
        out_pkg   = None
        out_xml   = stem + suffix + '.fcpxml'
        media_dir = stem + '_media'
    else:
        return None
    return {'input': p, 'xml': xml, 'out_pkg': out_pkg,
            'out_xml': out_xml, 'media_dir': media_dir, 'stem': stem}


def run_mode_b(raw_path, log):
    paths = _paths(raw_path, '_remux')
    if not paths:
        log('❌ 不支援的格式')
        return
    if not os.path.exists(paths['xml']):
        log('❌ 找不到 Info.fcpxml')
        return

    log('─' * 44)
    log('模式 B：重新封裝媒體（需要額外磁碟空間）')
    log(f'輸出：{os.path.basename(paths["out_pkg"] or paths["out_xml"])}')
    log(f'媒體：{paths["media_dir"]}\n')

    tree = fix_remux(paths['xml'], paths['media_dir'], log)
    if tree is None:
        return

    if paths['out_pkg']:
        os.makedirs(paths['out_pkg'], exist_ok=True)
    write_fcpxml(tree, paths['out_xml'])
    log(f'\n💾 {paths["out_xml"]}')
    log(f'媒體副本放在：{paths["media_dir"]}')
    log('\n→ 把輸出的 .fcpxmld 拖進 DaVinci，素材需保留在媒體資料夾。')


# ── GUI ──────────────────────────────────────────────────────────────────────

class App:
    def __init__(self):
        self.root = TkinterDnD.Tk() if HAS_DND else tk.Tk()
        self.root.title('FCPXML TC 修正工具')
        self.root.geometry('620x700')
        self.root.resizable(False, False)
        self._pending = None
        self._script_text = DAVINCI_SCRIPT_TEMPLATE
        self._build_ui()

    def _build_ui(self):
        r = self.root

        tk.Label(r, text='FCPXML TC 修正工具',
                 font=('Helvetica', 17, 'bold')).pack(pady=(18, 2))
        tk.Label(r, text='FCP → DaVinci 時間碼自動修正',
                 font=('Helvetica', 11), fg='#666').pack(pady=(0, 10))

        # 拖曳區
        drop = tk.Frame(r, bg='#dce8fb', bd=2, relief='solid', width=560, height=80)
        drop.pack(padx=30, pady=(0, 16), fill='x')
        drop.pack_propagate(False)
        lbl = tk.Label(drop, text='將 .fcpxmld 拖曳至此',
                       bg='#dce8fb', font=('Helvetica', 14), fg='#2563eb')
        lbl.place(relx=.5, rely=.5, anchor='center')

        if HAS_DND:
            for w in (drop, lbl):
                w.drop_target_register(DND_FILES)
                w.dnd_bind('<<Drop>>', self._on_drop)

        # 主要按鈕 D：轉換為 FCP7 XML
        self.btn_d = tk.Button(
            r,
            text='轉換為 FCP7 XML（DaVinci 直接匯入）',
            font=('Helvetica', 14, 'bold'), bg='#2563eb', fg='white',
            activebackground='#1d4ed8', activeforeground='white',
            relief='flat', padx=16, pady=12,
            command=self._run_d, state='disabled')
        self.btn_d.pack(padx=30, fill='x')

        tk.Label(r,
                 text='不需要 DaVinci 開著 ‧ 用 ffprobe 讀取嵌入 TC ‧ 輸出 .xml 再匯入 DaVinci',
                 font=('Helvetica', 10), fg='#888').pack(pady=(4, 8))

        # 分隔線
        tk.Frame(r, height=1, bg='#ddd').pack(fill='x', padx=30)

        # 主要按鈕 C：連接 DaVinci
        self.btn_c = tk.Button(
            r,
            text='修正 TC（連接 DaVinci）',
            font=('Helvetica', 12), bg='#16a34a', fg='white',
            activebackground='#15803d', activeforeground='white',
            relief='flat', padx=16, pady=9,
            command=self._run_c, state='disabled')
        self.btn_c.pack(padx=30, fill='x', pady=(8, 0))

        tk.Label(r,
                 text='請先在 DaVinci 中開啟該 FCPXML 專案，再按此按鈕',
                 font=('Helvetica', 10), fg='#888').pack(pady=(4, 0))

        # 工具列
        toolbar = tk.Frame(r)
        toolbar.pack(padx=30, fill='x', pady=(14, 0))
        tk.Button(toolbar, text='選擇檔案…', font=('Helvetica', 10),
                  command=self._pick).pack(side='left')
        tk.Button(toolbar, text='清除', font=('Helvetica', 10),
                  command=self._clear).pack(side='right')

        # 記錄
        self.log_w = scrolledtext.ScrolledText(
            r, font=('Menlo', 11), height=11, state='disabled',
            bg='#1c1c1c', fg='#e0e0e0', insertbackground='white',
            relief='flat', borderwidth=0)
        self.log_w.pack(padx=30, pady=(8, 16), fill='both', expand=True)

        # 啟動狀態
        dvr_mod = os.path.isfile(os.path.join(DAVINCI_SCRIPT_PATH, 'DaVinciResolveScript.py'))
        self._write(f'{"✓" if dvr_mod else "⚠"}  DaVinci API：{"就緒" if dvr_mod else "未偵測到"}')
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
        self.btn_c.configure(state='normal')
        self.btn_d.configure(state='normal')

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

    def _copy_script(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self._script_text)
        self._write('📋 DaVinci 腳本已複製到剪貼簿')
        self._write('→ 貼進 DaVinci 選單：Workspace → Scripts → Console')

    def _run_d(self):
        if not self._pending:
            return
        self.btn_d.configure(state='disabled')
        self.btn_c.configure(state='disabled')
        path = self._pending

        def done():
            self.btn_d.configure(state='normal')
            self.btn_c.configure(state='normal')

        def task():
            run_mode_d(path, self._write)
            self.root.after(0, done)

        threading.Thread(target=task, daemon=True).start()

    def _run_c(self):
        if not self._pending:
            return
        self.btn_c.configure(state='disabled')
        self.btn_d.configure(state='disabled')
        path = self._pending

        def done():
            self.btn_c.configure(state='normal')
            self.btn_d.configure(state='normal')

        def task():
            run_mode_c(path, self._write, self.root)
            self.root.after(0, done)

        threading.Thread(target=task, daemon=True).start()

    def run(self):
        self.root.mainloop()


if __name__ == '__main__':
    App().run()
