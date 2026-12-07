package com.example.twsplaytime;

import static org.junit.Assert.assertEquals;

import java.util.Arrays;
import java.util.List;

import org.junit.Test;

public class SessionCalculatorTest {

    private static final String A = "AA:BB:CC:11:22:33";
    private static final long MIN = 60_000;

    private static PlayEvent ev(long t, PlayEvent.Kind k) {
        return new PlayEvent(t, k, k == PlayEvent.Kind.REC_START || k == PlayEvent.Kind.REC_STOP ? "" : A, "Buds");
    }

    @Test
    public void shortPauseIsMergedAndDisconnectEndsSession() {
        List<PlayEvent> events = Arrays.asList(
                ev(0, PlayEvent.Kind.REC_START),
                ev(1 * MIN, PlayEvent.Kind.START),
                ev(91 * MIN, PlayEvent.Kind.STOP),
                ev(91 * MIN + 3_000, PlayEvent.Kind.START),   // 3 秒後に再開 → つながる
                ev(200 * MIN, PlayEvent.Kind.DISCONNECT),
                ev(210 * MIN, PlayEvent.Kind.START),          // 再接続後の再生
                ev(240 * MIN, PlayEvent.Kind.REC_STOP));

        List<SessionCalculator.DeviceSummary> r = SessionCalculator.summarize(events, 999 * MIN, 10_000);
        assertEquals(1, r.size());
        SessionCalculator.DeviceSummary d = r.get(0);
        assertEquals("Buds", d.name);
        assertEquals(2, d.sessions.size());

        SessionCalculator.Session longest = d.longest();
        assertEquals(199 * MIN, longest.durationMillis());
        assertEquals(SessionCalculator.EndReason.DISCONNECT, longest.reason);
        assertEquals(2, longest.parts);

        assertEquals(SessionCalculator.EndReason.REC_STOP, d.sessions.get(1).reason);
        assertEquals(30 * MIN, d.sessions.get(1).durationMillis());
    }

    @Test
    public void stillPlayingUsesNow() {
        List<PlayEvent> events = Arrays.asList(
                ev(0, PlayEvent.Kind.REC_START),
                ev(5 * MIN, PlayEvent.Kind.START));
        SessionCalculator.Session s = SessionCalculator.summarize(events, 65 * MIN, 10_000).get(0).longest();
        assertEquals(60 * MIN, s.durationMillis());
        assertEquals(SessionCalculator.EndReason.STILL_PLAYING, s.reason);
    }

    @Test
    public void unfinishedSessionFromCrashedRecordingIsDropped() {
        List<PlayEvent> events = Arrays.asList(
                ev(0, PlayEvent.Kind.REC_START),
                ev(1 * MIN, PlayEvent.Kind.START),
                ev(50 * MIN, PlayEvent.Kind.REC_START));   // 停止操作なしで再開始
        assertEquals(0, SessionCalculator.summarize(events, 60 * MIN, 10_000).size());
    }

    @Test
    public void lineRoundTrip() {
        PlayEvent e = new PlayEvent(123, PlayEvent.Kind.START, A, "My, Buds");
        PlayEvent back = PlayEvent.fromLine(e.toLine());
        assertEquals("My  Buds", back.name);
        assertEquals(PlayEvent.Kind.START, back.kind);
    }
}
