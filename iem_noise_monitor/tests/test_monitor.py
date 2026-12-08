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

from detector import DetectorConfig, SignalAnalyzer, assess_gain  # noqa: E402
from engine import MonitorSettings, Processor, noise_file_name  # noqa: E402
from export_signal import export_tone, plan_tone  # noqa: E402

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



class GainTest(unittest.TestCase):
    def state_for(self, amp, clip_at=None):
        x = make_recording(5, [(0.2, 5)], [])
        x = x / 0.1 * amp                       # 基本波の振幅を amp にする
        if clip_at is not None:
            x[int(clip_at * FS)] = 1.0
        a, ev = run(x)
        return assess_gain(a)[0], ev

    def test_levels(self):
        self.assertEqual(self.state_for(0.1)[0], "ok")         # -20 dBFS
        self.assertEqual(self.state_for(0.7)[0], "warn")       # -3 dBFS：大きめ
        self.assertEqual(self.state_for(0.005)[0], "warn")     # -46 dBFS：判定レベルに近い
        x = make_recording(3, [], [])                          # 信号なし
        a, _ = run(x)
        self.assertEqual(assess_gain(a)[0], "none")

    def test_clip_is_reported(self):
        state, ev = self.state_for(0.1, clip_at=4.0)
        self.assertEqual(state, "bad")
        clips = [e for e in ev if e.kind == "clip"]
        self.assertEqual(len(clips), 1)
        self.assertAlmostEqual(clips[0].sample / FS, 4.0, delta=0.001)


class ExportTest(unittest.TestCase):
    def test_plan(self):
        self.assertEqual(plan_tone(1000, 48000), (1000.0, 48))
        self.assertEqual(plan_tone(1000, 44100), (1000.0, 441))

    def test_loop_is_seamless(self):
        # 書き出した音源を 3 回つなげて（ループ再生のつもり）解析し、継ぎ目がノイズにならないこと
        for fs, freq in ((48000, 1000), (44100, 1000), (44100, 1234.5)):
            with tempfile.TemporaryDirectory() as d:
                path = str(Path(d) / "t.flac")
                f = export_tone(path, freq, -20, 0.1, fs)       # 6 秒
                x, fs_r = sf.read(path, dtype="float32")
                self.assertEqual(fs_r, fs)
                self.assertTrue(np.array_equal(x[:, 0], x[:, 1]))
                self.assertAlmostEqual(20 * np.log10(np.max(np.abs(x[:, 0]))), -20, delta=0.05)
                loop = np.tile(x[:, 0], 3) + np.random.default_rng(1).normal(0, 1e-4, len(x) * 3)
                a = SignalAnalyzer(DetectorConfig(fs=fs, freq=f))
                ev = a.process(loop.astype(np.float32))
                self.assertEqual([e for e in ev if e.kind == "click"], [], (fs, freq))
                self.assertAlmostEqual(a.play_seconds, 18, delta=0.05)


def make_power_off_scenario(seed=3):
    """無音 → 音声メッセージ → テスト信号（12 秒にクリック）→ 信号停止 → 音声メッセージ → ボツッ → サー"""
    rng = np.random.default_rng(seed)
    x = make_recording(40, [(5, 20)], [(12.0, 0.005)], seed=seed)
    t = np.arange(len(x)) / FS

    def voice(a, b, level):
        # 150 Hz の倍音を重ねた声のような音に、1 秒に 4 回の抑揚をつける（1 kHz 付近の成分も含む）
        m = (t >= a) & (t < b)
        tt = t[m] - a
        v = sum(np.sin(2 * np.pi * 150 * k * tt) / k for k in range(1, 20))
        env = 0.5 * (1 - np.cos(2 * np.pi * 4 * tt))
        x[m] += (level * v * env / np.max(np.abs(v))).astype(np.float32)

    voice(1.5, 3.0, 0.3)       # 電源オンのメッセージ（-10 dBFS 程度。テスト信号より大きい）
    voice(20.4, 21.9, 0.3)     # 電源オフのメッセージ（信号停止の 0.4 秒後）
    i = int(23.0 * FS)         # ボツッ（低い音の減衰振動）
    n = int(0.05 * FS)
    x[i:i + n] += (0.02 * np.exp(-np.arange(n) / (0.01 * FS)) * np.sin(2 * np.pi * 80 * np.arange(n) / FS)).astype(np.float32)
    m = (t >= 26) & (t < 29)   # サー（-65 dBFS の雑音）
    x[m] += rng.normal(0, 10 ** (-65 / 20), int(m.sum())).astype(np.float32)
    return x


class OtherSoundTest(unittest.TestCase):
    def test_power_off_scenario(self):
        x = make_power_off_scenario()
        a, ev = run(x)
        others = [(round(e.sample / FS, 1), round((e.end_sample - e.sample) / FS, 1))
                  for e in ev if e.kind == "other_end"]
        self.assertEqual([o[0] for o in others], [1.5, 20.4, 23.0, 26.0], others)
        self.assertAlmostEqual(others[0][1], 1.5, delta=0.15)
        self.assertAlmostEqual(others[3][1], 3.0, delta=0.15)
        # 信号の始まり（5 秒）・終わり（20 秒）は、その他の音にもノイズにもならない
        self.assertEqual([round(e.sample / FS, 2) for e in ev if e.kind == "click"], [12.0])
        # 大きな音声メッセージをテスト信号と取り違えない（再生は 5〜20 秒の 15 秒だけ）
        self.assertEqual([e.kind for e in ev if e.kind.startswith("signal")], ["signal_on", "signal_off"])
        self.assertAlmostEqual(a.play_seconds, 15, delta=0.05)

    def test_disabled(self):
        x = make_power_off_scenario()
        _, ev = run(x, other_enabled=False)
        self.assertEqual([e for e in ev if e.kind.startswith("other")], [])

    def test_processor_files(self):
        x = make_power_off_scenario()
        with tempfile.TemporaryDirectory() as d:
            st = MonitorSettings(output_device=None, input_device=None, out_dir=d)
            p = Processor(st, Path(d) / "s", datetime(2026, 12, 8, 15, 0, 0))
            for i in range(0, len(x), 1024):
                p.feed(x[i:i + 1024])
            p.close()
            wavs = sorted(f.name for f in (Path(d) / "s").glob("*.wav"))
            # 音の始まりは、床を超えた瞬間（立ち上がりの途中）なので、ミリ秒は数 ms ずれる
            self.assertEqual([w[:-8] for w in wavs], [
                "noise_play-00h00m07s_at-2026-12-08_15-00-12",
                "other_play-00h00m00s_at-2026-12-08_15-00-01",
                "other_play-00h00m15s_at-2026-12-08_15-00-20",
                "other_play-00h00m15s_at-2026-12-08_15-00-23",
                "other_play-00h00m15s_at-2026-12-08_15-00-26",
            ])
            # 電源オフのメッセージ: 前 2 秒 + 1.5 秒 + 後 2 秒
            info = sf.info(str(Path(d) / "s" / wavs[2]))
            self.assertAlmostEqual(info.duration, 5.5, delta=0.1)
            rows = list(csv.reader(open(Path(d) / "s" / "events.csv", encoding="utf-8-sig")))
            self.assertEqual(sum(r[0] == "その他の音" for r in rows if r), 4)
            self.assertEqual(rows[-1][-1], "4")


if __name__ == "__main__":
    unittest.main()
