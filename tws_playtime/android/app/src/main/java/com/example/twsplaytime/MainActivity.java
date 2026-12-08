package com.example.twsplaytime;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.widget.Button;
import android.widget.TextView;

import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/** 記録の開始・停止ボタンと、集計結果の表示。 */
public class MainActivity extends Activity {

    /** 曲の切り替わりなど、この時間以内の停止は連続再生とみなす */
    private static final long MERGE_GAP_MS = 10_000;
    private static final int REQ_PERMISSIONS = 1;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private final SimpleDateFormat timeFmt = new SimpleDateFormat("MM/dd HH:mm:ss", Locale.JAPAN);

    private TextView statusView;
    private TextView resultView;
    private Button startButton;
    private Button stopButton;

    // 画面を開いている間は 2 秒ごとに表示を更新する（再生中の区間の時間を伸ばして見せるため）
    private final Runnable refresher = new Runnable() {
        @Override
        public void run() {
            refresh();
            handler.postDelayed(this, 2000);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        statusView = findViewById(R.id.status);
        resultView = findViewById(R.id.result);
        startButton = findViewById(R.id.btn_start);
        stopButton = findViewById(R.id.btn_stop);

        startButton.setOnClickListener(v -> startRecordingWithPermissions());
        stopButton.setOnClickListener(v -> startService(
                new Intent(this, RecorderService.class).setAction(RecorderService.ACTION_STOP)));
        findViewById(R.id.btn_share).setOnClickListener(v -> shareCsv());
        findViewById(R.id.btn_share_battery).setOnClickListener(v -> shareBatteryCsv());
        findViewById(R.id.btn_clear).setOnClickListener(v -> confirmClear());
    }

    @Override
    protected void onResume() {
        super.onResume();
        handler.post(refresher);
    }

    @Override
    protected void onPause() {
        handler.removeCallbacks(refresher);
        super.onPause();
    }

    // ---- 記録開始（必要な許可をそろえてから） ----

    private void startRecordingWithPermissions() {
        List<String> need = new ArrayList<>();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S
                && checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) != PackageManager.PERMISSION_GRANTED) {
            need.add(Manifest.permission.BLUETOOTH_CONNECT);
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            need.add(Manifest.permission.POST_NOTIFICATIONS);
        }
        // Fast Pair の電波広告（左右別の電池残量）を受け取るための許可。無くても再生時間の記録はできる
        String scanPerm = Build.VERSION.SDK_INT >= Build.VERSION_CODES.S
                ? Manifest.permission.BLUETOOTH_SCAN : Manifest.permission.ACCESS_FINE_LOCATION;
        if (checkSelfPermission(scanPerm) != PackageManager.PERMISSION_GRANTED) {
            need.add(scanPerm);
        }
        if (need.isEmpty()) {
            startRecording();
        } else {
            requestPermissions(need.toArray(new String[0]), REQ_PERMISSIONS);
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(requestCode, permissions, results);
        if (requestCode != REQ_PERMISSIONS) return;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S
                && checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) != PackageManager.PERMISSION_GRANTED) {
            new AlertDialog.Builder(this)
                    .setMessage("「付近のデバイス」の許可が無いと、イヤホンの再生状態を受け取れません。")
                    .setPositiveButton("OK", null)
                    .show();
            return;
        }
        startRecording();  // 通知の許可は無くても記録はできる
    }

    private void startRecording() {
        if (EventStore.isRecording(EventStore.readAll(this))) return;  // 二重開始を防ぐ
        startForegroundService(new Intent(this, RecorderService.class).setAction(RecorderService.ACTION_START));
        handler.postDelayed(this::refresh, 500);
    }

    // ---- 表示 ----

    private void refresh() {
        List<PlayEvent> events = EventStore.readAll(this);
        boolean recording = EventStore.isRecording(events);
        startButton.setEnabled(!recording);
        stopButton.setEnabled(recording);
        statusView.setText(recording ? "● 記録中（画面を閉じても続きます）" : "停止中");
        String battery = batteryText(recording);

        List<SessionCalculator.DeviceSummary> list =
                SessionCalculator.summarize(events, System.currentTimeMillis(), MERGE_GAP_MS);
        if (list.isEmpty()) {
            resultView.setText(battery + (recording
                    ? "イヤホンで音楽を再生すると、ここに結果が出ます。"
                    : "「記録開始」を押してから、イヤホンで音楽を再生してください。"));
            return;
        }

        StringBuilder sb = new StringBuilder(battery);
        sb.append("※ ").append(MERGE_GAP_MS / 1000).append(" 秒以内の停止は連続再生として計算\n\n");
        for (SessionCalculator.DeviceSummary d : list) {
            SessionCalculator.Session lg = d.longest();
            sb.append("■ ").append(d.name.isEmpty() ? "(名前不明)" : d.name)
              .append("\n   ").append(d.address).append('\n');
            sb.append("最大連続再生: ").append(SessionCalculator.formatDuration(lg.durationMillis()))
              .append("（").append(lg.reason.label).append("）\n");
            sb.append("合計再生　　: ").append(SessionCalculator.formatDuration(d.totalMillis()))
              .append("（").append(d.sessions.size()).append(" 区間）\n");
            for (int i = d.sessions.size() - 1; i >= 0; i--) {  // 新しい順
                SessionCalculator.Session s = d.sessions.get(i);
                sb.append("  ").append(timeFmt.format(new Date(s.start)))
                  .append(" から ").append(SessionCalculator.formatDuration(s.durationMillis()))
                  .append("  ").append(s.reason.label).append('\n');
            }
            sb.append('\n');
        }
        resultView.setText(sb.toString());
    }

    // ---- 電池残量 ----

    /** 経路・機器ごとの最新の電池残量。 */
    private String batteryText(boolean recording) {
        List<BatteryEvent> all = BatteryStore.readAll(this);
        Map<String, BatteryEvent> latest = new LinkedHashMap<>();
        for (BatteryEvent e : all) {
            BatteryEvent.Source src = e.source == BatteryEvent.Source.INITIAL ? BatteryEvent.Source.DEVICE : e.source;
            latest.put(src + "|" + e.address, e);
        }
        StringBuilder sb = new StringBuilder("■ 電池残量（最新）\n");
        if (latest.isEmpty()) {
            sb.append(recording ? "  まだ届いていません\n" : "  記録中に届いた残量がここに出ます\n");
        }
        for (BatteryEvent e : latest.values()) {
            sb.append("  [").append(e.source.label).append("] ");
            if (e.source == BatteryEvent.Source.FAST_PAIR) {
                sb.append(e.rssi).append(" dBm\n    ");
            } else {
                sb.append(e.name.isEmpty() ? e.address : e.name).append("\n    ");
            }
            sb.append(e.describe()).append("  (").append(timeFmt.format(new Date(e.timeMillis))).append(")\n");
            if (e.source == BatteryEvent.Source.HFP_VENDOR) sb.append("    ").append(e.raw).append('\n');
        }
        if (recording && !BatteryMonitor.fastPairScanning) {
            sb.append("  ※ Fast Pair 広告の受信が止まっています（「付近のデバイス」/位置情報の許可を確認）\n");
        } else if (recording && BatteryMonitor.fastPairWithoutBattery > 0
                && !latest.keySet().toString().contains(BatteryEvent.Source.FAST_PAIR.name())) {
            sb.append("  ※ Fast Pair 広告は届いていますが、電池残量が入っていません\n");
        }
        sb.append("  ※ 左右別の値が出るのは Fast Pair 広告、または LE Audio で左右が別機器になる TWS だけです\n\n");
        return sb.toString();
    }

    private void shareBatteryCsv() {
        SimpleDateFormat iso = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.JAPAN);
        StringBuilder sb = new StringBuilder("time,source,device,address,level,left,right,case,charging,rssi_dbm,raw\n");
        for (BatteryEvent e : BatteryStore.readAll(this)) {
            StringBuilder charging = new StringBuilder();
            if ((e.chargingMask & 1) != 0) charging.append("L");
            if ((e.chargingMask & 2) != 0) charging.append("R");
            if ((e.chargingMask & 4) != 0) charging.append("C");
            sb.append(iso.format(new Date(e.timeMillis))).append(',')
              .append(e.source.label).append(',')
              .append(e.name.replace(',', ' ')).append(',')
              .append(e.address).append(',')
              .append(blank(e.level)).append(',')
              .append(blank(e.left)).append(',')
              .append(blank(e.right)).append(',')
              .append(blank(e.caseLevel)).append(',')
              .append(charging).append(',')
              .append(e.source == BatteryEvent.Source.FAST_PAIR ? String.valueOf(e.rssi) : "").append(',')
              .append(e.raw).append('\n');
        }
        Intent send = new Intent(Intent.ACTION_SEND)
                .setType("text/plain")
                .putExtra(Intent.EXTRA_SUBJECT, "TWS 電池ログ")
                .putExtra(Intent.EXTRA_TEXT, sb.toString());
        startActivity(Intent.createChooser(send, "電池ログを共有"));
    }

    private static String blank(int v) {
        return v < 0 ? "" : String.valueOf(v);
    }

    // ---- CSV 共有・消去 ----

    private void shareCsv() {
        List<SessionCalculator.DeviceSummary> list = SessionCalculator.summarize(
                EventStore.readAll(this), System.currentTimeMillis(), MERGE_GAP_MS);
        SimpleDateFormat iso = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.JAPAN);
        StringBuilder sb = new StringBuilder("device,name,start,end,duration_sec,duration,end_reason,merged_parts\n");
        for (SessionCalculator.DeviceSummary d : list) {
            for (SessionCalculator.Session s : d.sessions) {
                sb.append(d.address).append(',').append(d.name.replace(',', ' ')).append(',')
                  .append(iso.format(new Date(s.start))).append(',')
                  .append(iso.format(new Date(s.end))).append(',')
                  .append(s.durationMillis() / 1000).append(',')
                  .append(SessionCalculator.formatDuration(s.durationMillis())).append(',')
                  .append(s.reason.label).append(',')
                  .append(s.parts).append('\n');
            }
        }
        Intent send = new Intent(Intent.ACTION_SEND)
                .setType("text/plain")
                .putExtra(Intent.EXTRA_SUBJECT, "TWS 再生時間")
                .putExtra(Intent.EXTRA_TEXT, sb.toString());
        startActivity(Intent.createChooser(send, "CSV を共有"));
    }

    private void confirmClear() {
        if (EventStore.isRecording(EventStore.readAll(this))) {
            new AlertDialog.Builder(this).setMessage("記録を停止してから消去してください。")
                    .setPositiveButton("OK", null).show();
            return;
        }
        new AlertDialog.Builder(this)
                .setMessage("これまでの記録（再生時間と電池ログ）をすべて消去します。")
                .setPositiveButton("消去", (dlg, w) -> {
                    EventStore.clear(this);
                    BatteryStore.clear(this);
                    refresh();
                })
                .setNegativeButton("キャンセル", null)
                .show();
    }
}
