package com.clearstream.probe.homerow;

import android.app.Activity;
import android.content.ContentUris;
import android.content.ContentValues;
import android.content.Intent;
import android.database.Cursor;
import android.media.tv.TvContract;
import android.net.Uri;
import android.os.Bundle;
import android.util.Log;
import android.widget.TextView;

/** Throwaway probe (day 34): does Google TV show a sideloaded app's Watch Next entry and preview channel?
 *  am start -n PKG/.ProbeActivity --es mode write|clean ; a press on a row arrives as csprobe://open/<what>. */
public class ProbeActivity extends Activity {
    static final String T = "CsProbe";
    static final String[] POSTERS = {
        "https://upload.wikimedia.org/wikipedia/en/9/90/Nosferatu_poster_%28Albin_Grau%2C_1922%29_1.jpg",
        "https://upload.wikimedia.org/wikipedia/en/9/97/Metropolis_%28German_three-sheet_poster%29.jpg",
        "https://upload.wikimedia.org/wikipedia/commons/0/0c/The_General_%281926%29_-_Movie_Poster_2.png",
    };
    static final String[] TITLES = {"Nosferatu (1922)", "Metropolis (1927)", "The General (1926)"};

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        TextView tv = new TextView(this); tv.setTextSize(32); tv.setPadding(80, 80, 80, 80);
        setContentView(tv);
        Intent in = getIntent();
        if (Intent.ACTION_VIEW.equals(in.getAction())) {
            Log.i(T, "OPENED_FROM_ROW uri=" + in.getData());
            tv.setText("HomeRow Probe opened from the home screen:\n" + in.getData());
            return;
        }
        String mode = in.getStringExtra("mode");
        if ("clean".equals(mode)) { clean(); tv.setText("cleaned"); finish(); return; }
        if ("list".equals(mode)) { list(); tv.setText("listed"); finish(); return; }
        if ("browsable".equals(mode)) { requestBrowsable(); tv.setText("asked"); return; }
        write();
        requestBrowsable();
        tv.setText("HomeRow Probe wrote 1 Watch Next + 1 channel (3 programs)");
    }

    long channelId() {
        try (Cursor c = getContentResolver().query(TvContract.Channels.CONTENT_URI, new String[]{TvContract.Channels._ID}, null, null, null)) {
            if (c != null && c.moveToFirst()) return c.getLong(0);
        }
        return -1;
    }

    void write() {
        ContentValues w = new ContentValues();
        w.put(TvContract.WatchNextPrograms.COLUMN_TYPE, TvContract.WatchNextPrograms.TYPE_MOVIE);
        w.put(TvContract.WatchNextPrograms.COLUMN_WATCH_NEXT_TYPE, TvContract.WatchNextPrograms.WATCH_NEXT_TYPE_CONTINUE);
        w.put(TvContract.WatchNextPrograms.COLUMN_TITLE, "Night of the Living Dead (1968)");
        w.put(TvContract.WatchNextPrograms.COLUMN_SHORT_DESCRIPTION, "Clearstream probe");
        w.put(TvContract.WatchNextPrograms.COLUMN_POSTER_ART_URI, "https://upload.wikimedia.org/wikipedia/en/9/91/Night_of_the_Living_Dead_%281968%29_poster.jpg");
        w.put(TvContract.WatchNextPrograms.COLUMN_POSTER_ART_ASPECT_RATIO, 5 /* MOVIE_POSTER 2:3 */);
        w.put(TvContract.WatchNextPrograms.COLUMN_LAST_PLAYBACK_POSITION_MILLIS, 25 * 60 * 1000);
        w.put(TvContract.WatchNextPrograms.COLUMN_DURATION_MILLIS, 96 * 60 * 1000);
        w.put(TvContract.WatchNextPrograms.COLUMN_LAST_ENGAGEMENT_TIME_UTC_MILLIS, System.currentTimeMillis());
        w.put(TvContract.WatchNextPrograms.COLUMN_INTERNAL_PROVIDER_ID, "probe-wn-1");
        w.put(TvContract.WatchNextPrograms.COLUMN_INTENT_URI, "csprobe://open/watchnext");
        Uri wu = getContentResolver().insert(TvContract.WatchNextPrograms.CONTENT_URI, w);
        Log.i(T, "WATCHNEXT_INSERT " + wu);

        long ch = channelId();
        if (ch < 0) {
            ContentValues c = new ContentValues();
            c.put(TvContract.Channels.COLUMN_TYPE, TvContract.Channels.TYPE_PREVIEW);
            c.put(TvContract.Channels.COLUMN_DISPLAY_NAME, "Clearstream probe picks");
            c.put(TvContract.Channels.COLUMN_APP_LINK_INTENT_URI, "csprobe://open/channel");
            c.put(TvContract.Channels.COLUMN_INTERNAL_PROVIDER_ID, "probe-ch-1");
            Uri cu = getContentResolver().insert(TvContract.Channels.CONTENT_URI, c);
            Log.i(T, "CHANNEL_INSERT " + cu);
            ch = cu == null ? -1 : ContentUris.parseId(cu);
            if (ch >= 0) {
                // the channel's logo: reuse a poster (the classic launcher shows it next to the row)
                try {
                    android.graphics.Bitmap bm = android.graphics.Bitmap.createBitmap(80, 80, android.graphics.Bitmap.Config.ARGB_8888);
                    bm.eraseColor(0xFF5A3CC8);
                    try (java.io.OutputStream os = getContentResolver().openOutputStream(TvContract.buildChannelLogoUri(ch))) {
                        bm.compress(android.graphics.Bitmap.CompressFormat.PNG, 100, os);
                    }
                } catch (Exception e) { Log.w(T, "logo failed", e); }
            }
        }
        for (int i = 0; i < 3; i++) {
            ContentValues p = new ContentValues();
            p.put(TvContract.PreviewPrograms.COLUMN_CHANNEL_ID, ch);
            p.put(TvContract.PreviewPrograms.COLUMN_TYPE, TvContract.PreviewPrograms.TYPE_MOVIE);
            p.put(TvContract.PreviewPrograms.COLUMN_TITLE, TITLES[i]);
            p.put(TvContract.PreviewPrograms.COLUMN_SHORT_DESCRIPTION, "Clearstream probe");
            p.put(TvContract.PreviewPrograms.COLUMN_POSTER_ART_URI, POSTERS[i]);
            p.put(TvContract.PreviewPrograms.COLUMN_POSTER_ART_ASPECT_RATIO, 5 /* MOVIE_POSTER 2:3 */);
            p.put(TvContract.PreviewPrograms.COLUMN_INTENT_URI, "csprobe://open/program" + i);
            p.put(TvContract.PreviewPrograms.COLUMN_INTERNAL_PROVIDER_ID, "probe-p-" + i);
            Log.i(T, "PROGRAM_INSERT " + getContentResolver().insert(TvContract.PreviewPrograms.CONTENT_URI, p));
        }
        list();
    }

    void requestBrowsable() {
        long ch = channelId();
        if (ch < 0) return;
        try {
            Intent i = new Intent(TvContract.ACTION_REQUEST_CHANNEL_BROWSABLE);
            i.putExtra(TvContract.EXTRA_CHANNEL_ID, ch);
            Log.i(T, "BROWSABLE_REQUEST resolves=" + i.resolveActivity(getPackageManager()));
            startActivityForResult(i, 7);
        } catch (Exception e) { Log.w(T, "BROWSABLE_REQUEST_FAILED " + e); }
    }

    @Override protected void onActivityResult(int req, int res, Intent data) {
        Log.i(T, "BROWSABLE_RESULT req=" + req + " result=" + res + " (OK=-1, CANCELED=0)");
        list();
    }

    void list() {
        try (Cursor c = getContentResolver().query(TvContract.Channels.CONTENT_URI, new String[]{TvContract.Channels._ID, TvContract.Channels.COLUMN_DISPLAY_NAME, TvContract.Channels.COLUMN_BROWSABLE}, null, null, null)) {
            while (c != null && c.moveToNext()) Log.i(T, "LIST channel id=" + c.getLong(0) + " name=" + c.getString(1) + " browsable=" + c.getInt(2));
        } catch (Exception e) { Log.w(T, "list channels failed " + e); }
        try (Cursor c = getContentResolver().query(TvContract.PreviewPrograms.CONTENT_URI, new String[]{TvContract.PreviewPrograms._ID, TvContract.PreviewPrograms.COLUMN_TITLE, TvContract.PreviewPrograms.COLUMN_BROWSABLE}, null, null, null)) {
            while (c != null && c.moveToNext()) Log.i(T, "LIST program id=" + c.getLong(0) + " " + c.getString(1) + " browsable=" + c.getInt(2));
        } catch (Exception e) { Log.w(T, "list programs failed " + e); }
        try (Cursor c = getContentResolver().query(TvContract.WatchNextPrograms.CONTENT_URI, new String[]{TvContract.WatchNextPrograms._ID, TvContract.WatchNextPrograms.COLUMN_TITLE, TvContract.WatchNextPrograms.COLUMN_BROWSABLE}, null, null, null)) {
            while (c != null && c.moveToNext()) Log.i(T, "LIST watchnext id=" + c.getLong(0) + " " + c.getString(1) + " browsable=" + c.getInt(2));
        } catch (Exception e) { Log.w(T, "list watchnext failed " + e); }
    }

    void clean() {
        int a = getContentResolver().delete(TvContract.WatchNextPrograms.CONTENT_URI, null, null);
        int b = getContentResolver().delete(TvContract.PreviewPrograms.CONTENT_URI, null, null);
        int c = getContentResolver().delete(TvContract.Channels.CONTENT_URI, null, null);
        Log.i(T, "CLEAN watchnext=" + a + " programs=" + b + " channels=" + c);
        list();
    }
}
