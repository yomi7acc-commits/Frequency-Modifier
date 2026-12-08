package com.example.twsplaytime;

/**
 * 電池残量の記録1件。ファイルには1行で保存する:
 *   時刻,経路,アドレス,機器名,残量,左,右,ケース,充電中フラグ,電波強度,生データ
 * 不明な値は -1。
 */
public final class BatteryEvent {

    public enum Source {
        DEVICE("端末の電池通知"),     // Android が機器ごとに通知する残量（LE Audio なら左右が別の機器になる）
        INITIAL("記録開始時の残量"),  // 記録開始時に問い合わせた残量
        HFP_VENDOR("HFP独自通知"),    // イヤホンが送る独自の文字列（+IPHONEACCEV など）
        FAST_PAIR("Fast Pair広告");  // 左・右・ケースが別々に入った電波広告

        public final String label;
        Source(String label) { this.label = label; }
    }

    public final long timeMillis;
    public final Source source;
    public final String address;
    public final String name;
    public final int level;              // 左右まとめた残量（DEVICE / INITIAL / HFP_VENDOR）
    public final int left, right, caseLevel;   // FAST_PAIR のみ
    public final int chargingMask;       // 1: 左, 2: 右, 4: ケース が充電中
    public final int rssi;               // FAST_PAIR の電波強度 [dBm]。それ以外は 0
    public final String raw;             // 受け取った元のデータ（形式を調べるため）

    public BatteryEvent(long timeMillis, Source source, String address, String name, int level,
                        int left, int right, int caseLevel, int chargingMask, int rssi, String raw) {
        this.timeMillis = timeMillis;
        this.source = source;
        this.address = address == null ? "" : address;
        this.name = name == null ? "" : name;
        this.level = level;
        this.left = left;
        this.right = right;
        this.caseLevel = caseLevel;
        this.chargingMask = chargingMask;
        this.rssi = rssi;
        this.raw = raw == null ? "" : raw;
    }

    public static BatteryEvent single(long t, Source s, String address, String name, int level, String raw) {
        return new BatteryEvent(t, s, address, name, level, -1, -1, -1, 0, 0, raw);
    }

    private static String clean(String s) {
        return s.replace(',', ';').replace('\n', ' ').replace('\r', ' ');
    }

    public String toLine() {
        return timeMillis + "," + source.name() + "," + address + "," + clean(name) + "," + level + ","
                + left + "," + right + "," + caseLevel + "," + chargingMask + "," + rssi + "," + clean(raw);
    }

    public static BatteryEvent fromLine(String line) {
        String[] p = line.split(",", 11);
        if (p.length < 11) return null;
        try {
            return new BatteryEvent(Long.parseLong(p[0]), Source.valueOf(p[1]), p[2], p[3],
                    Integer.parseInt(p[4]), Integer.parseInt(p[5]), Integer.parseInt(p[6]),
                    Integer.parseInt(p[7]), Integer.parseInt(p[8]), Integer.parseInt(p[9]), p[10]);
        } catch (IllegalArgumentException e) {
            return null;
        }
    }

    /** 残量を「80%」「80%(充電中)」「-」の形にする。 */
    public static String pct(int v, boolean charging) {
        if (v < 0) return "-";
        return v + "%" + (charging ? "(充電中)" : "");
    }

    /** 画面・CSV 用の残量の説明。 */
    public String describe() {
        if (source == Source.FAST_PAIR) {
            return "左 " + pct(left, (chargingMask & 1) != 0)
                    + "  右 " + pct(right, (chargingMask & 2) != 0)
                    + "  ケース " + pct(caseLevel, (chargingMask & 4) != 0);
        }
        return pct(level, false);
    }

    /** 同じ値の繰り返しかどうかを判定するための鍵（時刻を除く）。 */
    public String valueKey() {
        return source + "|" + address + "|" + level + "|" + left + "|" + right + "|" + caseLevel + "|" + chargingMask;
    }
}
