package com.example.twsplaytime;

import android.content.Context;
import android.util.Log;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileOutputStream;
import java.io.FileInputStream;
import java.io.InputStreamReader;
import java.io.IOException;
import java.io.OutputStreamWriter;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/**
 * 出来事をアプリ専用のファイルに1行ずつ追記する。
 * 追記方式にしているのは、アプリが途中で落ちても、それまでの記録が残るようにするため。
 */
public final class EventStore {
    private static final String TAG = "TwsPlaytime";
    private static final String FILE_NAME = "events.csv";

    private EventStore() {}

    private static File file(Context c) {
        return new File(c.getFilesDir(), FILE_NAME);
    }

    public static synchronized void append(Context c, PlayEvent e) {
        try (Writer w = new OutputStreamWriter(new FileOutputStream(file(c), true), StandardCharsets.UTF_8)) {
            w.write(e.toLine());
            w.write('\n');
        } catch (IOException ex) {
            Log.e(TAG, "記録の書き込みに失敗", ex);
        }
        Log.i(TAG, "event " + e.toLine());
    }

    public static synchronized List<PlayEvent> readAll(Context c) {
        List<PlayEvent> list = new ArrayList<>();
        File f = file(c);
        if (!f.exists()) return list;
        try (BufferedReader r = new BufferedReader(new InputStreamReader(new FileInputStream(f), StandardCharsets.UTF_8))) {
            String line;
            while ((line = r.readLine()) != null) {
                PlayEvent e = PlayEvent.fromLine(line);
                if (e != null) list.add(e);
            }
        } catch (IOException ex) {
            Log.e(TAG, "記録の読み込みに失敗", ex);
        }
        return list;
    }

    public static synchronized void clear(Context c) {
        //noinspection ResultOfMethodCallIgnored
        file(c).delete();
    }

    /** 記録中かどうかは「最後の記録開始/停止がどちらだったか」で決める。 */
    public static boolean isRecording(List<PlayEvent> events) {
        for (int i = events.size() - 1; i >= 0; i--) {
            PlayEvent.Kind k = events.get(i).kind;
            if (k == PlayEvent.Kind.REC_START) return true;
            if (k == PlayEvent.Kind.REC_STOP) return false;
        }
        return false;
    }
}
