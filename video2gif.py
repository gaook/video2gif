"""
═════════════════════════════════════════════════════════════════════
  视频转 GIF 工具 (Video to GIF Converter)
  ─────────────────────────────
  基于 FFmpeg 的视频转 GIF 命令行工具，支持 Android 设备录制的
  主流视频格式，使用两遍调色板优化生成高质量 GIF。

  支持格式:
    MP4 (H.264 / H.265 / AV1), 3GP, WebM (VP8 / VP9), MKV, MOV

  用法示例:
    python3 video2gif.py input.mp4                 # 基本转换
    python3 video2gif.py input.mp4 -o out.gif      # 指定输出
    python3 video2gif.py input.mp4 -s 5 -d 3       # 第5秒开始截3秒
    python3 video2gif.py input.mp4 -w 320 --fps 10 # 宽320, 10fps
    python3 video2gif.py input.mp4 -q high         # 高质量
    python3 video2gif.py --test                    # 下载测试视频演示
    python3 video2gif.py --info input.mp4          # 显示视频信息

  测试视频:
    Big Buck Bunny — Blender Foundation
    Creative Commons Attribution 3.0 许可证
═════════════════════════════════════════════════════════════════════
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request

# ─── 支持的视频格式 ────────────────────────────────────────────────────────────
SUPPORTED_EXTS = {'.mp4', '.3gp', '.webm', '.mkv', '.mov', '.avi', '.m4v', '.ts'}

# ─── 质量预设 (dither 算法) ───────────────────────────────────────────────────
QUALITY_PRESETS = {
    'low':    {'dither': 'bayer:bayer_scale=5', 'stats_mode': 'single'},
    'medium': {'dither': 'sierra2_4a',          'stats_mode': 'diff'},
    'high':   {'dither': 'floyd_steinberg',     'stats_mode': 'full'},
}

# ─── 测试视频 URL (Google Sample Videos, Blender Foundation CC-BY-3.0) ────────
TEST_VIDEO_URL = (
    "https://commondatastorage.googleapis.com/gtv-videos-bucket/"
    "sample/ForBiggerMeltdowns.mp4"
)
TEST_VIDEO_FILENAME = "for_bigger_meltdowns_test.mp4"


# =============================================================================
#  FFmpeg / FFprobe 检测
# =============================================================================

def _find_binary(name: str) -> str:
    """查找可执行文件路径，未找到则退出"""
    path = shutil.which(name)
    if path is None:
        print(f"[错误] 未找到 {name}，请先安装 FFmpeg:")
        print("  macOS:   brew install ffmpeg")
        print("  Ubuntu:  sudo apt install ffmpeg")
        print("  Windows: https://ffmpeg.org/download.html")
        sys.exit(1)
    return path


FFMPEG = None
FFPROBE = None


def _ensure_ffmpeg():
    """延迟初始化 FFmpeg 路径"""
    global FFMPEG, FFPROBE
    if FFMPEG is None:
        FFMPEG = _find_binary("ffmpeg")
        FFPROBE = _find_binary("ffprobe")


# =============================================================================
#  视频信息探测
# =============================================================================

def get_video_info(filepath: str) -> dict:
    """使用 ffprobe 获取视频元数据"""
    _ensure_ffmpeg()
    cmd = [
        FFPROBE, '-v', 'quiet',
        '-print_format', 'json',
        '-show_format', '-show_streams',
        filepath
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"[错误] 无法读取视频信息: {filepath}")
        print(result.stderr)
        sys.exit(1)
    return json.loads(result.stdout)


def print_video_info(filepath: str):
    """打印视频详细信息"""
    info = get_video_info(filepath)

    fmt = info.get('format', {})
    print(f"\n{'═' * 50}")
    print(f"  文件: {os.path.basename(filepath)}")
    print(f"{'─' * 50}")
    print(f"  格式:     {fmt.get('format_long_name', '未知')}")
    duration = float(fmt.get('duration', 0))
    print(f"  时长:     {duration:.1f} 秒 ({_format_time(duration)})")
    size_mb = int(fmt.get('size', 0)) / (1024 * 1024)
    print(f"  文件大小: {size_mb:.2f} MB")

    for stream in info.get('streams', []):
        codec_type = stream.get('codec_type', '')
        if codec_type == 'video':
            w = stream.get('width', '?')
            h = stream.get('height', '?')
            codec = stream.get('codec_name', '未知')
            fps_str = stream.get('r_frame_rate', '0/1')
            try:
                num, den = fps_str.split('/')
                fps = int(num) / int(den)
            except (ValueError, ZeroDivisionError):
                fps = 0
            print(f"  视频流:   {codec.upper()} {w}×{h} @ {fps:.1f}fps")
        elif codec_type == 'audio':
            codec = stream.get('codec_name', '未知')
            sr = stream.get('sample_rate', '?')
            ch = stream.get('channels', '?')
            print(f"  音频流:   {codec.upper()} {sr}Hz {ch}声道")
    print(f"{'═' * 50}\n")


def _get_duration(filepath: str) -> float:
    """获取视频时长（秒）"""
    info = get_video_info(filepath)
    return float(info.get('format', {}).get('duration', 0))


def _format_time(seconds: float) -> str:
    """格式化时间为 mm:ss"""
    m, s = divmod(int(seconds), 60)
    return f"{m:02d}:{s:02d}"


# =============================================================================
#  视频转 GIF 核心逻辑
# =============================================================================

def video_to_gif(
    input_path: str,
    output_path: str,
    start: float = 0,
    duration: float | None = None,
    width: int = 480,
    fps: int = 12,
    quality: str = 'medium',
):
    """
    使用 FFmpeg 两遍调色板法将视频转为 GIF。

    第一遍: 分析视频生成最优 256 色调色板
    第二遍: 使用调色板编码 GIF，保留更多颜色细节

    参数:
        input_path:  输入视频路径
        output_path: 输出 GIF 路径
        start:       起始时间（秒）
        duration:    截取时长（秒），None 表示到视频结束
        width:       输出宽度（像素），-1 保持原始
        fps:         GIF 帧率
        quality:     质量预设 (low / medium / high)
    """
    _ensure_ffmpeg()

    # 检查输入文件
    if not os.path.isfile(input_path):
        print(f"[错误] 文件不存在: {input_path}")
        sys.exit(1)

    ext = os.path.splitext(input_path)[1].lower()
    if ext not in SUPPORTED_EXTS:
        print(f"[警告] 不常见的格式 '{ext}'，尝试转换...")

    preset = QUALITY_PRESETS.get(quality, QUALITY_PRESETS['medium'])

    # 构建滤镜链
    scale_filter = f"scale={width}:-1:flags=lanczos" if width > 0 else "null"
    filters = f"fps={fps},{scale_filter}"

    # 时间参数
    time_args = []
    if start > 0:
        time_args += ['-ss', str(start)]
    if duration is not None:
        time_args += ['-t', str(duration)]

    # 获取视频总时长用于进度计算
    total_duration = _get_duration(input_path)
    if duration is not None:
        effective_duration = min(duration, total_duration - start)
    else:
        effective_duration = total_duration - start

    print(f"\n{'─' * 50}")
    print(f"  输入: {os.path.basename(input_path)}")
    print(f"  输出: {os.path.basename(output_path)}")
    print(f"  参数: {width}px 宽, {fps}fps, 质量={quality}")
    if start > 0 or duration is not None:
        end_time = start + (duration if duration else total_duration - start)
        print(f"  截取: {_format_time(start)} → {_format_time(end_time)}")
    print(f"{'─' * 50}")

    # 临时调色板文件
    palette_path = tempfile.mktemp(suffix='_palette.png')

    try:
        # ── 第一遍: 生成调色板 ─────────────────────────────────────────────
        print("\n[1/2] 生成调色板...")
        cmd_palette = [
            FFMPEG, '-y',
            *time_args,
            '-i', input_path,
            '-vf', f"{filters},palettegen=stats_mode={preset['stats_mode']}",
            '-frames:v', '1',
            palette_path
        ]
        result = subprocess.run(
            cmd_palette, capture_output=True, text=True
        )
        if result.returncode != 0:
            print(f"[错误] 调色板生成失败:")
            print(result.stderr[-500:] if len(result.stderr) > 500 else result.stderr)
            sys.exit(1)
        print("      调色板生成完成 ✓")

        # ── 第二遍: 应用调色板生成 GIF ─────────────────────────────────────
        print("[2/2] 编码 GIF...")
        cmd_gif = [
            FFMPEG, '-y',
            *time_args,
            '-i', input_path,
            '-i', palette_path,
            '-lavfi', f"{filters} [x]; [x][1:v] paletteuse=dither={preset['dither']}",
            '-loop', '0',
            '-progress', 'pipe:1',
            output_path
        ]
        proc = subprocess.Popen(
            cmd_gif, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )

        # 解析进度
        last_pct = -1
        for line in proc.stdout:
            if line.startswith('out_time_ms='):
                try:
                    us = int(line.split('=')[1].strip())
                    current = us / 1_000_000
                    pct = min(int(current / effective_duration * 100), 100) if effective_duration > 0 else 0
                    if pct != last_pct and pct % 5 == 0:
                        bar = '█' * (pct // 5) + '░' * (20 - pct // 5)
                        print(f"\r      [{bar}] {pct}%", end='', flush=True)
                        last_pct = pct
                except (ValueError, IndexError):
                    pass

        proc.wait()
        print(f"\r      [{'█' * 20}] 100%")

        if proc.returncode != 0:
            stderr = proc.stderr.read()
            print(f"[错误] GIF 编码失败:")
            print(stderr[-500:] if len(stderr) > 500 else stderr)
            sys.exit(1)

    finally:
        # 清理临时调色板
        if os.path.exists(palette_path):
            os.remove(palette_path)

    # 输出结果统计
    gif_size = os.path.getsize(output_path) / (1024 * 1024)
    print(f"\n  转换完成!")
    print(f"  文件: {output_path}")
    print(f"  大小: {gif_size:.2f} MB")
    print()


# =============================================================================
#  测试模式
# =============================================================================

def run_test():
    """下载测试视频并执行转换演示"""
    print("\n═══════════════════════════════════════════════════")
    print("  视频转 GIF 测试模式")
    print("  测试视频: Big Buck Bunny (CC-BY-3.0)")
    print("  来源: Blender Foundation")
    print("═══════════════════════════════════════════════════")

    video_path = os.path.join(tempfile.gettempdir(), TEST_VIDEO_FILENAME)

    # 下载测试视频
    if not os.path.exists(video_path):
        print(f"\n[下载] 正在下载测试视频...")
        try:
            req = urllib.request.Request(
                TEST_VIDEO_URL,
                headers={'User-Agent': 'Mozilla/5.0 (video2gif test)'}
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                total = int(resp.headers.get('Content-Length', 0))
                downloaded = 0
                with open(video_path, 'wb') as f:
                    while True:
                        chunk = resp.read(8192)
                        if not chunk:
                            break
                        f.write(chunk)
                        downloaded += len(chunk)
                        if total > 0:
                            pct = int(downloaded / total * 100)
                            bar = '█' * (pct // 5) + '░' * (20 - pct // 5)
                            print(f"\r       [{bar}] {pct}% ({downloaded // 1024}KB)", end='', flush=True)
            print(f"\r       下载完成 ({downloaded // 1024}KB)                    ")
        except Exception as e:
            print(f"\n[错误] 下载失败: {e}")
            print("  请检查网络连接，或手动下载视频后使用:")
            print(f"  python3 video2gif.py <视频文件>")
            sys.exit(1)
    else:
        print(f"\n[缓存] 使用已下载的测试视频: {video_path}")

    # 显示视频信息
    print_video_info(video_path)

    # 执行三种质量的转换对比
    output_dir = tempfile.gettempdir()

    for q in ['low', 'medium', 'high']:
        out = os.path.join(output_dir, f"test_{q}.gif")
        video_to_gif(
            video_path, out,
            start=0, duration=5,
            width=320, fps=10, quality=q,
        )

    print("═══════════════════════════════════════════════════")
    print("  测试完成! 三种质量对比:")
    for q in ['low', 'medium', 'high']:
        out = os.path.join(output_dir, f"test_{q}.gif")
        if os.path.exists(out):
            size = os.path.getsize(out) / 1024
            print(f"    {q:6s} → {size:.0f} KB  ({out})")
    print("═══════════════════════════════════════════════════\n")


# =============================================================================
#  命令行入口
# =============================================================================

def main():
    parser = argparse.ArgumentParser(
        description='视频转 GIF 工具 — 支持 Android 设备录制的主流视频格式',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  %(prog)s input.mp4                     基本转换
  %(prog)s input.mp4 -o out.gif          指定输出路径
  %(prog)s input.mp4 -s 5 -d 3          从第5秒截取3秒
  %(prog)s input.mp4 -w 320 --fps 10    宽320px, 10fps
  %(prog)s input.mp4 -q high            高质量模式
  %(prog)s --test                        下载测试视频演示
  %(prog)s --info input.mp4             显示视频信息

支持格式: MP4, 3GP, WebM, MKV, MOV, AVI, M4V, TS
        """,
    )
    parser.add_argument('input', nargs='?', help='输入视频文件路径')
    parser.add_argument('-o', '--output', help='输出 GIF 文件路径')
    parser.add_argument('-s', '--start', type=float, default=0, help='起始时间（秒），默认 0')
    parser.add_argument('-d', '--duration', type=float, default=None, help='截取时长（秒），默认全部')
    parser.add_argument('-w', '--width', type=int, default=480, help='输出宽度（像素），-1 保持原始，默认 480')
    parser.add_argument('--fps', type=int, default=12, help='GIF 帧率，默认 12')
    parser.add_argument('-q', '--quality', choices=['low', 'medium', 'high'], default='medium',
                        help='质量预设: low(小文件) / medium(均衡) / high(高质量)，默认 medium')
    parser.add_argument('--test', action='store_true', help='下载测试视频并演示转换')
    parser.add_argument('--info', action='store_true', help='显示视频详细信息')

    args = parser.parse_args()

    # 测试模式
    if args.test:
        run_test()
        return

    # 需要输入文件的模式
    if not args.input:
        parser.print_help()
        print("\n[提示] 使用 --test 可下载测试视频体验功能")
        sys.exit(1)

    # 信息模式
    if args.info:
        print_video_info(args.input)
        return

    # 生成默认输出路径
    if args.output is None:
        base = os.path.splitext(args.input)[0]
        args.output = f"{base}.gif"

    # 执行转换
    video_to_gif(
        input_path=args.input,
        output_path=args.output,
        start=args.start,
        duration=args.duration,
        width=args.width,
        fps=args.fps,
        quality=args.quality,
    )


if __name__ == '__main__':
    main()
