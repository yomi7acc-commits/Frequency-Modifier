"""
外部デバイス（スマホなど）で流すためのテスト音源を書き出す。

ループ再生したときに継ぎ目で波形が途切れると、それ自体がクリックとして記録されてしまう。
そこでファイルの長さを「サイン波がちょうど整数周期で終わる長さ」にそろえ、
最後のサンプルの次が最初のサンプルに滑らかにつながるようにしている。
"""

from fractions import Fraction
from math import gcd
from typing import Tuple

import numpy as np
import soundfile as sf


def plan_tone(freq: float, fs: int) -> Tuple[float, int]:
    """
    周波数を 0.1 Hz 単位に丸め、整数周期がぴったり収まる最短のサンプル数（1周期の塊）を返す。
    例: 1000 Hz / 48 kHz → 48 サンプル（1周期）、1000 Hz / 44.1 kHz → 441 サンプル（10周期）
    """
    f10 = max(1, int(round(freq * 10)))
    period = (fs * 10) // gcd(fs * 10, f10)
    return f10 / 10.0, period


def export_tone(path: str, freq: float, level_db: float, minutes: float, fs: int = 48000) -> float:
    """
    サイン波をステレオ（左右同じ）で書き出す。形式は拡張子（.wav / .flac）で決まる。
    戻り値は実際に書き出した周波数（0.1 Hz 単位に丸めたもの）。
    """
    if level_db > 0:
        raise ValueError("レベルは 0 dBFS 以下にしてください")
    f, period = plan_tone(freq, fs)
    if not 20 <= f < fs / 2 * 0.9:
        raise ValueError(f"周波数 {f} Hz はサンプリング周波数 {fs} Hz では書き出せません")

    amp = 10 ** (level_db / 20.0)
    cycles = Fraction(int(round(f * 10)), 10) * period / fs     # 1つの塊に入る周期数（整数）
    n = np.arange(period)
    table = (amp * np.sin(2 * np.pi * float(cycles) * n / period)).astype(np.float32)

    total_periods = max(1, int(round(minutes * 60 * fs / period)))
    chunk_periods = max(1, (10 * fs) // period)                 # 10 秒ぶんずつ書く（メモリを食わないため）
    chunk = np.tile(table, chunk_periods)
    stereo = np.column_stack([chunk, chunk])

    fmt = "FLAC" if path.lower().endswith(".flac") else "WAV"
    with sf.SoundFile(path, "w", samplerate=fs, channels=2, format=fmt, subtype="PCM_16") as out:
        left = total_periods
        while left > 0:
            k = min(left, chunk_periods)
            out.write(stereo[: k * period])
            left -= k
    return f


def default_file_name(freq: float, level_db: float, minutes: float, fs: int, ext: str) -> str:
    f, _ = plan_tone(freq, fs)
    f_txt = f"{f:g}".replace(".", "p")
    return f"sine_{f_txt}Hz_{level_db:g}dBFS_{minutes:g}min_{fs // 1000 if fs % 1000 == 0 else fs / 1000:g}k.{ext}"
