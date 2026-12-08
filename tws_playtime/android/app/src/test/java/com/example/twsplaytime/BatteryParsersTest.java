package com.example.twsplaytime;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class BatteryParsersTest {

    private static byte[] b(int... v) {
        byte[] r = new byte[v.length];
        for (int i = 0; i < v.length; i++) r[i] = (byte) v[i];
        return r;
    }

    @Test
    public void fastPairWithBattery() {
        // バージョン, 鍵フィルタ(長さ4,種類0) + 4バイト, ソルト(長さ1,種類1) + 1バイト,
        // 電池(長さ3,種類3): 左 80%, 右 75% 充電中, ケース 不明
        byte[] data = b(0x00, 0x40, 1, 2, 3, 4, 0x11, 0x55, 0x33, 80, 0x80 | 75, 0x7F);
        BatteryParsers.LeftRightCase r = BatteryParsers.parseFastPair(data);
        assertEquals(80, r.level[0]);
        assertEquals(75, r.level[1]);
        assertEquals(-1, r.level[2]);
        assertFalse(r.charging[0]);
        assertTrue(r.charging[1]);
    }

    @Test
    public void fastPairHideUiType() {
        byte[] data = b(0x00, 0x00, 0x24, 50, 60);   // 鍵なし, 電池(長さ2,種類4)
        BatteryParsers.LeftRightCase r = BatteryParsers.parseFastPair(data);
        assertEquals(50, r.level[0]);
        assertEquals(60, r.level[1]);
        assertEquals(-1, r.level[2]);
    }

    @Test
    public void fastPairWithoutBatteryOrBroken() {
        assertNull(BatteryParsers.parseFastPair(b(0x12, 0x34, 0x56)));            // 機種ID だけ（ペアリング待ち）
        assertNull(BatteryParsers.parseFastPair(b(0x00, 0x40, 1, 2, 3, 4, 0x11, 0x55)));  // 電池欄なし
        assertNull(BatteryParsers.parseFastPair(b(0x00, 0x33, 80)));               // 途中で切れている
    }

    @Test
    public void hfpVendor() {
        assertEquals(70, BatteryParsers.parseHfpVendorBattery("+IPHONEACCEV", new Object[]{2, 1, 6, 2, 0}));
        assertEquals(100, BatteryParsers.parseHfpVendorBattery("+IPHONEACCEV", new Object[]{1, 1, 9}));
        assertEquals(-1, BatteryParsers.parseHfpVendorBattery("+IPHONEACCEV", new Object[]{1, 2, 0}));
        assertEquals(60, BatteryParsers.parseHfpVendorBattery("+XEVENT", new Object[]{"BATTERY", 6, 11, 461, 0}));
        assertEquals(-1, BatteryParsers.parseHfpVendorBattery("+XEVENT", new Object[]{"OTHER", 1}));
        assertEquals(-1, BatteryParsers.parseHfpVendorBattery("+ANDROID", new Object[]{"x"}));
    }

    @Test
    public void eventRoundTrip() {
        BatteryEvent e = new BatteryEvent(5, BatteryEvent.Source.FAST_PAIR, "11:22:33:44:55:66", "a,b",
                -1, 80, 75, -1, 2, -60, "0040,raw");
        BatteryEvent back = BatteryEvent.fromLine(e.toLine());
        assertEquals("a;b", back.name);
        assertEquals(75, back.right);
        assertEquals(-60, back.rssi);
        assertEquals("左 80%  右 75%(充電中)  ケース -", back.describe());
    }
}
