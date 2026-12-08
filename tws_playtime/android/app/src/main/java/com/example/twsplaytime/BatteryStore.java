package com.example.twsplaytime;

import android.content.Context;
import android.util.Log;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/** 電池残量の記録を、再生の記録（events.csv）とは別のファイルに1行ずつ追記する。 */
public final class BatteryStore {
    private static final String TAG = "TwsPlaytime";
    private static final String FILE_NAME = "battery.csv";

    private BatteryStore() {}

    private static File file(Context c) {
        return new File(c.getFilesDir(), FILE_NAME);
    }

    public static synchronized void append(Context c, BatteryEvent e) {
        try (Writer w = new OutputStreamWriter(new FileOutputStream(file(c), true), StandardCharsets.UTF_8)) {
            w.write(e.toLine());
            w.write('\n');
        } catch (IOException ex) {
            Log.e(TAG, "電池記録の書き込みに失敗", ex);
        }
        Log.i(TAG, "battery " + e.toLine());
    }

    public static synchronized List<BatteryEvent> readAll(Context c) {
        List<BatteryEvent> list = new ArrayList<>();
        File f = file(c);
        if (!f.exists()) return list;
        try (BufferedReader r = new BufferedReader(new InputStreamReader(new FileInputStream(f), StandardCharsets.UTF_8))) {
            String line;
            while ((line = r.readLine()) != null) {
                BatteryEvent e = BatteryEvent.fromLine(line);
                if (e != null) list.add(e);
            }
        } catch (IOException ex) {
            Log.e(TAG, "電池記録の読み込みに失敗", ex);
        }
        return list;
    }

    public static synchronized void clear(Context c) {
        //noinspection ResultOfMethodCallIgnored
        file(c).delete();
    }
}
