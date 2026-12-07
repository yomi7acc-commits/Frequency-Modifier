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
import java.util.List;
import java.util.Locale;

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

        List<SessionCalculator.DeviceSummary> list =
                SessionCalculator.summarize(events, System.currentTimeMillis(), MERGE_GAP_MS);
        if (list.isEmpty()) {
            resultView.setText(recording
                    ? "イヤホンで音楽を再生すると、ここに結果が出ます。"
                    : "「記録開始」を押してから、イヤホンで音楽を再生してください。");
            return;
        }

        StringBuilder sb = new StringBuilder();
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
                .setMessage("これまでの記録をすべて消去します。")
                .setPositiveButton("消去", (dlg, w) -> { EventStore.clear(this); refresh(); })
                .setNegativeButton("キャンセル", null)
                .show();
    }
}
