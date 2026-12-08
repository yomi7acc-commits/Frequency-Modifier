"""
測定の本体：サイン波を流しながら録音し、解析部（detector.py）に渡して、
ノイズ（再生中のクリック）と、その他の音（信号が無い間の音声メッセージやノイズ）の前後を
WAV に保存し、出来事を CSV に書く。

音の入出力（sounddevice）と、録音データの処理（Processor）を分けてあるのは、
Processor だけを WAV ファイルで動かして確かめられるようにするため。
"""

import csv
import json
import queue
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional

import numpy as np
import soundfile as sf

from detector import DetectorConfig, Event, SignalAnalyzer


@dataclass
class MonitorSettings:
    output_device: Optional[int]     # None なら再生しない（スマホなど別の機器から流す）
    input_device: Optional[int]
    input_channel: int = 1           # 1 始まり
    input_fs: int = 48000
    freq: float = 1000.0
    output_level_db: float = -20.0   # 出力するサイン波の大きさ [dBFS]
    presence_db: float = -50.0
    sensitivity_db: float = 20.0
    other_enabled: bool = True       # テスト信号が無い間の音も記録する
    other_db: float = 10.0           # 無音の床よりこれだけ大きい音を「その他の音」とする [dB]
    pre_s: float = 2.0               # ノイズの何秒前から保存するか
    post_s: float = 2.0              # ノイズの何秒後まで保存するか
    out_dir: str = "."


def format_play_time(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 3600:02d}h{s % 3600 // 60:02d}m{s % 60:02d}s"


def format_hms(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def noise_file_name(play_seconds: float, when: datetime, prefix: str = "noise") -> str:
    """ファイル名に「再生時間」と「発生時刻」を入れる。
    例: noise_play-01h23m45s_at-2026-12-08_15-30-12-345.wav（再生中のノイズ）
        other_play-01h23m45s_at-2026-12-08_15-30-12-345.wav（信号が無い間のその他の音）"""
    return (f"{prefix}_play-{format_play_time(play_seconds)}"
            f"_at-{when:%Y-%m-%d_%H-%M-%S}-{when.microsecond // 1000:03d}.wav")


# ----------------------------------------------------------------------
# 録音データの処理（音の入出力に依存しない）
# ----------------------------------------------------------------------
class _Capture:
    """
    1ファイルぶんの保存中データ。
    kind="noise": 再生中のクリック。続けてクリックが来たら保存範囲を後ろへ伸ばす。
    kind="other": 信号が無い間の音。終わりが分かるまで（open=True の間）録り続ける。
    """

    MAX_SECONDS = 60.0   # 音が続いても1ファイルはこの長さまで

    def __init__(self, kind: str, name: str, start: int, end: int, pieces: List[np.ndarray]):
        self.kind = kind
        self.name = name
        self.start = start
        self.end = end
        self.open = kind == "other"
        self.pieces = pieces
        self.have = start + sum(len(p) for p in pieces)


class Processor:
    def __init__(self, st: MonitorSettings, session_dir: Path, start_wall: datetime,
                 on_event: Optional[Callable[[dict], None]] = None):
        self.st = st
        self.fs = st.input_fs
        self.dir = session_dir
        self.start_wall = start_wall
        self.on_event = on_event
        self.analyzer = SignalAnalyzer(DetectorConfig(
            fs=self.fs, freq=st.freq, presence_db=st.presence_db, sensitivity_db=st.sensitivity_db,
            other_enabled=st.other_enabled, other_db=st.other_db))

        self.total = 0                                    # 受け取った総サンプル数
        self._ring: deque = deque()                       # 直近の録音（ノイズの「前」を保存するため）
        self._ring_len = 0
        self._ring_keep = int((st.pre_s + 2.0) * self.fs)
        self._pre = int(st.pre_s * self.fs)
        self._post = int(st.post_s * self.fs)
        self._caps: List[_Capture] = []                  # 保存中のファイル（同時に複数あり得る）
        self._max_len = int(_Capture.MAX_SECONDS * self.fs)
        self.noise_count = 0
        self.other_count = 0
        self.overflow_count = 0

        self.dir.mkdir(parents=True, exist_ok=True)
        self._csv_f = open(self.dir / "events.csv", "w", newline="", encoding="utf-8-sig")
        self._csv = csv.writer(self._csv_f)
        self._csv.writerow(["種別", "発生時刻", "再生時間", "録音開始からの時間",
                            "ピーク[dBFS]", "床との差[dB]", "長さ[秒]", "ファイル"])
        with open(self.dir / "settings.json", "w", encoding="utf-8") as f:
            json.dump(asdict(st), f, ensure_ascii=False, indent=2)

    def wall_time(self, sample: int) -> datetime:
        # 録音開始時刻 + サンプル数 で時刻を出す（処理の遅れに左右されない）
        return self.start_wall + timedelta(seconds=sample / self.fs)

    def _log(self, kind: str, sample: int, play: float, peak="", over="", file="", length=""):
        when = self.wall_time(sample)
        row = [kind, f"{when:%Y-%m-%d %H:%M:%S}.{when.microsecond // 1000:03d}",
               format_hms(play), format_hms(sample / self.fs), peak, over, length, file]
        self._csv.writerow(row)
        self._csv_f.flush()   # 途中で PC が落ちても記録が残るよう毎回書き出す
        if self.on_event:
            self.on_event({"kind": kind, "time": row[1], "play": row[2], "peak": peak,
                           "over": over, "length": length, "file": file})

    def note_overflow(self):
        """録音の取りこぼし。音が飛ぶので偽のクリックになり得る。記録だけ残す。"""
        self.overflow_count += 1
        self._log("入力の取りこぼし", self.total, self.analyzer.play_seconds)

    def feed(self, block: np.ndarray):
        block = np.asarray(block, dtype=np.float32)
        # 1. 直近の録音として覚える
        self._ring.append((self.total, block))
        self._ring_len += len(block)
        while self._ring and self._ring_len - len(self._ring[0][1]) >= self._ring_keep:
            self._ring_len -= len(self._ring.popleft()[1])
        for cap in self._caps:
            cap.pieces.append(block)
            cap.have += len(block)
        self.total += len(block)

        # 2. 解析
        self._handle(self.analyzer.process(block))

        # 3. 保存範囲の録音がそろったら書き出す
        self._flush_captures()

    def _handle(self, events: List[Event]):
        for ev in events:
            if ev.kind == "click":
                self._on_click(ev)
            elif ev.kind == "signal_on":
                self._log("信号開始", ev.sample, ev.play_seconds)
            elif ev.kind == "signal_off":
                self._log("信号停止", ev.sample, ev.play_seconds)
            elif ev.kind == "clip":
                self._log("入力クリップ", ev.sample, ev.play_seconds, f"{ev.peak_db:.1f}")
            elif ev.kind == "other_start":
                self._start_capture("other", ev, end=ev.sample + self._max_len)
            elif ev.kind == "other_end":
                self._on_other_end(ev)
            elif ev.kind == "other_cancel":
                # テスト信号の立ち上がりだった。保存をやめる
                self._caps = [c for c in self._caps if not (c.kind == "other" and c.open)]

    def _start_capture(self, kind: str, ev: Event, end: int) -> _Capture:
        start = max(0, ev.sample - self._pre)
        pieces = []
        for s0, b in self._ring:
            if s0 + len(b) <= start:
                continue
            pieces.append(b[max(0, start - s0):])
        # ファイル名は最初の出来事で決める（同じファイルに入る後続の出来事も同じ名前で記録する）
        name = noise_file_name(ev.play_seconds, self.wall_time(ev.sample), kind)
        cap = _Capture(kind, name, start, min(end, start + self._max_len), pieces)
        self._caps.append(cap)
        return cap

    def _on_click(self, ev: Event):
        for cap in self._caps:
            if cap.kind == "noise" and ev.sample <= cap.end:
                cap.end = min(ev.sample + self._post, cap.start + self._max_len)
                self._log("ノイズ", ev.sample, ev.play_seconds, f"{ev.peak_db:.1f}",
                          f"{ev.over_floor_db:.1f}", cap.name)
                return
        cap = self._start_capture("noise", ev, end=ev.sample + self._post)
        self.noise_count += 1
        self._log("ノイズ", ev.sample, ev.play_seconds, f"{ev.peak_db:.1f}",
                  f"{ev.over_floor_db:.1f}", cap.name)

    def _on_other_end(self, ev: Event):
        cap = next((c for c in self._caps if c.kind == "other" and c.open), None)
        name = ""
        if cap is not None:
            cap.open = False
            cap.end = min(ev.end_sample + self._post, cap.start + self._max_len)
            name = cap.name
        self.other_count += 1
        self._log("その他の音", ev.sample, ev.play_seconds, f"{ev.peak_db:.1f}", f"{ev.over_floor_db:.1f}",
                  name, f"{(ev.end_sample - ev.sample) / self.fs:.2f}")

    def _flush_captures(self, final: bool = False):
        keep = []
        for cap in self._caps:
            if cap.have - cap.start >= self._max_len:     # 長すぎる音は上限で区切る
                cap.end = min(cap.end, cap.start + self._max_len)
                cap.open = False
            if final or (not cap.open and cap.have >= cap.end):
                data = np.concatenate(cap.pieces)[: cap.end - cap.start] if cap.pieces else np.zeros(0)
                if len(data):
                    sf.write(str(self.dir / cap.name), data, self.fs, subtype="PCM_24")
            else:
                keep.append(cap)
        self._caps = keep

    def close(self):
        self._handle(self.analyzer.finish())
        self._flush_captures(final=True)
        a = self.analyzer
        self._csv.writerow([])
        self._csv.writerow(["集計", "累計再生時間", format_hms(a.play_seconds),
                            "最大連続再生時間", format_hms(a.max_run_seconds),
                            "ノイズ件数", self.noise_count, "その他の音の件数", self.other_count])
        self._csv_f.close()


# ----------------------------------------------------------------------
# 音の入出力
# ----------------------------------------------------------------------
class MonitorEngine:
    """サイン波を出力し、入力を Processor に渡す。画面とは別のスレッドで動く。"""

    def __init__(self, st: MonitorSettings, on_event: Optional[Callable[[dict], None]] = None):
        self.st = st
        self.on_event = on_event
        self.session_dir: Optional[Path] = None
        self.started_at: Optional[datetime] = None
        self.processor: Optional[Processor] = None
        self.error: Optional[str] = None
        self._q: "queue.Queue" = queue.Queue()
        self._stop = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._in = self._out = None
        self._phase = 0.0

    def start(self):
        import sounddevice as sd   # 音の機器が無い環境でも、このファイル自体は読み込めるように

        st = self.st
        self.started_at = datetime.now()
        self.session_dir = Path(st.out_dir) / f"session_{self.started_at:%Y%m%d-%H%M%S}"
        self.processor = Processor(st, self.session_dir, self.started_at, self.on_event)

        ch = st.input_channel
        dev_in = sd.query_devices(st.input_device, "input")
        if ch < 1 or ch > dev_in["max_input_channels"]:
            raise ValueError(f"入力チャンネル {ch} はこの機器にありません（最大 {dev_in['max_input_channels']}）")

        def in_cb(indata, frames, t, status):
            self._q.put((indata[:, ch - 1].copy(), bool(status.input_overflow)))

        self._in = sd.InputStream(device=st.input_device, channels=ch, samplerate=st.input_fs,
                                  dtype="float32", latency="high", callback=in_cb)

        if st.output_device is not None:
            dev_out = sd.query_devices(st.output_device, "output")
            out_fs = int(dev_out["default_samplerate"])
            out_ch = min(2, dev_out["max_output_channels"])
            amp = 10 ** (st.output_level_db / 20.0)
            step = 2 * np.pi * st.freq / out_fs

            def out_cb(outdata, frames, t, status):
                ph = self._phase + step * np.arange(frames)
                outdata[:] = (amp * np.sin(ph)).astype(np.float32)[:, None]
                self._phase = float((ph[-1] + step) % (2 * np.pi))   # 継ぎ目で音が飛ばないように位相を引き継ぐ

            self._out = sd.OutputStream(device=st.output_device, channels=out_ch, samplerate=out_fs,
                                        dtype="float32", latency="high", callback=out_cb)

        self._worker = threading.Thread(target=self._work, daemon=True)
        self._worker.start()
        if self._out is not None:
            self._out.start()
        self._in.start()

    def _work(self):
        try:
            while not self._stop.is_set() or not self._q.empty():
                try:
                    block, overflow = self._q.get(timeout=0.2)
                except queue.Empty:
                    continue
                if overflow:
                    self.processor.note_overflow()
                self.processor.feed(block)
        except Exception as e:   # 画面に知らせるため、落ちた理由を残す
            self.error = f"{type(e).__name__}: {e}"

    def stop(self):
        for s in (self._in, self._out):
            if s is not None:
                try:
                    s.stop()
                    s.close()
                except Exception:
                    pass
        self._stop.set()
        if self._worker is not None:
            self._worker.join(timeout=10)
        if self.processor is not None:
            self.processor.close()


def analyze_file(path: str, st: MonitorSettings, block: int = 4096) -> Processor:
    """録音済みの WAV を、リアルタイムと同じ処理にかける（設定の調整や動作確認用）。"""
    info = sf.info(path)
    st.input_fs = info.samplerate
    start = datetime.now()
    proc = Processor(st, Path(st.out_dir) / f"analysis_{start:%Y%m%d-%H%M%S}", start)
    for b in sf.blocks(path, blocksize=block, dtype="float32", always_2d=True):
        proc.feed(b[:, st.input_channel - 1])
    proc.close()
    return proc
