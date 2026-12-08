package com.example.twsplaytime;

import android.Manifest;
import android.annotation.SuppressLint;
import android.bluetooth.BluetoothA2dp;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothHeadset;
import android.bluetooth.BluetoothManager;
import android.bluetooth.BluetoothProfile;
import android.bluetooth.le.BluetoothLeScanner;
import android.bluetooth.le.ScanCallback;
import android.bluetooth.le.ScanFilter;
import android.bluetooth.le.ScanResult;
import android.bluetooth.le.ScanSettings;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.ParcelUuid;
import android.util.Log;

import java.lang.reflect.Method;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.Map;

/**
 * TWS の電池残量を、受け取れる経路すべてで記録する。
 *
 * 1. 端末の電池通知: Android が機器ごとに出す残量の通知。たいていは左右まとめた1つの値だが、
 *    LE Audio の TWS では左右が別々の機器になるので、左右別に届く。
 * 2. HFP 独自通知: イヤホンがハンズフリー通話の回線で送る独自の文字列（Apple 方式など）。
 * 3. Fast Pair 広告: Fast Pair 対応の TWS が出す電波広告。左・右・ケースが別々に入っている。
 *    ただし広告には「どのイヤホンか」を示す情報が無く、送信元アドレスも定期的に変わる。
 *    近くに Fast Pair 対応機が何台もあると区別できないので、電波強度も一緒に記録する。
 */
public class BatteryMonitor {
    private static final String TAG = "TwsPlaytime";

    // Android 内部の通知（公開 API ではないが、BLUETOOTH_CONNECT 権限を持つアプリに届く）
    private static final String ACTION_BATTERY_LEVEL_CHANGED = "android.bluetooth.device.action.BATTERY_LEVEL_CHANGED";
    private static final String EXTRA_BATTERY_LEVEL = "android.bluetooth.device.extra.BATTERY_LEVEL";

    // HFP 独自通知の会社番号（Apple / Plantronics / Google）
    private static final int[] VENDOR_COMPANY_IDS = {76, 85, 224};

    private static final ParcelUuid FAST_PAIR_UUID = ParcelUuid.fromString("0000FE2C-0000-1000-8000-00805F9B34FB");
    private static final long FP_HEARTBEAT_MS = 5 * 60_000;      // 同じ値でも 5 分ごとには記録する
    private static final long SCAN_RESTART_MS = 20 * 60_000;     // Android は 30 分続く検索を弱めるので、その前に掛け直す

    private final Context ctx;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private boolean receiversRegistered = false;
    private BluetoothLeScanner scanner;
    private boolean scanning = false;

    // Fast Pair 広告は毎秒のように届くので、値が変わったとき（と 5 分ごと）だけ記録する
    private final Map<String, String> lastFpKey = new HashMap<>();
    private final Map<String, Long> lastFpTime = new HashMap<>();
    /** 電池情報が入っていない Fast Pair 広告を受け取った回数（画面で状況を知らせるため） */
    public static volatile int fastPairWithoutBattery = 0;
    /** Fast Pair 広告の検索ができているか（権限が無いなどで止まっていれば false） */
    public static volatile boolean fastPairScanning = false;

    public BatteryMonitor(Context ctx) {
        this.ctx = ctx.getApplicationContext();
    }

    // ------------------------------------------------------------------ 開始・停止
    public void start(boolean recordInitial) {
        registerReceivers();
        startFastPairScan();
        if (recordInitial) recordCurrentLevels();
    }

    public void stop() {
        handler.removeCallbacksAndMessages(null);
        stopFastPairScan();
        if (receiversRegistered) {
            ctx.unregisterReceiver(receiver);
            receiversRegistered = false;
        }
    }

    // ------------------------------------------------------------------ 1 と 2: 通知の受信
    private final BroadcastReceiver receiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context c, Intent intent) {
            BluetoothDevice dev = intent.getParcelableExtra(BluetoothDevice.EXTRA_DEVICE);
            String addr = dev == null ? "" : dev.getAddress();
            String name = dev == null ? "" : RecorderService.nameOf(dev);
            long now = System.currentTimeMillis();

            if (ACTION_BATTERY_LEVEL_CHANGED.equals(intent.getAction())) {
                int level = intent.getIntExtra(EXTRA_BATTERY_LEVEL, -1);
                BatteryStore.append(ctx, BatteryEvent.single(now, BatteryEvent.Source.DEVICE, addr, name, level, ""));
            } else if (BluetoothHeadset.ACTION_VENDOR_SPECIFIC_HEADSET_EVENT.equals(intent.getAction())) {
                String cmd = intent.getStringExtra(BluetoothHeadset.EXTRA_VENDOR_SPECIFIC_HEADSET_EVENT_CMD);
                Object[] args = (Object[]) intent.getSerializableExtra(BluetoothHeadset.EXTRA_VENDOR_SPECIFIC_HEADSET_EVENT_ARGS);
                int level = BatteryParsers.parseHfpVendorBattery(cmd, args);
                String raw = cmd + "=" + (args == null ? "" : Arrays.toString(args));
                BatteryStore.append(ctx, BatteryEvent.single(now, BatteryEvent.Source.HFP_VENDOR, addr, name, level, raw));
            }
        }
    };

    private void registerReceivers() {
        if (receiversRegistered) return;
        IntentFilter f = new IntentFilter();
        f.addAction(ACTION_BATTERY_LEVEL_CHANGED);
        f.addAction(BluetoothHeadset.ACTION_VENDOR_SPECIFIC_HEADSET_EVENT);
        // HFP 独自通知は「会社番号」の分類を付けて登録したアプリにだけ届く
        for (int id : VENDOR_COMPANY_IDS) {
            f.addCategory(BluetoothHeadset.VENDOR_SPECIFIC_HEADSET_EVENT_COMPANY_ID_CATEGORY + "." + id);
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            ctx.registerReceiver(receiver, f, Context.RECEIVER_EXPORTED);
        } else {
            ctx.registerReceiver(receiver, f);
        }
        receiversRegistered = true;
    }

    /** 記録開始時点の残量を問い合わせる。Android 内部の機能なので、使えない機種では何もしない。 */
    private void recordCurrentLevels() {
        BluetoothManager bm = ctx.getSystemService(BluetoothManager.class);
        BluetoothAdapter adapter = bm == null ? null : bm.getAdapter();
        if (adapter == null) return;
        try {
            adapter.getProfileProxy(ctx, new BluetoothProfile.ServiceListener() {
                @SuppressLint("MissingPermission")
                @Override
                public void onServiceConnected(int profile, BluetoothProfile proxy) {
                    try {
                        Method m = BluetoothDevice.class.getMethod("getBatteryLevel");
                        long now = System.currentTimeMillis();
                        for (BluetoothDevice d : proxy.getConnectedDevices()) {
                            int level = (Integer) m.invoke(d);
                            if (level >= 0) {
                                BatteryStore.append(ctx, BatteryEvent.single(now, BatteryEvent.Source.INITIAL,
                                        d.getAddress(), RecorderService.nameOf(d), level, ""));
                            }
                        }
                    } catch (Throwable t) {
                        Log.i(TAG, "記録開始時の残量は取得できない機種です: " + t);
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

    // ------------------------------------------------------------------ 3: Fast Pair 広告
    private boolean canScan() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            return ctx.checkSelfPermission(Manifest.permission.BLUETOOTH_SCAN) == PackageManager.PERMISSION_GRANTED;
        }
        return ctx.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED;
    }

    private final ScanCallback scanCallback = new ScanCallback() {
        @Override
        public void onScanResult(int callbackType, ScanResult result) {
            if (result.getScanRecord() == null) return;
            byte[] data = result.getScanRecord().getServiceData(FAST_PAIR_UUID);
            BatteryParsers.LeftRightCase lrc = BatteryParsers.parseFastPair(data);
            if (lrc == null) {
                fastPairWithoutBattery++;
                return;
            }
            String addr = result.getDevice().getAddress();
            int mask = (lrc.charging[0] ? 1 : 0) | (lrc.charging[1] ? 2 : 0) | (lrc.charging[2] ? 4 : 0);
            long now = System.currentTimeMillis();
            BatteryEvent e = new BatteryEvent(now, BatteryEvent.Source.FAST_PAIR, addr, "", -1,
                    lrc.level[0], lrc.level[1], lrc.level[2], mask, result.getRssi(), BatteryParsers.hex(data));
            String key = e.valueKey();
            Long last = lastFpTime.get(addr);
            if (!key.equals(lastFpKey.get(addr)) || last == null || now - last >= FP_HEARTBEAT_MS) {
                lastFpKey.put(addr, key);
                lastFpTime.put(addr, now);
                BatteryStore.append(ctx, e);
            }
        }

        @Override
        public void onScanFailed(int errorCode) {
            Log.w(TAG, "Fast Pair 広告の検索に失敗: " + errorCode);
            fastPairScanning = false;
        }
    };

    @SuppressLint("MissingPermission")
    private void startFastPairScan() {
        if (scanning || !canScan()) {
            fastPairScanning = scanning;
            return;
        }
        BluetoothManager bm = ctx.getSystemService(BluetoothManager.class);
        BluetoothAdapter adapter = bm == null ? null : bm.getAdapter();
        scanner = adapter == null ? null : adapter.getBluetoothLeScanner();
        if (scanner == null) return;
        // 条件を付けて検索すると、画面が消えていても検索が続く
        ScanFilter filter = new ScanFilter.Builder().setServiceData(FAST_PAIR_UUID, new byte[0]).build();
        ScanSettings settings = new ScanSettings.Builder()
                .setScanMode(ScanSettings.SCAN_MODE_LOW_POWER)   // スマホの電池を減らしすぎない
                .build();
        try {
            scanner.startScan(Collections.singletonList(filter), settings, scanCallback);
            scanning = true;
            fastPairScanning = true;
            handler.postDelayed(this::restartScan, SCAN_RESTART_MS);
        } catch (SecurityException | IllegalStateException e) {
            Log.w(TAG, "Fast Pair 広告の検索を始められません", e);
        }
    }

    @SuppressLint("MissingPermission")
    private void stopFastPairScan() {
        if (scanning && scanner != null) {
            try {
                scanner.stopScan(scanCallback);
            } catch (SecurityException | IllegalStateException ignored) {
            }
        }
        scanning = false;
        fastPairScanning = false;
    }

    private void restartScan() {
        stopFastPairScan();
        startFastPairScan();
    }
}
