"""
合成した録音（サイン波 + カプラーの雑音 + 歪み + クリック）で、検出と保存を確かめる。
実行: python -m unittest discover -s tests   （iem_noise_monitor フォルダで）
"""
import csv
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from detector import DetectorConfig, SignalAnalyzer  # noqa: E402
from engine import MonitorSettings, Processor, noise_file_name  # noqa: E402

FS = 48000
F = 1000.0


def make_recording(seconds, on_ranges, clicks, seed=0):
    """on_ranges: 信号が出ている区間 [(開始秒, 終了秒)]、clicks: [(秒, 振幅)]"""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * FS)) / FS
    f_rec = F * (1 + 50e-6)                       # Bluetooth と録音機器の時計のずれ（50 ppm）
    tone = 0.1 * np.sin(2 * np.pi * f_rec * t) + 0.0003 * np.sin(2 * np.pi * 2 * f_rec * t)  # -20 dBFS + 2次歪み
    gate = np.zeros_like(t)
    for a, b in on_ranges:
        gate[(t >= a) & (t < b)] = 1.0
    x = tone * gate + rng.normal(0, 10 ** (-80 / 20), len(t))   # カプラーの雑音 -80 dBFS
    for sec, amp in clicks:
        i = int(sec * FS)
        n = 48                                    # 1 ms の減衰する振動（プチッ）
        x[i:i + n] += amp * np.exp(-np.arange(n) / 8) * np.sin(2 * np.pi * 6000 * np.arange(n) / FS)
    return x.astype(np.float32)


def run(x, block=1024, **kw):
    a = SignalAnalyzer(DetectorConfig(fs=FS, freq=F, **kw))
    events = []
    for i in range(0, len(x), block):
        events += a.process(x[i:i + block])
    return a, events


class AnalyzerTest(unittest.TestCase):
    def test_clean_sine_has_no_false_click(self):
        x = make_recording(60, [(1, 60)], [])
        a, ev = run(x)
        self.assertEqual([e for e in ev if e.kind == "click"], [])
        self.assertAlmostEqual(a.play_seconds, 59, delta=0.1)

    def test_small_clicks_are_found(self):
        # 信号（振幅 0.1 = -20 dBFS）より 30 dB 小さいクリックでも拾え、
        # 雑音に埋もれる大きさ（0.0002）は拾わないこと
        x = make_recording(40, [(1, 40)], [(5.0, 0.0002), (10.0, 0.003), (20.0, 0.01), (30.0, 0.05)])
        _, ev = run(x)
        times = [e.sample / FS for e in ev if e.kind == "click"]
        self.assertEqual(len(times), 3, times)
        for got, want in zip(times, [10.0, 20.0, 30.0]):
            self.assertAlmostEqual(got, want, delta=0.002)

    def test_play_time_and_runs(self):
        x = make_recording(30, [(2, 17), (20, 28)], [])
        a, ev = run(x)
        self.assertAlmostEqual(a.play_seconds, 23, delta=0.05)
        self.assertAlmostEqual(a.max_run_seconds, 15, delta=0.05)
        kinds = [(e.kind, round(e.sample / FS, 1)) for e in ev if e.kind != "click"]
        self.assertEqual(kinds, [("signal_on", 2.0), ("signal_off", 17.0),
                                 ("signal_on", 20.0), ("signal_off", 28.0)])


class ProcessorTest(unittest.TestCase):
    def test_files_and_csv(self):
        # 10 秒のクリック、30 / 30.5 秒の連続クリック（1ファイルにまとまる）、信号停止をはさんで 70 秒のクリック
        x = make_recording(80, [(1, 60), (63, 80)], [(10, 0.005), (30, 0.005), (30.5, 0.005), (70, 0.005)])
        with tempfile.TemporaryDirectory() as d:
            st = MonitorSettings(output_device=None, input_device=None, out_dir=d)
            start = datetime(2026, 12, 8, 15, 0, 0)
            p = Processor(st, Path(d) / "s", start)
            for i in range(0, len(x), 1024):
                p.feed(x[i:i + 1024])
            p.close()

            wavs = sorted(f.name for f in (Path(d) / "s").glob("*.wav"))
            self.assertEqual(wavs, [
                "noise_play-00h00m09s_at-2026-12-08_15-00-10-000.wav",
                "noise_play-00h00m29s_at-2026-12-08_15-00-30-000.wav",
                "noise_play-00h01m06s_at-2026-12-08_15-01-10-000.wav",
            ])
            # 30 秒のファイルは 30.5 秒のクリックの 2 秒後まで含む（前 2 秒 + 0.5 + 後 2 秒）
            info = sf.info(str(Path(d) / "s" / wavs[1]))
            self.assertAlmostEqual(info.duration, 4.5, delta=0.01)

            rows = list(csv.reader(open(Path(d) / "s" / "events.csv", encoding="utf-8-sig")))
            kinds = [r[0] for r in rows[1:] if r]
            self.assertEqual(kinds.count("ノイズ"), 4)
            self.assertEqual(kinds.count("信号停止"), 1)   # 2回目の再生は録音の最後まで続く
            self.assertEqual(rows[-1][2], "0:01:16")   # 累計再生時間 59 + 17 秒

    def test_file_name_format(self):
        when = datetime(2026, 12, 8, 9, 5, 7, 123000)
        self.assertEqual(noise_file_name(3 * 3600 + 4 * 60 + 5.9, when),
                         "noise_play-03h04m05s_at-2026-12-08_09-05-07-123.wav")


if __name__ == "__main__":
    unittest.main()
