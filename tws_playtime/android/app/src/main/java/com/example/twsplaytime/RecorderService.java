package com.example.twsplaytime;

import android.annotation.SuppressLint;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.bluetooth.BluetoothA2dp;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothManager;
import android.bluetooth.BluetoothProfile;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;

/**
 * 画面を閉じても動き続ける記録係。
 * Bluetooth の部品が出す「A2DP の再生状態が変わった」「接続状態が変わった」という
 * 公式の通知（ブロードキャスト）を受け取り、時刻と一緒に EventStore へ書き込む。
 */
public class RecorderService extends Service {

    public static final String ACTION_START = "com.example.twsplaytime.START";
    public static final String ACTION_STOP = "com.example.twsplaytime.STOP";

    private static final String CHANNEL_ID = "recording";
    private static final int NOTIFICATION_ID = 1;

    private boolean receiverRegistered = false;
    private BatteryMonitor battery;   // TWS の電池残量の記録係

    private final BroadcastReceiver receiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            BluetoothDevice dev = intent.getParcelableExtra(BluetoothDevice.EXTRA_DEVICE);
            if (dev == null) return;
            int state = intent.getIntExtra(BluetoothProfile.EXTRA_STATE, -1);
            long now = System.currentTimeMillis();

            PlayEvent.Kind kind = null;
            if (BluetoothA2dp.ACTION_PLAYING_STATE_CHANGED.equals(intent.getAction())) {
                if (state == BluetoothA2dp.STATE_PLAYING) kind = PlayEvent.Kind.START;
                else if (state == BluetoothA2dp.STATE_NOT_PLAYING) kind = PlayEvent.Kind.STOP;
            } else if (BluetoothA2dp.ACTION_CONNECTION_STATE_CHANGED.equals(intent.getAction())) {
                if (state == BluetoothProfile.STATE_DISCONNECTED) kind = PlayEvent.Kind.DISCONNECT;
            }
            if (kind != null) {
                EventStore.append(context, new PlayEvent(now, kind, dev.getAddress(), nameOf(dev)));
            }
        }
    };

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? null : intent.getAction();

        if (ACTION_STOP.equals(action)) {
            EventStore.append(this, new PlayEvent(System.currentTimeMillis(), PlayEvent.Kind.REC_STOP, "", ""));
            stopBattery();
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
            return START_NOT_STICKY;
        }

        startInForeground();
        if (ACTION_START.equals(action)) {
            EventStore.append(this, new PlayEvent(System.currentTimeMillis(), PlayEvent.Kind.REC_START, "", ""));
        }
        // intent が null ＝ システムに止められたあと自動で再起動された。記録は続きとして扱う
        registerIfNeeded();
        recordAlreadyPlayingDevices();
        if (battery == null) {
            battery = new BatteryMonitor(this);
            // 記録開始時だけ、その時点の残量も問い合わせる（自動再起動のときは通知を待つだけにする）
            battery.start(ACTION_START.equals(action));
        }
        // 電池の都合でシステムに止められても、自動で立ち上げ直してもらう
        return START_STICKY;
    }

    private void startInForeground() {
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel(CHANNEL_ID, "再生時間の記録", NotificationManager.IMPORTANCE_LOW));

        PendingIntent open = PendingIntent.getActivity(this, 0,
                new Intent(this, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        Notification n = new Notification.Builder(this, CHANNEL_ID)
                .setSmallIcon(android.R.drawable.stat_sys_headset)
                .setContentTitle("TWS 再生時間を記録中")
                .setContentText("タップで結果を表示")
                .setContentIntent(open)
                .setOngoing(true)
                .build();

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIFICATION_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE);
        } else {
            startForeground(NOTIFICATION_ID, n);
        }
    }

    private void registerIfNeeded() {
        if (receiverRegistered) return;
        IntentFilter f = new IntentFilter();
        f.addAction(BluetoothA2dp.ACTION_PLAYING_STATE_CHANGED);
        f.addAction(BluetoothA2dp.ACTION_CONNECTION_STATE_CHANGED);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            // 通知の送り主は Bluetooth のシステムアプリなので、外部からの受信を許可しておく
            registerReceiver(receiver, f, Context.RECEIVER_EXPORTED);
        } else {
            registerReceiver(receiver, f);
        }
        receiverRegistered = true;
    }

    /**
     * 記録開始の時点ですでに再生中だと「再生開始」の通知は来ないので、
     * いまの状態を問い合わせて開始として記録しておく。
     */
    private void recordAlreadyPlayingDevices() {
        BluetoothManager bm = getSystemService(BluetoothManager.class);
        BluetoothAdapter adapter = bm == null ? null : bm.getAdapter();
        if (adapter == null) return;
        final Context ctx = getApplicationContext();
        try {
            adapter.getProfileProxy(ctx, new BluetoothProfile.ServiceListener() {
                @SuppressLint("MissingPermission")
                @Override
                public void onServiceConnected(int profile, BluetoothProfile proxy) {
                    BluetoothA2dp a2dp = (BluetoothA2dp) proxy;
                    try {
                        long now = System.currentTimeMillis();
                        for (BluetoothDevice d : a2dp.getConnectedDevices()) {
                            if (a2dp.isA2dpPlaying(d)) {
                                EventStore.append(ctx, new PlayEvent(now, PlayEvent.Kind.START, d.getAddress(), nameOf(d)));
                            }
                        }
                    } catch (SecurityException ignored) {
                        // 権限が無いときは何もしない（以降の通知だけで記録する）
                    } finally {
                        adapter.closeProfileProxy(BluetoothProfile.A2DP, proxy);
                    }
                }

                @Override
                public void onServiceDisconnected(int profile) {}
            }, BluetoothProfile.A2DP);
        } catch (SecurityException ignored) {
        }
    }

    @SuppressLint("MissingPermission")
    static String nameOf(BluetoothDevice d) {
        try {
            String n = d.getName();
            return n == null ? "" : n;
        } catch (SecurityException e) {
            return "";
        }
    }

    private void stopBattery() {
        if (battery != null) {
            battery.stop();
            battery = null;
        }
    }

    @Override
    public void onDestroy() {
        stopBattery();
        if (receiverRegistered) {
            unregisterReceiver(receiver);
            receiverRegistered = false;
        }
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
