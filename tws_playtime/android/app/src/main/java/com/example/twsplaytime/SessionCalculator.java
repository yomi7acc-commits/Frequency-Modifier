package com.example.twsplaytime;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * 出来事の列から「再生区間」を組み立て、機器ごとの最大連続再生時間と合計を出す。
 * Android の部品を使わないので、PC 上の単体テストでも動く。
 */
public final class SessionCalculator {

    public enum EndReason {
        STOP("再生停止"),
        DISCONNECT("切断"),
        REC_STOP("記録停止で打ち切り"),
        STILL_PLAYING("再生中");

        public final String label;
        EndReason(String label) { this.label = label; }
    }

    public static final class Session {
        public final String address;
        public final long start;
        public long end;
        public EndReason reason;
        public int parts = 1;  // 短い停止をはさんで何区間をつないだか

        Session(String address, long start, long end, EndReason reason) {
            this.address = address;
            this.start = start;
            this.end = end;
            this.reason = reason;
        }

        public long durationMillis() { return end - start; }
    }

    public static final class DeviceSummary {
        public final String address;
        public final String name;
        public final List<Session> sessions;

        DeviceSummary(String address, String name, List<Session> sessions) {
            this.address = address;
            this.name = name;
            this.sessions = sessions;
        }

        public Session longest() {
            Session best = null;
            for (Session s : sessions) {
                if (best == null || s.durationMillis() > best.durationMillis()) best = s;
            }
            return best;
        }

        public long totalMillis() {
            long t = 0;
            for (Session s : sessions) t += s.durationMillis();
            return t;
        }
    }

    private SessionCalculator() {}

    /**
     * @param events      時刻順の出来事
     * @param nowMillis   いま再生中の区間を「いまの時刻」で区切るための現在時刻
     * @param mergeGapMs  この時間以内の停止→再開は連続再生としてつなぐ（曲の切り替わり対策）
     */
    public static List<DeviceSummary> summarize(List<PlayEvent> events, long nowMillis, long mergeGapMs) {
        Map<String, Long> playingSince = new LinkedHashMap<>();
        Map<String, List<Session>> perDevice = new TreeMap<>();
        Map<String, String> names = new LinkedHashMap<>();

        for (PlayEvent e : events) {
            if (!e.name.isEmpty()) names.put(e.address, e.name);
            switch (e.kind) {
                case START:
                    // 開始が2回続いたら最初の開始を生かす
                    playingSince.putIfAbsent(e.address, e.timeMillis);
                    break;
                case STOP:
                case DISCONNECT: {
                    Long start = playingSince.remove(e.address);
                    if (start != null) {
                        EndReason r = e.kind == PlayEvent.Kind.STOP ? EndReason.STOP : EndReason.DISCONNECT;
                        add(perDevice, new Session(e.address, start, e.timeMillis, r));
                    }
                    break;
                }
                case REC_STOP:
                    for (Map.Entry<String, Long> o : playingSince.entrySet()) {
                        add(perDevice, new Session(o.getKey(), o.getValue(), e.timeMillis, EndReason.REC_STOP));
                    }
                    playingSince.clear();
                    break;
                case REC_START:
                    // 前回の記録が停止操作なしで終わっていた（アプリが強制終了された等）場合、
                    // 終わった時刻が分からないので、その区間は数えない
                    playingSince.clear();
                    break;
            }
        }
        for (Map.Entry<String, Long> o : playingSince.entrySet()) {
            if (nowMillis > o.getValue()) {
                add(perDevice, new Session(o.getKey(), o.getValue(), nowMillis, EndReason.STILL_PLAYING));
            }
        }

        List<DeviceSummary> result = new ArrayList<>();
        for (Map.Entry<String, List<Session>> d : perDevice.entrySet()) {
            List<Session> list = d.getValue();
            list.sort(Comparator.comparingLong(s -> s.start));
            String name = names.getOrDefault(d.getKey(), "");
            result.add(new DeviceSummary(d.getKey(), name, mergeShortGaps(list, mergeGapMs)));
        }
        return result;
    }

    private static void add(Map<String, List<Session>> map, Session s) {
        map.computeIfAbsent(s.address, k -> new ArrayList<>()).add(s);
    }

    /** 再生停止で終わり、すぐ再開した区間をつなぐ。切断で終わった区間の後ろはつながない。 */
    static List<Session> mergeShortGaps(List<Session> sessions, long gapMs) {
        if (gapMs <= 0 || sessions.isEmpty()) return sessions;
        List<Session> merged = new ArrayList<>();
        for (Session s : sessions) {
            Session last = merged.isEmpty() ? null : merged.get(merged.size() - 1);
            if (last != null && last.reason == EndReason.STOP && s.start - last.end <= gapMs) {
                last.end = s.end;
                last.reason = s.reason;
                last.parts += s.parts;
            } else {
                merged.add(s);
            }
        }
        return merged;
    }

    public static String formatDuration(long millis) {
        long sec = millis / 1000;
        return String.format(java.util.Locale.US, "%d:%02d:%02d", sec / 3600, sec % 3600 / 60, sec % 60);
    }
}
