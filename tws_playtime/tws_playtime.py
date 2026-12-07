#!/usr/bin/env python3
"""
TWS 再生時間集計ツール

Android の logcat から Bluetooth A2DP（スマホからイヤホンへ音楽を送る仕組み）の
「再生開始」「再生停止」「切断」を拾い、イヤホンごとの連続再生時間を集計する。

使い方:
    adb logcat -v year -b all > bt.log      # ログ取得（電池切れまで再生させる）
    python3 tws_playtime.py bt.log
    python3 tws_playtime.py bt.log --merge-gap 10 --csv sessions.csv

外部ライブラリは使わない（Python 3.8 以降の標準機能だけで動く）。
"""

import argparse
import csv
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional

# ---------------------------------------------------------------------------
# 1. ログ1行から時刻を取り出す
# ---------------------------------------------------------------------------
# logcat の時刻は取得時のオプションで書式が変わるため、2種類に対応する。
#   -v year      : 2026-12-07 10:23:45.123 ...
#   -v threadtime: 12-07 10:23:45.123 ...   （年が無い）
RE_TIME_WITH_YEAR = re.compile(r"^(\d{4})-(\d{2})-(\d{2})\s+(\d{2}):(\d{2}):(\d{2})\.(\d{3})")
RE_TIME_NO_YEAR = re.compile(r"^(\d{2})-(\d{2})\s+(\d{2}):(\d{2}):(\d{2})\.(\d{3})")

# ---------------------------------------------------------------------------
# 2. 再生・停止・切断を表すログの形
# ---------------------------------------------------------------------------
# Android の Bluetooth サービス（A2dpStateMachine）は、再生状態が変わると
#   "A2DP Playing state : device: AA:BB:CC:DD:EE:FF State:NOT_PLAYING->PLAYING"
# 接続状態が変わると
#   "Connection state AA:BB:CC:DD:EE:FF: CONNECTED->DISCONNECTED"
# のような行を出す。機種・OS版で前後の文言が少し違うので、要点だけで判定する。
#
# MAC アドレス（機器ごとの住所）は新しい Android だと一部が XX で伏せられるため、
# 16進数か X の並びを許す。
MAC = r"(?P<dev>(?:[0-9A-Fa-fXx]{2}:){5}[0-9A-Fa-fXx]{2})"

RE_PLAY_START = re.compile(MAC + r".*?NOT_PLAYING\s*->\s*PLAYING")
RE_PLAY_STOP = re.compile(MAC + r".*?(?<!NOT_)PLAYING\s*->\s*NOT_PLAYING")
RE_DISCONNECT = re.compile(r"A2dp.*?" + MAC + r".*?->\s*DISCONNECT(?:ED|ING)", re.IGNORECASE)


@dataclass
class Event:
    time: datetime
    kind: str          # "start" / "stop" / "disconnect"
    device: str
    line_no: int


@dataclass
class Session:
    device: str
    start: datetime
    end: datetime
    end_reason: str            # "stop" / "disconnect" / "log_end"
    parts: int = 1             # 何区間をつなげたか（--merge-gap で結合した数）

    @property
    def duration(self) -> timedelta:
        return self.end - self.start


@dataclass
class DeviceSummary:
    device: str
    sessions: List[Session] = field(default_factory=list)

    @property
    def total(self) -> timedelta:
        return sum((s.duration for s in self.sessions), timedelta())

    @property
    def longest(self) -> Optional[Session]:
        return max(self.sessions, key=lambda s: s.duration, default=None)


# ---------------------------------------------------------------------------
# 3. ログを読んでイベント列にする
# ---------------------------------------------------------------------------
class TimeParser:
    """年の無い書式では、12月→1月の巻き戻りを検出して年を進める。"""

    def __init__(self, base_year: int):
        self.year = base_year
        self.last: Optional[datetime] = None

    def parse(self, line: str) -> Optional[datetime]:
        m = RE_TIME_WITH_YEAR.match(line)
        if m:
            y, mo, d, h, mi, s, ms = map(int, m.groups())
            t = datetime(y, mo, d, h, mi, s, ms * 1000)
        else:
            m = RE_TIME_NO_YEAR.match(line)
            if not m:
                return None
            mo, d, h, mi, s, ms = map(int, m.groups())
            t = datetime(self.year, mo, d, h, mi, s, ms * 1000)
            # 前の行より大きく過去に戻った ＝ 年をまたいだ
            if self.last and t < self.last - timedelta(days=180):
                self.year += 1
                t = t.replace(year=self.year)
        self.last = t
        return t


def read_events(path: str, base_year: int, device_filter: Optional[str]):
    events: List[Event] = []
    tp = TimeParser(base_year)
    first_time = last_time = None

    with open(path, encoding="utf-8", errors="replace") as f:
        for line_no, line in enumerate(f, 1):
            t = tp.parse(line)
            if t is None:
                continue
            if first_time is None:
                first_time = t
            last_time = t

            for kind, rx in (("start", RE_PLAY_START), ("stop", RE_PLAY_STOP), ("disconnect", RE_DISCONNECT)):
                m = rx.search(line)
                if m:
                    dev = m.group("dev").upper()
                    if device_filter and device_filter.upper() not in dev:
                        break
                    events.append(Event(t, kind, dev, line_no))
                    break

    events.sort(key=lambda e: (e.time, e.line_no))
    return events, first_time, last_time


# ---------------------------------------------------------------------------
# 4. イベント列を「再生区間」にまとめる
# ---------------------------------------------------------------------------
def build_sessions(events: List[Event], log_end: Optional[datetime]) -> Dict[str, List[Session]]:
    playing_since: Dict[str, datetime] = {}
    result: Dict[str, List[Session]] = {}

    for e in events:
        if e.kind == "start":
            # 同じ機器で開始が2回続いたら、最初の開始を有効とする
            playing_since.setdefault(e.device, e.time)
        else:  # stop / disconnect
            start = playing_since.pop(e.device, None)
            if start is not None:
                result.setdefault(e.device, []).append(Session(e.device, start, e.time, e.kind))

    # ログが終わった時点でまだ再生中だった区間は、ログ最終行の時刻で打ち切る
    for dev, start in playing_since.items():
        if log_end and log_end > start:
            result.setdefault(dev, []).append(Session(dev, start, log_end, "log_end"))

    for sessions in result.values():
        sessions.sort(key=lambda s: s.start)
    return result


def merge_short_gaps(sessions: List[Session], gap_sec: float) -> List[Session]:
    """
    曲の切り替わりなどで一瞬 NOT_PLAYING になった区間を、1つの連続再生として結合する。
    ただし切断で終わった区間の後ろはつなげない（イヤホン側が止まったので連続ではない）。
    """
    if gap_sec <= 0 or not sessions:
        return sessions
    merged = [Session(**vars(sessions[0]))]
    for s in sessions[1:]:
        last = merged[-1]
        gap = (s.start - last.end).total_seconds()
        if last.end_reason == "stop" and gap <= gap_sec:
            last.end = s.end
            last.end_reason = s.end_reason
            last.parts += s.parts
        else:
            merged.append(Session(**vars(s)))
    return merged


# ---------------------------------------------------------------------------
# 5. 表示
# ---------------------------------------------------------------------------
REASON_JA = {"stop": "再生停止", "disconnect": "切断", "log_end": "ログ終端で打ち切り"}


def fmt_td(td: timedelta) -> str:
    sec = int(td.total_seconds())
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def print_report(summaries: List[DeviceSummary], merge_gap: float, top: int):
    if not summaries:
        print("A2DP の再生ログが見つかりませんでした。")
        print("  - 取得時に -b all を付けたか")
        print("  - 開発者向けオプションで「Bluetooth HCI スヌープログ」や詳細ログが必要な機種か")
        print("  を確認してください。")
        return

    if merge_gap > 0:
        print(f"[設定] {merge_gap:g} 秒以内の停止は連続再生として結合\n")
    else:
        print("[設定] 停止をはさむ区間は結合しない\n")
    for ds in summaries:
        lg = ds.longest
        print(f"=== デバイス {ds.device} ===")
        print(f"  最大連続再生時間 : {fmt_td(lg.duration)}"
              f"  ({lg.start:%Y-%m-%d %H:%M:%S} → {lg.end:%H:%M:%S}, 終了理由: {REASON_JA[lg.end_reason]})")
        print(f"  合計再生時間     : {fmt_td(ds.total)}  ({len(ds.sessions)} 区間)")
        print(f"  長い順 上位{min(top, len(ds.sessions))}件:")
        for s in sorted(ds.sessions, key=lambda s: s.duration, reverse=True)[:top]:
            print(f"    {fmt_td(s.duration):>9}  {s.start:%m-%d %H:%M:%S} → {s.end:%m-%d %H:%M:%S}"
                  f"  {REASON_JA[s.end_reason]}" + (f"（{s.parts}区間を結合）" if s.parts > 1 else ""))
        print()


def write_csv(path: str, summaries: List[DeviceSummary]):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:  # Excel で文字化けしないよう BOM 付き
        w = csv.writer(f)
        w.writerow(["device", "start", "end", "duration_sec", "duration", "end_reason", "merged_parts"])
        for ds in summaries:
            for s in ds.sessions:
                w.writerow([s.device, s.start.isoformat(sep=" "), s.end.isoformat(sep=" "),
                            round(s.duration.total_seconds(), 3), fmt_td(s.duration), s.end_reason, s.parts])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="logcat から TWS の A2DP 再生時間を集計する")
    ap.add_argument("logfile", help="adb logcat で保存したテキストファイル")
    ap.add_argument("--merge-gap", type=float, default=10.0,
                    help="この秒数以内の停止→再開は連続再生とみなす（既定 10、0 で結合しない）")
    ap.add_argument("--device", help="対象デバイスの MAC アドレス（一部でも可）で絞り込む")
    ap.add_argument("--year", type=int, default=datetime.now().year,
                    help="年が書かれていないログ（-v threadtime）の年（既定: 今年）")
    ap.add_argument("--top", type=int, default=5, help="長い順に表示する区間数（既定 5）")
    ap.add_argument("--csv", help="全区間を CSV に書き出すパス")
    args = ap.parse_args(argv)

    events, _, log_end = read_events(args.logfile, args.year, args.device)
    per_dev = build_sessions(events, log_end)
    summaries = [DeviceSummary(dev, merge_short_gaps(ss, args.merge_gap)) for dev, ss in sorted(per_dev.items())]

    print_report(summaries, args.merge_gap, args.top)
    if args.csv:
        write_csv(args.csv, summaries)
        print(f"CSV を書き出しました: {args.csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
