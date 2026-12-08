"""
IEM ノイズモニター（画面）

イヤホンへテスト用のサイン波を流し続け、IEM カプラーで録音しながら
・信号が出ていた時間（再生時間）を集計し
・プチッというクリックノイズが入ったら、その前後の音を WAV で保存する。
保存ファイル名には「再生時間」と「発生時刻」が入る。
"""

import json
import os
import queue
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from engine import MonitorEngine, MonitorSettings, format_hms

NO_OUTPUT = "(再生しない：スマホなど別の機器から流す)"
SETTINGS_PATH = Path.home() / ".iem_noise_monitor.json"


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
        ("output_level_db", "出力レベル [dBFS]", "-20", "0 が最大。大きすぎると歪みます"),
        ("presence_db", "信号ありの判定 [dBFS]", "-50", "録音された基本波がこれより大きければ「再生中」"),
        ("sensitivity_db", "クリック検出感度 [dB]", "20", "雑音の平常レベルより何 dB 大きければノイズとするか（小さいほど敏感）"),
        ("pre_s", "ノイズ前の保存 [秒]", "2", ""),
        ("post_s", "ノイズ後の保存 [秒]", "2", ""),
    ]

    def __init__(self):
        super().__init__()
        self.title("IEM ノイズモニター")
        self.geometry("1040x720")
        self.engine = None
        self.events: "queue.Queue[dict]" = queue.Queue()
        self.vars = {}
        self._build()
        self._load_devices()
        self._load_settings()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(500, self._tick)

    # ------------------------------------------------------------------ 画面
    def _build(self):
        pad = {"padx": 6, "pady": 3}
        cfg = ttk.LabelFrame(self, text="設定")
        cfg.pack(fill="x", padx=8, pady=6)

        ttk.Label(cfg, text="出力（イヤホン）").grid(row=0, column=0, sticky="w", **pad)
        self.out_cb = ttk.Combobox(cfg, state="readonly", width=70)
        self.out_cb.grid(row=0, column=1, columnspan=3, sticky="we", **pad)

        ttk.Label(cfg, text="入力（IEM カプラー）").grid(row=1, column=0, sticky="w", **pad)
        self.in_cb = ttk.Combobox(cfg, state="readonly", width=70)
        self.in_cb.grid(row=1, column=1, columnspan=3, sticky="we", **pad)
        self.in_cb.bind("<<ComboboxSelected>>", lambda e: self._on_input_changed())

        ttk.Label(cfg, text="入力チャンネル").grid(row=2, column=0, sticky="w", **pad)
        self.vars["input_channel"] = tk.StringVar(value="1")
        self.ch_spin = ttk.Spinbox(cfg, from_=1, to=32, width=6, textvariable=self.vars["input_channel"])
        self.ch_spin.grid(row=2, column=1, sticky="w", **pad)
        ttk.Label(cfg, text="録音のサンプリング周波数").grid(row=2, column=2, sticky="e", **pad)
        self.vars["input_fs"] = tk.StringVar(value="48000")
        ttk.Combobox(cfg, values=["44100", "48000", "96000"], width=8,
                     textvariable=self.vars["input_fs"]).grid(row=2, column=3, sticky="w", **pad)

        for r, (key, label, default, hint) in enumerate(self.FIELDS, start=3):
            ttk.Label(cfg, text=label).grid(row=r, column=0, sticky="w", **pad)
            self.vars[key] = tk.StringVar(value=default)
            ttk.Entry(cfg, width=10, textvariable=self.vars[key]).grid(row=r, column=1, sticky="w", **pad)
            ttk.Label(cfg, text=hint, foreground="#666").grid(row=r, column=2, columnspan=2, sticky="w", **pad)

        r = 3 + len(self.FIELDS)
        ttk.Label(cfg, text="保存先フォルダ").grid(row=r, column=0, sticky="w", **pad)
        self.vars["out_dir"] = tk.StringVar(value=str(Path.home() / "Documents" / "IEMNoiseMonitor"))
        ttk.Entry(cfg, textvariable=self.vars["out_dir"], width=60).grid(row=r, column=1, columnspan=2, sticky="we", **pad)
        ttk.Button(cfg, text="参照…", command=self._browse).grid(row=r, column=3, sticky="w", **pad)
        cfg.columnconfigure(2, weight=1)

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
                 ("signal", "信号"), ("run", "現在の連続再生"), ("maxrun", "最大連続再生"),
                 ("level", "基本波レベル"), ("floor", "雑音の平常レベル"), ("overflow", "入力の取りこぼし")]
        for i, (k, label) in enumerate(items):
            ttk.Label(stat, text=label).grid(row=i // 3, column=(i % 3) * 2, sticky="w", padx=6, pady=2)
            self.stat_vars[k] = tk.StringVar(value="-")
            ttk.Label(stat, textvariable=self.stat_vars[k], font=("", 11, "bold"), width=13).grid(
                row=i // 3, column=(i % 3) * 2 + 1, sticky="w", padx=6, pady=2)

        lst = ttk.LabelFrame(self, text="出来事（ノイズの行をダブルクリックで再生）")
        lst.pack(fill="both", expand=True, padx=8, pady=6)
        cols = ("kind", "time", "play", "peak", "over", "file")
        heads = ("種別", "発生時刻", "再生時間", "ピーク[dBFS]", "床との差[dB]", "ファイル")
        widths = (110, 190, 80, 90, 90, 420)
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
        self.out_cb["values"] = [NO_OUTPUT] + [o[0] for o in self.outputs]
        self.in_cb["values"] = [i[0] for i in self.inputs]
        self.out_cb.current(0)
        if self.inputs:
            self.in_cb.current(0)
            self._on_input_changed()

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
        v = {k: self.vars[k].get().strip() for k in self.vars}
        try:
            return MonitorSettings(
                output_device=None if out_idx <= 0 else self.outputs[out_idx - 1][1],
                input_device=self.inputs[in_idx][1],
                input_channel=int(v["input_channel"]),
                input_fs=int(float(v["input_fs"])),
                freq=float(v["freq"]),
                output_level_db=min(0.0, float(v["output_level_db"])),
                presence_db=float(v["presence_db"]),
                sensitivity_db=float(v["sensitivity_db"]),
                pre_s=float(v["pre_s"]),
                post_s=float(v["post_s"]),
                out_dir=v["out_dir"],
            )
        except ValueError:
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
        name = self.tree.item(sel[0], "values")[5]
        folder = self.engine.session_dir if self.engine else getattr(self, "last_session", None)
        if name.endswith(".wav") and folder:
            p = Path(folder) / name
            if p.exists():
                _open_path(p)
            else:
                messagebox.showinfo("まだ保存中です", "ノイズ後の録音がそろうと保存されます。数秒後にもう一度開いてください。")

    # ------------------------------------------------------------------ 表示の更新
    def _drain_events(self):
        while True:
            try:
                e = self.events.get_nowait()
            except queue.Empty:
                break
            iid = self.tree.insert("", "end", values=(e["kind"], e["time"], e["play"], e["peak"], e["over"], e["file"]))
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
        sv["overflow"].set(str(p.overflow_count))

    def _tick(self):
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


if __name__ == "__main__":
    App().mainloop()
