package com.example.twsplaytime;

/** 記録した出来事1件。ファイルには「時刻,種類,MACアドレス,機器名」の1行で保存する。 */
public final class PlayEvent {

    public enum Kind {
        START,       // 再生開始（A2DP が PLAYING になった）
        STOP,        // 再生停止（A2DP が NOT_PLAYING になった）
        DISCONNECT,  // イヤホンとの接続が切れた（電池切れはここで終わる）
        REC_START,   // アプリの記録を開始した
        REC_STOP     // アプリの記録を停止した
    }

    public final long timeMillis;
    public final Kind kind;
    public final String address;  // REC_START / REC_STOP では空文字
    public final String name;     // 機器名。取れなければ空文字

    public PlayEvent(long timeMillis, Kind kind, String address, String name) {
        this.timeMillis = timeMillis;
        this.kind = kind;
        this.address = address == null ? "" : address;
        this.name = name == null ? "" : name;
    }

    public String toLine() {
        // 機器名にカンマや改行が入ると1行の区切りが壊れるので空白に置き換える
        String safeName = name.replace(',', ' ').replace('\n', ' ').replace('\r', ' ');
        return timeMillis + "," + kind.name() + "," + address + "," + safeName;
    }

    /** 壊れた行は null を返す（途中で書き込みが止まった行などを読み飛ばすため）。 */
    public static PlayEvent fromLine(String line) {
        String[] p = line.split(",", 4);
        if (p.length < 3) return null;
        try {
            return new PlayEvent(Long.parseLong(p[0]), Kind.valueOf(p[1]), p[2], p.length > 3 ? p[3] : "");
        } catch (IllegalArgumentException e) {
            return null;
        }
    }
}
