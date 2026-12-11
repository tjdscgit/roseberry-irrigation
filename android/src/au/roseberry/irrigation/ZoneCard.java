package au.roseberry.irrigation;

import android.app.AlarmManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.drawable.Icon;
import android.os.Bundle;
import java.text.SimpleDateFormat;
import java.util.Collections;
import java.util.Date;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Pinned "watering now" cards (Android Live Updates), one per zone, styled like the app's
 * Watering Now card. The bridge sends the full list each time something changes.
 */
public class ZoneCard {
    static final String CHANNEL = "zones";
    static final int BLUE = 0xFF1F5F99;        // same blue as the app's Watering Now card
    static final long TICK_MS = 15_000;        // how often the bar moves forward
    static final long GRACE_MS = 3 * 60_000;   // hide a card this long after its end if the bridge goes quiet

    static SharedPreferences prefs(Context ctx) {
        return ctx.getSharedPreferences("cards", Context.MODE_PRIVATE);
    }

    /** A new list from the bridge. */
    static void update(Context ctx, String json) {
        try {
            JSONObject msg = new JSONObject(json);
            if (msg.optInt("v") != 1) return;
            prefs(ctx).edit().putString("cards", msg.getJSONArray("cards").toString()).apply();
        } catch (Exception e) {
            return;
        }
        render(ctx);
    }

    /** Mark one card as "stopping" straight away, before the bridge confirms. */
    static void markStopping(Context ctx, String id, boolean stopping) {
        try {
            JSONArray cards = new JSONArray(prefs(ctx).getString("cards", "[]"));
            for (int k = 0; k < cards.length(); k++)
                if (id.equals(cards.getJSONObject(k).optString("id"))) cards.getJSONObject(k).put("stopping", stopping);
            prefs(ctx).edit().putString("cards", cards.toString()).apply();
        } catch (Exception ignored) { }
        render(ctx);
    }

    /** Take one card away now (its zone has stopped); the bridge's next list agrees. */
    static void remove(Context ctx, String id) {
        try {
            JSONArray cards = new JSONArray(prefs(ctx).getString("cards", "[]")), keep = new JSONArray();
            for (int k = 0; k < cards.length(); k++)
                if (!id.equals(cards.getJSONObject(k).optString("id"))) keep.put(cards.getJSONObject(k));
            prefs(ctx).edit().putString("cards", keep.toString()).apply();
        } catch (Exception ignored) { }
        render(ctx);
    }

    static void render(Context ctx) {
        NotificationManager nm = ctx.getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel(CHANNEL, "Zones running", NotificationManager.IMPORTANCE_DEFAULT));
        SharedPreferences p = prefs(ctx);
        Set<String> shown = new HashSet<>();
        boolean ticking = false;
        long now = System.currentTimeMillis();
        try {
            JSONArray cards = new JSONArray(p.getString("cards", "[]"));
            for (int k = 0; k < cards.length(); k++) {
                JSONObject c = cards.getJSONObject(k);
                long end = c.isNull("end") ? 0 : c.optLong("end");
                if (end > 0 && now > end + GRACE_MS) continue;
                String id = c.getString("id");
                nm.notify(id.hashCode(), build(ctx, c, now));
                shown.add(id);
                ticking |= end > now;
            }
        } catch (Exception ignored) { }
        for (String old : p.getStringSet("shown", Collections.emptySet()))
            if (!shown.contains(old)) nm.cancel(old.hashCode());
        p.edit().putStringSet("shown", shown).apply();
        tick(ctx, ticking);
    }

    private static Notification build(Context ctx, JSONObject c, long now) throws Exception {
        String id = c.getString("id");
        long start = c.isNull("start") ? 0 : c.optLong("start");
        long end = c.isNull("end") ? 0 : c.optLong("end");
        boolean stopping = c.optBoolean("stopping");
        String zone = c.isNull("zone") ? null : c.optString("zone");

        PendingIntent open = PendingIntent.getActivity(ctx, 0,
                new Intent(ctx, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);

        Notification.ProgressStyle bar = new Notification.ProgressStyle();
        if (start > 0 && end > start) {
            int total = (int) Math.max(1, (end - start) / 1000);
            int done = (int) Math.min(total, Math.max(0, (now - start) / 1000));
            bar.setProgressSegments(Collections.singletonList(
                    new Notification.ProgressStyle.Segment(total).setColor(BLUE)))
               .setStyledByProgress(true)
               .setProgress(done);
        } else {
            bar.setProgressIndeterminate(true);
        }

        String by = c.optString("by");
        String line = c.optString("controller");
        if (start > 0) line += " · started " + new SimpleDateFormat("h:mm a", Locale.getDefault())
                .format(new Date(start)).toLowerCase();
        if ("controller".equals(by)) line += " · controller's own schedule";

        Bundle extras = new Bundle();
        extras.putBoolean("android.requestPromotedOngoing", true); // ask for Live Update placement

        Notification.Builder b = new Notification.Builder(ctx, CHANNEL)
                .setSmallIcon(R.drawable.ic_drop)
                .setLargeIcon(Icon.createWithResource(ctx, R.drawable.ic_drop_big))
                .setColor(BLUE)
                .setSubText(stopping ? "Stopping…" : "Watering now")
                .setContentTitle(c.optString("title"))
                .setContentText(line)
                .setStyle(bar)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setContentIntent(open)
                .addAction(new Notification.Action.Builder(
                        Icon.createWithResource(ctx, R.drawable.ic_drop), "Open app", open).build())
                .addExtras(extras);
        if (end > now) {
            b.setUsesChronometer(true).setChronometerCountDown(true).setWhen(end);
        } else if (start > 0) {
            b.setUsesChronometer(true).setWhen(start).setShowWhen(true);
        }
        if (zone != null && !stopping) {
            PendingIntent stop = PendingIntent.getBroadcast(ctx, id.hashCode(),
                    new Intent(ctx, StopReceiver.class).putExtra("id", id).putExtra("zone", zone)
                            .putExtra("title", c.optString("title")),
                    PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
            b.addAction(new Notification.Action.Builder(
                    Icon.createWithResource(ctx, android.R.drawable.ic_media_pause), "Stop", stop).build());
        }
        return b.build();
    }

    /** While a card counts down, wake up every so often to move its bar along. */
    private static void tick(Context ctx, boolean on) {
        AlarmManager am = ctx.getSystemService(AlarmManager.class);
        PendingIntent pi = PendingIntent.getBroadcast(ctx, 1, new Intent(ctx, TickReceiver.class),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        if (on) am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, System.currentTimeMillis() + TICK_MS, pi);
        else am.cancel(pi);
    }
}
