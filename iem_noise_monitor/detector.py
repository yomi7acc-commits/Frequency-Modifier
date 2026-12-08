"""
信号解析部（音声入出力を使わないので、WAV ファイルや合成信号でもテストできる）

録音した音を 10 ms ごとの小さな区切り（フレーム）に分けて、次の3つを判定する。

1. 信号の有無
   テスト周波数のまわりだけを通すフィルター（バンドパス）で取り出した音が
   「信号ありの判定レベル」より大きく、しかも録音全体の音の大半（半分以上）を占めていれば、
   イヤホンからテスト信号が出ているとみなす。
   「大半を占める」条件は、音声メッセージ（電源オフの案内など）をテスト信号と取り違えないため。
   信号ありの時間を足し合わせたものが「再生時間」になる。

2. クリック（プチッという短い雑音）
   テスト周波数とその倍音（2〜5倍の周波数＝イヤホン自身の歪み）を消すフィルター（ノッチ）を通すと、
   残るのは雑音だけになる。
   この残り（残差）のふだんの大きさ（床）を直近数秒の中央値で覚えておき、
   床より「感度」dB 以上大きい瞬間をクリックとして報告する。
   サイン波そのものは消してあるので、信号より小さなクリックでも拾える。
   クリックの直後に信号が止まった場合は「信号停止」の音なので、ノイズには数えない
   （そのため、クリックの報告は hold_s + 0.1 秒ほど遅れて出る）。

3. その他の音（テスト信号が出ていない間）
   電源オフやモード切替の音声メッセージ、その前後のノイズなどを拾う。
   テスト信号が無い間の録音の大きさを直近 60 秒ぶん覚えておき、その下位 10% の値を
   「無音のときの床」とする（短い音が混じっても床が持ち上がらないように、平均ではなく下位の値を使う）。
   床より other_db 以上大きい音が続く、または床より「感度」dB 以上大きいピーク（プツッ）があれば、
   「その他の音」の始まりとし、静かな状態が 0.5 秒続いたら終わりとする。
   テスト信号の再生が始まるときの立ち上がりは、その他の音には数えない。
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
    tonal_db: float = -3.0           # 基本波が録音全体の音のこれ以上を占めれば信号とみなす [dB]（-3 dB = 半分）
    other_enabled: bool = True       # テスト信号が無い間の音も記録する
    other_db: float = 10.0           # 無音の床よりこれだけ大きい音が続けば「その他の音」 [dB]
    other_floor_window_s: float = 60.0   # 無音の床を覚えておく長さ [秒]
    other_hang_s: float = 0.5        # 静かな状態がこれだけ続いたら「その他の音」の終わり [秒]
    other_min_s: float = 0.3         # 再生の立ち上がりと区別するため、信号開始で終わったこれより短い音は捨てる [秒]


# 入力ゲインの目安（基本波のピーク値）。クリックが乗っても割れない余裕と、
# 信号ありの判定から十分離れていることを両立する範囲
GAIN_HIGH_DB = -6.0
GAIN_LOW_DB = -40.0


@dataclass
class Event:
    # "click" / "signal_on" / "signal_off" / "clip"
    # "other_start" / "other_end" / "other_cancel"（その他の音の始まり・終わり・取り消し）
    kind: str
    sample: int               # 録音開始からのサンプル位置（その他の音は始まりの位置）
    play_seconds: float       # その時点の累計再生時間 [秒]
    peak_db: float = 0.0      # ピーク [dBFS]（クリックは残差、その他の音は録音そのもの）
    over_floor_db: float = 0.0  # 床より何 dB 大きかったか
    end_sample: int = 0       # その他の音の終わりの位置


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
        # その他の音を見るためのフィルター：基本波と倍音は消すが、低い音（電源オフの「ボツッ」など）は残す
        hp20 = signal.butter(2, 20.0, btype="highpass", fs=fs, output="sos")
        self._bb = np.vstack(sections[:-1] + [hp20])
        # 録音全体の音の大きさ（信号が大半を占めるかの判定用）
        self._hp = hp20
        self._bp_zi = np.zeros((self._bp.shape[0], 2))
        self._res_zi = np.zeros((self._res.shape[0], 2))
        self._bb_zi = np.zeros((self._bb.shape[0], 2))
        self._hp_zi = np.zeros((self._hp.shape[0], 2))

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

        # その他の音
        self._quiet_hist = deque(maxlen=int(round(cfg.other_floor_window_s / cfg.frame_s)))
        self._hang_frames = max(1, int(round(cfg.other_hang_s / cfg.frame_s)))
        self._seg: Optional[dict] = None   # 続いている「その他の音」（始まり・最後に鳴った位置・ピーク）
        self.other_floor_db = -120.0       # 無音の床 [dBFS RMS]（表示用）
        self.other_count = 0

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
        bb, self._bb_zi = signal.sosfilt(self._bb, fr, zi=self._bb_zi)
        hp, self._hp_zi = signal.sosfilt(self._hp, fr, zi=self._hp_zi)
        bp_pow = float(np.mean(bp * bp))
        amp = np.sqrt(2.0 * bp_pow)                # サイン波の振幅（ピーク）に換算
        tonal = bp_pow >= float(np.mean(hp * hp)) * 10 ** (cfg.tonal_db / 10.0)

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
        raw_present = self.level_db > cfg.presence_db and tonal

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
                    if self._seg is not None:          # 立ち上がりで続いていた「その他の音」を閉じる
                        out.extend(self._close_segment(start_sample, by_signal=True))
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

        # --- その他の音 ---
        bb_rms = float(np.sqrt(np.mean(bb * bb)))
        out.extend(self._other_sound(fr, bb, bb_rms, raw_present, is_click))
        return out

    def _other_floor(self) -> Optional[float]:
        if len(self._quiet_hist) < 50:            # 0.5 秒ぶん覚えるまでは判定しない
            return None
        return float(np.percentile(self._quiet_hist, 10))

    def _other_sound(self, fr, bb, bb_rms, raw_present, is_click) -> List[Event]:
        cfg = self.cfg
        out: List[Event] = []
        if not cfg.other_enabled:
            return out
        floor = self._other_floor()
        if floor is not None:
            self.other_floor_db = _db(floor)
        idx = int(np.argmax(np.abs(bb)))
        peak = float(abs(bb[idx]))
        frame_end = self._processed + len(fr)

        if self.present:
            # テスト信号の再生中はクリック判定の担当。床だけ覚えておく（信号を消した後の雑音の大きさ）
            if not is_click:
                self._quiet_hist.append(bb_rms)
            return out

        if self._seg is not None and raw_present:
            # 信号が鳴り始めた。立ち上がりだけなら取り消し、その前から鳴っていた音なら終わりにする
            return self._close_segment(self._processed, by_signal=True)

        loud = False
        cont = False
        over_peak = 0.0
        if floor is not None and not raw_present:
            over_rms = _db(bb_rms) - _db(floor)
            over_peak = _db(peak) - _db(floor)
            loud = over_rms >= cfg.other_db or over_peak >= cfg.sensitivity_db
            cont = loud or over_rms >= cfg.other_db - 4.0   # 続いているかは少し甘めに見る

        if self._seg is None:
            if loud:
                s = self._processed + idx
                self._seg = {"start": s, "last": frame_end, "peak": peak, "over": over_peak,
                             "play": self.play_seconds}
                out.append(Event("other_start", s, self.play_seconds, _db(peak), over_peak))
            elif not raw_present:
                self._quiet_hist.append(bb_rms)
        else:
            seg = self._seg
            if cont:
                seg["last"] = frame_end
                if peak > seg["peak"]:
                    seg["peak"], seg["over"] = peak, over_peak
            elif frame_end - seg["last"] >= self._hang_frames * len(fr):
                out.extend(self._close_segment(seg["last"], by_signal=False))
        return out

    def _close_segment(self, end_sample: int, by_signal: bool) -> List[Event]:
        seg, self._seg = self._seg, None
        if seg is None:
            return []
        end_sample = max(end_sample, seg["start"] + 1)
        dur = (end_sample - seg["start"]) / self.cfg.fs
        if by_signal and dur < self.cfg.other_min_s:
            return [Event("other_cancel", seg["start"], seg["play"])]
        self.other_count += 1
        return [Event("other_end", seg["start"], seg["play"], _db(seg["peak"]), seg["over"], end_sample)]

    def finish(self) -> List[Event]:
        """測定を止めるときに、続いている「その他の音」と確認待ちのクリックを確定させる。"""
        out = list(self._pending_clicks)
        self._pending_clicks.clear()
        if self._seg is not None:
            out.extend(self._close_segment(self._processed, by_signal=False))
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
