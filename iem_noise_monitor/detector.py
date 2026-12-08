"""
信号解析部（音声入出力を使わないので、WAV ファイルや合成信号でもテストできる）

録音した音を 10 ms ごとの小さな区切り（フレーム）に分けて、次の2つを判定する。

1. 信号の有無
   テスト周波数のまわりだけを通すフィルター（バンドパス）で取り出した音の大きさが
   「信号ありの判定レベル」を超えていれば、イヤホンから信号が出ているとみなす。
   信号ありの時間を足し合わせたものが「再生時間」になる。

2. クリック（プチッという短い雑音）
   テスト周波数とその倍音（2〜5倍の周波数＝イヤホン自身の歪み）を消すフィルター（ノッチ）を通すと、
   残るのは雑音だけになる。
   この残り（残差）のふだんの大きさ（床）を直近数秒の中央値で覚えておき、
   床より「感度」dB 以上大きい瞬間をクリックとして報告する。
   サイン波そのものは消してあるので、信号より小さなクリックでも拾える。
   クリックの直後に信号が止まった場合は「信号停止」の音なので、ノイズには数えない
   （そのため、クリックの報告は hold_s + 0.1 秒ほど遅れて出る）。
"""

from collections import deque
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np
from scipy import signal


@dataclass
class DetectorConfig:
    fs: int                          # 録音のサンプリング周波数
    freq: float                      # テスト信号の周波数 [Hz]
    presence_db: float = -50.0       # これより大きい基本波を「信号あり」とする [dBFS, ピーク値]
    sensitivity_db: float = 20.0     # 残差の床よりこれだけ大きければクリック [dB]（小さいほど敏感）
    frame_s: float = 0.010           # 解析の区切り [秒]
    hold_s: float = 0.20             # 信号の有無がこの時間続いたら切り替える（ちらつき防止）
    guard_s: float = 1.0             # 信号の出始め・止まり際はクリック判定しない [秒]
    floor_window_s: float = 3.0      # 残差の床を覚えておく長さ [秒]
    click_cooldown_s: float = 0.10   # 1つのクリックを何度も数えないための間隔 [秒]
    clip_db: float = -0.3            # 録音がこれ以上なら「入力クリップ（音割れ）」 [dBFS]


# 入力ゲインの目安（基本波のピーク値）。クリックが乗っても割れない余裕と、
# 信号ありの判定から十分離れていることを両立する範囲
GAIN_HIGH_DB = -6.0
GAIN_LOW_DB = -40.0


@dataclass
class Event:
    kind: str                 # "click" / "signal_on" / "signal_off" / "clip"
    sample: int               # 録音開始からのサンプル位置
    play_seconds: float       # その時点の累計再生時間 [秒]
    peak_db: float = 0.0      # クリックの残差ピーク [dBFS]
    over_floor_db: float = 0.0  # クリックが床より何 dB 大きかったか


def _db(x: float) -> float:
    return 20.0 * np.log10(max(x, 1e-12))


class SignalAnalyzer:
    def __init__(self, cfg: DetectorConfig):
        self.cfg = cfg
        fs, f = cfg.fs, cfg.freq
        if not 20 <= f < fs / 2 * 0.9:
            raise ValueError(f"周波数 {f} Hz はサンプリング周波数 {fs} Hz では扱えません")

        # 基本波を取り出すバンドパス（f の ±15%）
        self._bp = signal.butter(2, [f * 0.85, f * 1.15], btype="bandpass", fs=fs, output="sos")
        # 基本波と倍音を消すノッチ + 低い周波数のゴトゴト音（触った振動など）を消すハイパス
        # ノッチの幅はどれも f/5（Bluetooth と録音機器の時計のずれで周波数が少し動いても消せる幅）
        sections = []
        for k in range(1, 6):
            if k * f >= fs * 0.45:
                break
            b, a = signal.iirnotch(k * f, Q=5.0 * k, fs=fs)
            sections.append(signal.tf2sos(b, a))
        hp_cut = float(np.clip(f / 4.0, 20.0, 500.0))
        sections.append(signal.butter(2, hp_cut, btype="highpass", fs=fs, output="sos"))
        self._res = np.vstack(sections)
        self._bp_zi = np.zeros((self._bp.shape[0], 2))
        self._res_zi = np.zeros((self._res.shape[0], 2))

        self.frame = max(1, int(round(cfg.frame_s * fs)))
        self._pending = np.zeros(0, dtype=np.float64)
        self._processed = 0            # 解析済みサンプル数（フレームの先頭位置）

        self._hold_frames = max(1, int(round(cfg.hold_s / cfg.frame_s)))
        self._guard_frames = int(round(cfg.guard_s / cfg.frame_s))
        self._floor = deque(maxlen=max(10, int(round(cfg.floor_window_s / cfg.frame_s))))
        self._cooldown = int(round(cfg.click_cooldown_s * fs))

        self.present = False           # 信号あり（ちらつき防止後）
        self._raw_count = 0            # 判定と違う状態が何フレーム続いたか
        self._stable_frames = 0        # いまの状態になってから何フレームか
        self._last_click = -10 ** 12
        self._pending_clicks: List[Event] = []   # 信号停止の音でないと確かめ終わるまで待たせる
        self._confirm = int(round((cfg.hold_s + 0.1) * fs))

        # 表示・集計用
        self.play_seconds = 0.0        # 累計再生時間
        self.run_seconds = 0.0         # 現在の連続再生時間
        self._max_run_done = 0.0       # 終わった連続再生のうち最長のもの
        self.level_db = -120.0         # 基本波レベル [dBFS]
        self.floor_db = -120.0         # 残差の床 [dBFS RMS]
        self._peaks = deque(maxlen=max(1, int(round(0.5 / cfg.frame_s))))   # 直近 0.5 秒の録音ピーク
        self._clip_level = 10 ** (cfg.clip_db / 20.0)
        self._last_clip = -10 ** 12    # 最後にクリップしたサンプル位置
        self._last_clip_event = -10 ** 12
        self.clip_count = 0

    @property
    def input_peak_db(self) -> float:
        """直近 0.5 秒の録音のピーク [dBFS]（レベルメーター用）"""
        return _db(max(self._peaks)) if self._peaks else -120.0

    def seconds_since_clip(self) -> float:
        return (self._processed - self._last_clip) / self.cfg.fs

    @property
    def max_run_seconds(self) -> float:
        """最大連続再生時間（いま続いている再生も含める）"""
        return max(self._max_run_done, self.run_seconds)

    # ------------------------------------------------------------------
    def process(self, x: np.ndarray) -> List[Event]:
        """モノラルの録音ブロックを渡すと、その中で起きた出来事を返す。"""
        self._pending = np.concatenate([self._pending, np.asarray(x, dtype=np.float64)])
        events: List[Event] = []
        n = self.frame
        while len(self._pending) >= n:
            fr, self._pending = self._pending[:n], self._pending[n:]
            ev = self._process_frame(fr)
            if ev:
                events.extend(ev)
            self._processed += n
        return events

    def _process_frame(self, fr: np.ndarray) -> Optional[List[Event]]:
        cfg = self.cfg
        dt = len(fr) / cfg.fs
        out: List[Event] = []

        bp, self._bp_zi = signal.sosfilt(self._bp, fr, zi=self._bp_zi)
        res, self._res_zi = signal.sosfilt(self._res, fr, zi=self._res_zi)
        amp = np.sqrt(2.0 * np.mean(bp * bp))      # サイン波の振幅（ピーク）に換算

        # --- 入力クリップ（オーディオインターフェースの音割れ。偽のノイズの原因になる） ---
        raw_peak = float(np.max(np.abs(fr)))
        self._peaks.append(raw_peak)
        if raw_peak >= self._clip_level:
            s_clip = self._processed + int(np.argmax(np.abs(fr)))
            self._last_clip = s_clip
            if s_clip - self._last_clip_event >= cfg.fs:      # 続けて割れても 1 秒に 1 件だけ記録
                self._last_clip_event = s_clip
                self.clip_count += 1
                out.append(Event("clip", s_clip, self.play_seconds, _db(raw_peak)))
        self.level_db = _db(amp)
        raw_present = self.level_db > cfg.presence_db

        # --- 信号の有無（hold_s 続いたら切り替え） ---
        if raw_present != self.present:
            self._raw_count += 1
            if self._raw_count >= self._hold_frames:
                back = self._hold_frames * dt
                self.present = raw_present
                self._raw_count = 0
                self._stable_frames = 0
                self._floor.clear()
                start_sample = self._processed + len(fr) - self._hold_frames * len(fr)
                if self.present:
                    # 実際には hold_s 前から鳴っていたので、その分をさかのぼって足す
                    self.play_seconds += back
                    self.run_seconds = back
                    out.append(Event("signal_on", start_sample, self.play_seconds))
                else:
                    # 実際には hold_s 前に止まっていたので、その分を差し引く
                    self.play_seconds -= back
                    self.run_seconds = max(0.0, self.run_seconds - back)
                    self._max_run_done = max(self._max_run_done, self.run_seconds)
                    out.append(Event("signal_off", start_sample, self.play_seconds))
                    self.run_seconds = 0.0
                    self._pending_clicks.clear()   # 止まり際の「プツッ」は信号停止の音なので捨てる
        else:
            self._raw_count = 0

        self._stable_frames += 1
        if self.present:
            self.play_seconds += dt
            self.run_seconds += dt

        # --- クリック判定（信号が安定して出ている間だけ） ---
        res_rms = float(np.sqrt(np.mean(res * res)))
        idx = int(np.argmax(np.abs(res)))
        peak = float(abs(res[idx]))
        is_click = False
        if self.present and self._stable_frames > self._guard_frames and len(self._floor) >= 10:
            floor = float(np.median(self._floor))
            self.floor_db = _db(floor)
            over = _db(peak) - self.floor_db
            if over >= cfg.sensitivity_db:
                is_click = True
                s = self._processed + idx
                if s - self._last_click >= self._cooldown:
                    self._last_click = s
                    play_at = self.play_seconds - (len(fr) - idx) / cfg.fs
                    self._pending_clicks.append(Event("click", s, play_at, _db(peak), over))
        # クリックを含むフレームで床が持ち上がらないよう、床の記録からは外す
        if self.present and not is_click:
            self._floor.append(res_rms)

        # 信号が出続けたまま確認時間が過ぎたクリックだけを報告する
        done = self._processed + len(fr)
        while self._pending_clicks and done - self._pending_clicks[0].sample >= self._confirm:
            out.append(self._pending_clicks.pop(0))
        return out


def assess_gain(a: SignalAnalyzer) -> Tuple[str, str]:
    """
    入力ゲインが適切かを判定する。戻り値は (状態, 説明)。
    状態: "ok"（適正） / "warn"（調整をすすめる） / "bad"（すぐ直すべき） / "none"（信号が来ていない）
    """
    cfg = a.cfg
    if a.seconds_since_clip() < 3.0:
        return "bad", "過大：入力が音割れ（クリップ）しています。入力ゲインを下げてください"
    if not a.present:
        return "none", (f"信号なし：基本波が判定レベル {cfg.presence_db:g} dBFS 未満です。"
                        "音源を流してください（流しているならゲインを上げてください）")
    if a.level_db > GAIN_HIGH_DB:
        return "warn", (f"大きめ：音割れ寸前です。少し下げてください"
                        f"（目安 {GAIN_LOW_DB:g}〜{GAIN_HIGH_DB:g} dBFS）")
    if a.level_db < cfg.presence_db + 10:
        return "warn", ("小さすぎ：信号ありの判定レベルに近く、途切れと誤判定するおそれがあります。"
                        "ゲインを上げてください")
    if a.level_db < GAIN_LOW_DB:
        return "warn", (f"小さめ：{GAIN_LOW_DB:g}〜{GAIN_HIGH_DB:g} dBFS に入るよう上げると安定します")
    return "ok", "適正"
