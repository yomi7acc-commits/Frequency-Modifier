package com.example.twsplaytime;

/**
 * TWS から届く電池残量のデータを読み解く（Android の部品を使わないので PC でテストできる）。
 */
public final class BatteryParsers {

    private BatteryParsers() {}

    /** 左・右・ケースの残量。-1 は不明。charging は充電中かどうか。 */
    public static final class LeftRightCase {
        public final int[] level = {-1, -1, -1};          // 0: 左, 1: 右, 2: ケース
        public final boolean[] charging = new boolean[3];
    }

    /**
     * Google Fast Pair の電波広告（サービスデータ UUID 0xFE2C）から電池残量を取り出す。
     *
     * 形式（ペアリング待ちでないときの広告）:
     *   1バイト目: バージョンとフラグ
     *   以降は「長さ(上位4ビット)・種類(下位4ビット)」の1バイト + 中身、の繰り返し
     *     種類 0b0011 / 0b0100 が電池残量。中身は 左・右・ケース の順に1バイトずつ
     *     各バイト: 最上位ビット = 充電中、下位7ビット = 残量 0〜100（127 は不明）
     * ペアリング待ちの広告（中身が3バイトの機種ID だけ）には電池残量が無いので null を返す。
     */
    public static LeftRightCase parseFastPair(byte[] data) {
        if (data == null || data.length < 2) return null;
        int i = 1;
        while (i < data.length) {
            int header = data[i] & 0xFF;
            int len = header >> 4;
            int type = header & 0x0F;
            int start = i + 1;
            if (start + len > data.length) return null;   // 途中で切れている
            if ((type == 0b0011 || type == 0b0100) && len >= 1 && len <= 3) {
                LeftRightCase r = new LeftRightCase();
                for (int k = 0; k < len; k++) {
                    int b = data[start + k] & 0xFF;
                    int v = b & 0x7F;
                    r.level[k] = (v <= 100) ? v : -1;
                    r.charging[k] = (b & 0x80) != 0;
                }
                return r;
            }
            i = start + len;
        }
        return null;
    }

    /**
     * ハンズフリー通話（HFP）でイヤホンが送ってくる独自の電池通知を百分率にする。読めなければ -1。
     *   +IPHONEACCEV（Apple 方式）: 引数 = 個数, キー, 値, キー, 値 …  キー 1 が電池（0〜9 → 10〜100%）
     *   +XEVENT（Plantronics 方式）: 引数 = "BATTERY", 段階, 段階の数, …
     */
    public static int parseHfpVendorBattery(String command, Object[] args) {
        if (command == null || args == null) return -1;
        try {
            if (command.equalsIgnoreCase("+IPHONEACCEV")) {
                int count = toInt(args[0]);
                for (int k = 0; k < count && 2 + 2 * k < args.length; k++) {
                    if (toInt(args[1 + 2 * k]) == 1) {
                        int v = toInt(args[2 + 2 * k]);
                        return (v >= 0 && v <= 9) ? (v + 1) * 10 : -1;
                    }
                }
            } else if (command.equalsIgnoreCase("+XEVENT")) {
                if (args.length >= 3 && "BATTERY".equalsIgnoreCase(String.valueOf(args[0]).trim())) {
                    int level = toInt(args[1]);
                    int levels = toInt(args[2]);
                    if (levels > 1 && level >= 0 && level < levels) return level * 100 / (levels - 1);
                }
            }
        } catch (RuntimeException ignored) {
            // 形式が想定と違うときは読めなかった扱いにする（生データはそのまま記録する）
        }
        return -1;
    }

    private static int toInt(Object o) {
        if (o instanceof Integer) return (Integer) o;
        return Integer.parseInt(String.valueOf(o).trim());
    }

    public static String hex(byte[] data) {
        if (data == null) return "";
        StringBuilder sb = new StringBuilder();
        for (byte b : data) sb.append(String.format(java.util.Locale.US, "%02X", b & 0xFF));
        return sb.toString();
    }
}
