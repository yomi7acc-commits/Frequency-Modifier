"""
IEM ノイズモニター（画面）

イヤホンへテスト用のサイン波を流し続け、IEM カプラーで録音しながら
・信号が出ていた時間（再生時間）を集計し
・プチッというクリックノイズが入ったら、その前後の音を WAV で保存する。
保存ファイル名には「再生時間」と「発生時刻」が入る。

サイン波は PC から流すほか、書き出した音源をスマホなどの外部デバイスで流すこともできる。
どちらの場合も、再生時間は「録音にサイン波が入っているか」で判定する。
"""

import json
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from detector import GAIN_HIGH_DB, GAIN_LOW_DB, assess_gain
from engine import MonitorEngine, MonitorSettings, format_hms
from export_signal import default_file_name, export_tone

GAIN_COLORS = {"ok": "#080", "warn": "#c60", "bad": "#c00", "none": "#666"}
SETTINGS_PATH = Path.home() / ".iem_noise_monitor.json"
# exe（画面だけのアプリ）ではエラーがどこにも表示されないので、ここに書き残す
ERROR_LOG = Path.home() / "IEMNoiseMonitor_error.log"


def _write_error_log(text: str) -> None:
    try:
        with open(ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    except OSError:
        pass


def list_devices():
    """Windows では同じ機器が方式（MME / WASAPI など）ごとに並ぶので、方式名も付けて表示する。"""
    import sounddevice as sd
    apis = sd.query_hostapis()
    ins, outs = [], []
    for i, d in enumerate(sd.query_devices()):
        label = f"{i}: {d['name']} [{apis[d['hostapi']]['name']}]"
        if d["max_input_channels"] > 0:
            ins.append((label, i, d))
        if d["max_output_channels"] > 0:
            outs.append((label, i, d))
    return ins, outs


class App(tk.Tk):
    FIELDS = [
        # (キー, 表示名, 既定値, 説明)
        ("freq", "テスト周波数 [Hz]", "1000", ""),
        ("output_level_db", "出力レベル [dBFS]", "-20", "PC から流す音・書き出す音源の大きさ。0 が最大"),
        ("presence_db", "信号ありの判定 [dBFS]", "-50", "録音された基本波がこれより大きければ「再生中」"),
        ("sensitivity_db", "クリック検出感度 [dB]", "20", "雑音の平常レベルより何 dB 大きければノイズとするか（小さいほど敏感）"),
        ("other_db", "その他の音の検出 [dB]", "10",
         "テスト信号が無いとき、無音の床より何 dB 大きい音を記録するか（小さいほど敏感）"),
        ("pre_s", "前の保存 [秒]", "2", "ノイズ・その他の音の何秒前から保存するか"),
        ("post_s", "後の保存 [秒]", "2", "ノイズ・その他の音の何秒後まで保存するか"),
    ]

    def __init__(self):
        super().__init__()
        self.title("IEM ノイズモニター")
        self.geometry("1040x940")
        self.engine = None
        self.events: "queue.Queue[dict]" = queue.Queue()
        self.ui_calls: "queue.Queue" = queue.Queue()   # 別スレッドから画面を触るための受け渡し口
        self.vars = {}
        self._build()
        self._load_devices()
        self._load_settings()
        self._apply_mode()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(500, self._tick)

    def report_callback_exception(self, exc, val, tb):
        """ボタン操作などで起きた想定外のエラーを、ダイアログとログファイルで知らせる。"""
        import traceback
        _write_error_log("".join(traceback.format_exception(exc, val, tb)))
        messagebox.showerror("エラー", f"{val}\n\n詳細は {ERROR_LOG} に記録しました。")

    # ------------------------------------------------------------------ 画面
    def _build(self):
        pad = {"padx": 6, "pady": 3}
        cfg = ttk.LabelFrame(self, text="設定")
        cfg.pack(fill="x", padx=8, pady=6)

        ttk.Label(cfg, text="再生方法").grid(row=0, column=0, sticky="w", **pad)
        self.vars["mode"] = tk.StringVar(value="pc")
        modes = ttk.Frame(cfg)
        modes.grid(row=0, column=1, columnspan=3, sticky="w", **pad)
        ttk.Radiobutton(modes, text="PC から再生", value="pc", variable=self.vars["mode"],
                        command=self._apply_mode).pack(side="left", padx=(0, 16))
        ttk.Radiobutton(modes, text="外部デバイスから再生（スマホなどで、下で書き出した音源を流す）",
                        value="external", variable=self.vars["mode"], command=self._apply_mode).pack(side="left")

        ttk.Label(cfg, text="出力（イヤホン）").grid(row=1, column=0, sticky="w", **pad)
        self.out_cb = ttk.Combobox(cfg, state="readonly", width=70)
        self.out_cb.grid(row=1, column=1, columnspan=3, sticky="we", **pad)

        ttk.Label(cfg, text="入力（IEM カプラー）").grid(row=2, column=0, sticky="w", **pad)
        self.in_cb = ttk.Combobox(cfg, state="readonly", width=70)
        self.in_cb.grid(row=2, column=1, columnspan=3, sticky="we", **pad)
        self.in_cb.bind("<<ComboboxSelected>>", lambda e: self._on_input_changed())

        ttk.Label(cfg, text="入力チャンネル").grid(row=3, column=0, sticky="w", **pad)
        self.vars["input_channel"] = tk.StringVar(value="1")
        self.ch_spin = ttk.Spinbox(cfg, from_=1, to=32, width=6, textvariable=self.vars["input_channel"])
        self.ch_spin.grid(row=3, column=1, sticky="w", **pad)
        ttk.Label(cfg, text="録音のサンプリング周波数").grid(row=3, column=2, sticky="e", **pad)
        self.vars["input_fs"] = tk.StringVar(value="48000")
        ttk.Combobox(cfg, values=["44100", "48000", "96000"], width=8,
                     textvariable=self.vars["input_fs"]).grid(row=3, column=3, sticky="w", **pad)

        for r, (key, label, default, hint) in enumerate(self.FIELDS, start=4):
            ttk.Label(cfg, text=label).grid(row=r, column=0, sticky="w", **pad)
            self.vars[key] = tk.StringVar(value=default)
            ttk.Entry(cfg, width=10, textvariable=self.vars[key]).grid(row=r, column=1, sticky="w", **pad)
            ttk.Label(cfg, text=hint, foreground="#666").grid(row=r, column=2, columnspan=2, sticky="w", **pad)

        r = 4 + len(self.FIELDS)
        ttk.Label(cfg, text="信号が無い間の音").grid(row=r, column=0, sticky="w", **pad)
        self.vars["other_enabled"] = tk.BooleanVar(value=True)
        ttk.Checkbutton(cfg, text="記録する（電源オフ・モード切替の音声メッセージや、その前後のノイズ）",
                        variable=self.vars["other_enabled"]).grid(row=r, column=1, columnspan=3, sticky="w", **pad)

        r += 1
        ttk.Label(cfg, text="保存先フォルダ").grid(row=r, column=0, sticky="w", **pad)
        self.vars["out_dir"] = tk.StringVar(value=str(Path.home() / "Documents" / "IEMNoiseMonitor"))
        ttk.Entry(cfg, textvariable=self.vars["out_dir"], width=60).grid(row=r, column=1, columnspan=2, sticky="we", **pad)
        ttk.Button(cfg, text="参照…", command=self._browse).grid(row=r, column=3, sticky="w", **pad)
        cfg.columnconfigure(2, weight=1)

        # --- 外部デバイス用の音源 ---
        exp = ttk.LabelFrame(self, text="外部デバイス用の音源を書き出す（周波数と大きさは上の設定を使います）")
        exp.pack(fill="x", padx=8, pady=(0, 6))
        ttk.Label(exp, text="長さ [分]").pack(side="left", padx=(6, 2), pady=4)
        self.vars["export_minutes"] = tk.StringVar(value="60")
        ttk.Entry(exp, width=6, textvariable=self.vars["export_minutes"]).pack(side="left", padx=2)
        ttk.Label(exp, text="サンプリング周波数").pack(side="left", padx=(12, 2))
        self.vars["export_fs"] = tk.StringVar(value="48000")
        ttk.Combobox(exp, values=["44100", "48000"], width=7, state="readonly",
                     textvariable=self.vars["export_fs"]).pack(side="left", padx=2)
        ttk.Label(exp, text="形式").pack(side="left", padx=(12, 2))
        self.vars["export_format"] = tk.StringVar(value="FLAC")
        ttk.Combobox(exp, values=["FLAC", "WAV"], width=6, state="readonly",
                     textvariable=self.vars["export_format"]).pack(side="left", padx=2)
        self.export_btn = ttk.Button(exp, text="音源を書き出す…", command=self._export)
        self.export_btn.pack(side="left", padx=12)
        ttk.Label(exp, text="スマホでは「1曲リピート」で再生", foreground="#666").pack(side="left")

        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=8)
        self.start_btn = ttk.Button(bar, text="▶ 測定開始", command=self._start)
        self.start_btn.pack(side="left", padx=4)
        self.stop_btn = ttk.Button(bar, text="■ 測定停止", command=self._stop, state="disabled")
        self.stop_btn.pack(side="left", padx=4)
        ttk.Button(bar, text="保存フォルダを開く", command=self._open_folder).pack(side="left", padx=4)
        self.state_lbl = ttk.Label(bar, text="停止中", font=("", 11, "bold"))
        self.state_lbl.pack(side="left", padx=16)

        stat = ttk.LabelFrame(self, text="状態")
        stat.pack(fill="x", padx=8, pady=6)
        self.stat_vars = {}
        items = [("elapsed", "測定経過"), ("play", "累計再生時間"), ("noise", "ノイズ件数"),
                 ("signal", "信号"), ("run", "現在の連続再生"), ("other", "その他の音 件数"),
                 ("level", "基本波レベル"), ("maxrun", "最大連続再生"), ("overflow", "入力の取りこぼし"),
                 ("floor", "雑音の床（再生中）"), ("qfloor", "無音の床")]
        for i, (k, label) in enumerate(items):
            ttk.Label(stat, text=label).grid(row=i // 3, column=(i % 3) * 2, sticky="w", padx=6, pady=2)
            self.stat_vars[k] = tk.StringVar(value="-")
            ttk.Label(stat, textvariable=self.stat_vars[k], font=("", 11, "bold"), width=13).grid(
                row=i // 3, column=(i % 3) * 2 + 1, sticky="w", padx=6, pady=2)

        # 入力ゲインの目安：メーター（緑の帯が適正範囲）と判定文
        ttk.Label(stat, text="入力ゲイン").grid(row=4, column=0, sticky="w", padx=6, pady=4)
        self.meter = tk.Canvas(stat, width=300, height=36, highlightthickness=0, bg="#ddd")
        self.meter.grid(row=4, column=1, columnspan=2, sticky="w", padx=6, pady=4)
        self.gain_msg = tk.Label(stat, text="測定を始めると、入力ゲインが適切か表示します",
                                 fg=GAIN_COLORS["none"], font=("", 10, "bold"), anchor="w", justify="left",
                                 wraplength=560)
        self.gain_msg.grid(row=4, column=3, columnspan=3, sticky="w", padx=6, pady=4)
        self._draw_meter(None, None)

        lst = ttk.LabelFrame(self, text="出来事（ノイズ・その他の音の行をダブルクリックで再生）")
        lst.pack(fill="both", expand=True, padx=8, pady=6)
        cols = ("kind", "time", "play", "peak", "over", "length", "file")
        heads = ("種別", "発生時刻", "再生時間", "ピーク[dBFS]", "床との差[dB]", "長さ[秒]", "ファイル")
        widths = (95, 195, 70, 95, 95, 65, 380)
        self.tree = ttk.Treeview(lst, columns=cols, show="headings")
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, anchor="w")
        sb = ttk.Scrollbar(lst, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", self._open_selected)

    # ------------------------------------------------------------------ 機器
    def _load_devices(self):
        try:
            self.inputs, self.outputs = list_devices()
        except Exception as e:
            messagebox.showerror("音の機器を読めません", str(e))
            self.inputs, self.outputs = [], []
        self.out_cb["values"] = [o[0] for o in self.outputs]
        self.in_cb["values"] = [i[0] for i in self.inputs]
        if self.outputs:
            self.out_cb.current(0)
        if self.inputs:
            self.in_cb.current(0)
            self._on_input_changed()

    def _apply_mode(self):
        external = self.vars["mode"].get() == "external"
        # 外部デバイスから流すときは PC から音を出さないので、出力機器は選べなくする
        self.out_cb.configure(state="disabled" if external else "readonly")

    def _on_input_changed(self):
        idx = self.in_cb.current()
        if 0 <= idx < len(self.inputs):
            d = self.inputs[idx][2]
            self.ch_spin.configure(to=d["max_input_channels"])
            self.vars["input_fs"].set(str(int(d["default_samplerate"])))

    # ------------------------------------------------------------------ 設定の保存・読込
    def _collect(self) -> MonitorSettings:
        out_idx = self.out_cb.current()
        in_idx = self.in_cb.current()
        if in_idx < 0:
            raise ValueError("入力（IEM カプラー）を選んでください")
        v = {k: str(self.vars[k].get()).strip() for k in self.vars}
        try:
            external = v["mode"] == "external"
            if not external and out_idx < 0:
                raise ValueError("出力（イヤホン）を選んでください")
            return MonitorSettings(
                output_device=None if external else self.outputs[out_idx][1],
                input_device=self.inputs[in_idx][1],
                input_channel=int(v["input_channel"]),
                input_fs=int(float(v["input_fs"])),
                freq=float(v["freq"]),
                output_level_db=min(0.0, float(v["output_level_db"])),
                presence_db=float(v["presence_db"]),
                sensitivity_db=float(v["sensitivity_db"]),
                other_enabled=bool(self.vars["other_enabled"].get()),
                other_db=float(v["other_db"]),
                pre_s=float(v["pre_s"]),
                post_s=float(v["post_s"]),
                out_dir=v["out_dir"],
            )
        except (ValueError, IndexError) as e:
            if "選んでください" in str(e):
                raise
            raise ValueError("数値の欄に数字以外が入っています")

    def _save_settings(self):
        data = {k: var.get() for k, var in self.vars.items()}
        data["output_label"] = self.out_cb.get()
        data["input_label"] = self.in_cb.get()
        try:
            SETTINGS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _load_settings(self):
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for k, var in self.vars.items():
            if k in data:
                var.set(data[k])
        # 機器の番号は差し替えで変わるので、表示名で探し直す
        for cb, key in ((self.out_cb, "output_label"), (self.in_cb, "input_label")):
            name = data.get(key, "").split(": ", 1)[-1]
            for i, label in enumerate(cb["values"]):
                if label.split(": ", 1)[-1] == name:
                    cb.current(i)
                    break
        if "input_channel" in data:
            self.vars["input_channel"].set(data["input_channel"])

    # ------------------------------------------------------------------ 操作
    def _browse(self):
        d = filedialog.askdirectory(initialdir=self.vars["out_dir"].get())
        if d:
            self.vars["out_dir"].set(d)

    def _start(self):
        try:
            st = self._collect()
            Path(st.out_dir).mkdir(parents=True, exist_ok=True)
            self.engine = MonitorEngine(st, on_event=self.events.put)
            self.engine.start()
        except Exception as e:
            if self.engine is not None:
                self.engine.stop()
            self.engine = None
            messagebox.showerror("開始できません", str(e))
            return
        self._save_settings()
        self.tree.delete(*self.tree.get_children())
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.state_lbl.configure(text=f"● 測定中  →  {self.engine.session_dir}", foreground="#c00")

    def _stop(self):
        if self.engine is None:
            return
        eng, self.engine = self.engine, None
        eng.stop()
        self._drain_events()
        self._show_stats(eng)
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self.state_lbl.configure(text=f"停止中（結果: {eng.session_dir}）", foreground="")
        self.last_session = eng.session_dir

    def _open_folder(self):
        # 測定中ならその回のフォルダ、停止後なら直前の回のフォルダ、どちらも無ければ保存先
        path = (self.engine.session_dir if self.engine else getattr(self, "last_session", None)) \
            or self.vars["out_dir"].get()
        _open_path(path)

    def _open_selected(self, _event):
        sel = self.tree.selection()
        if not sel:
            return
        name = self.tree.item(sel[0], "values")[6]
        folder = self.engine.session_dir if self.engine else getattr(self, "last_session", None)
        if name.endswith(".wav") and folder:
            p = Path(folder) / name
            if p.exists():
                _open_path(p)
            else:
                messagebox.showinfo("まだ保存中です", "ノイズ後の録音がそろうと保存されます。数秒後にもう一度開いてください。")

    # ------------------------------------------------------------------ 音源の書き出し
    def _export(self):
        try:
            freq = float(self.vars["freq"].get())
            level = float(self.vars["output_level_db"].get())
            minutes = float(self.vars["export_minutes"].get())
            fs = int(self.vars["export_fs"].get())
            if minutes <= 0 or level > 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("書き出せません", "周波数・出力レベル（0 以下）・長さ（0 より大きい）を数字で入れてください")
            return
        ext = self.vars["export_format"].get().lower()
        path = filedialog.asksaveasfilename(
            title="音源の保存先", defaultextension="." + ext,
            initialfile=default_file_name(freq, level, minutes, fs, ext),
            filetypes=[(ext.upper(), "*." + ext)])
        if not path:
            return
        self.export_btn.configure(state="disabled", text="書き出し中…")

        def work():
            try:
                f = export_tone(path, freq, level, minutes, fs)
                self.ui_calls.put(lambda: self._export_done(path, f, freq, minutes, None))
            except Exception as e:
                self.ui_calls.put(lambda: self._export_done(path, 0, freq, minutes, str(e)))

        threading.Thread(target=work, daemon=True).start()

    def _export_done(self, path, f, requested, minutes, err):
        self.export_btn.configure(state="normal", text="音源を書き出す…")
        if err:
            messagebox.showerror("書き出せませんでした", err)
            return
        note = ""
        if abs(f - requested) > 1e-9:
            # ループの継ぎ目をなめらかにするため 0.1 Hz 単位に丸めた。測定側も同じ周波数にそろえる
            self.vars["freq"].set(f"{f:g}")
            note = f"\n周波数を {f:g} Hz に丸めました（テスト周波数の欄も合わせて変更しました）。"
        messagebox.showinfo("書き出しました", (
            f"{path}\n\n{f:g} Hz・{minutes:g} 分。{note}\n\n"
            "スマホなどにコピーし、「1曲リピート」で再生してください。\n"
            "ループの継ぎ目でも波形が切れないように作ってあります。\n"
            "それでも継ぎ目でノイズが記録される場合は、プレーヤーが曲の間に隙間を入れています。"
            "長い音源にするか、曲間なし（ギャップレス）再生できるプレーヤーを使ってください。"))

    # ------------------------------------------------------------------ 入力ゲインのメーター
    METER_MIN_DB = -60.0

    def _x(self, db):
        w = int(self.meter["width"])
        return int(w * (max(self.METER_MIN_DB, min(0.0, db)) - self.METER_MIN_DB) / -self.METER_MIN_DB)

    def _draw_meter(self, peak_db, level_db, clipped=False):
        c = self.meter
        c.delete("all")
        h = int(c["height"])
        top = 13   # 上の 13px は目盛りの数字用
        c.create_rectangle(self._x(GAIN_LOW_DB), top, self._x(GAIN_HIGH_DB), h, fill="#bfe6bf", width=0)  # 適正範囲
        if peak_db is not None:
            c.create_rectangle(0, top + 5, self._x(peak_db), h - 5, fill="#c00" if clipped else "#2a62c9", width=0)
        if level_db is not None:
            x = self._x(level_db)
            c.create_line(x, top, x, h, fill="#000", width=2)   # 基本波レベル
        if clipped:
            w = int(c["width"])
            c.create_rectangle(w - 34, top, w, h, fill="#c00", width=0)
            c.create_text(w - 17, (top + h) // 2, text="CLIP", fill="white", font=("", 8, "bold"))
        for db in (-60, -40, -20, -6, 0):
            x = min(self._x(db), int(c["width"]) - 8)
            c.create_text(x + 1, 0, text=f"{db}", anchor="nw", font=("", 7), fill="#444")

    # ------------------------------------------------------------------ 表示の更新
    def _drain_events(self):
        while True:
            try:
                e = self.events.get_nowait()
            except queue.Empty:
                break
            iid = self.tree.insert("", "end", values=(e["kind"], e["time"], e["play"], e["peak"], e["over"],
                                                     e.get("length", ""), e["file"]))
            self.tree.see(iid)

    def _show_stats(self, eng):
        p = eng.processor
        if p is None:
            return
        a = p.analyzer
        sv = self.stat_vars
        sv["elapsed"].set(format_hms(p.total / p.fs))
        sv["play"].set(format_hms(a.play_seconds))
        sv["run"].set(format_hms(a.run_seconds))
        sv["maxrun"].set(format_hms(a.max_run_seconds))
        sv["signal"].set("あり（再生中）" if a.present else "なし")
        sv["level"].set(f"{a.level_db:.1f} dBFS")
        sv["floor"].set(f"{a.floor_db:.1f} dBFS" if a.present else "-")
        sv["noise"].set(str(p.noise_count))
        sv["other"].set(str(p.other_count) if a.cfg.other_enabled else "（記録しない）")
        sv["qfloor"].set(f"{a.other_floor_db:.1f} dBFS" if a.other_floor_db > -119 else "-")
        sv["overflow"].set(str(p.overflow_count))
        state, msg = assess_gain(a)
        self.gain_msg.configure(text=msg, fg=GAIN_COLORS[state])
        self._draw_meter(a.input_peak_db, a.level_db if a.present else None, clipped=(state == "bad"))

    def _tick(self):
        while not self.ui_calls.empty():
            self.ui_calls.get_nowait()()
        self._drain_events()
        if self.engine is not None:
            self._show_stats(self.engine)
            if self.engine.error:
                err = self.engine.error
                self._stop()
                messagebox.showerror("測定が止まりました", err)
        self.after(500, self._tick)

    def _on_close(self):
        if self.engine is not None:
            if not messagebox.askyesno("終了", "測定中です。停止して終了しますか？"):
                return
            self._stop()
        self.destroy()


def _open_path(path):
    path = str(path)
    if sys.platform.startswith("win"):
        os.startfile(path)  # noqa: 関連付けられたアプリで開く（WAV ならプレーヤー）
    elif sys.platform == "darwin":
        os.system(f'open "{path}"')
    else:
        os.system(f'xdg-open "{path}"')


def main():
    try:
        App().mainloop()
    except Exception:
        import traceback
        _write_error_log(traceback.format_exc())
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("IEM ノイズモニター", f"起動できませんでした。\n詳細は {ERROR_LOG} に記録しました。")
        except Exception:
            pass
        raise


if __name__ == "__main__":
    main()
