package au.roseberry.irrigation;

import android.app.BroadcastOptions;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import java.util.Collections;
import java.util.HashSet;
import java.util.Set;
import java.util.UUID;

/** Registers this app with the ntfy app as its UnifiedPush distributor. */
public class Push {
    static final String NTFY = "io.heckel.ntfy";

    static SharedPreferences prefs(Context ctx) {
        return ctx.getSharedPreferences("push", Context.MODE_PRIVATE);
    }

    static String token(Context ctx) {
        SharedPreferences p = prefs(ctx);
        String t = p.getString("token", null);
        if (t == null) {
            t = UUID.randomUUID().toString();
            p.edit().putString("token", t).apply();
        }
        return t;
    }

    /** ntfy dropped our registration: start afresh next time, and remember the old one to remove. */
    static void retireToken(Context ctx) {
        SharedPreferences p = prefs(ctx);
        String t = p.getString("token", null);
        Set<String> old = new HashSet<>(p.getStringSet("old", Collections.emptySet()));
        if (t != null) old.add(t);
        p.edit().remove("token").remove("endpoint").remove("saved").putStringSet("old", old).apply();
    }

    static Set<String> oldTokens(Context ctx) {
        return new HashSet<>(prefs(ctx).getStringSet("old", Collections.emptySet()));
    }

    static void forgetOld(Context ctx, String t) {
        Set<String> old = oldTokens(ctx);
        old.remove(t);
        prefs(ctx).edit().putStringSet("old", old).apply();
    }

    static boolean ntfyInstalled(Context ctx) {
        try {
            ctx.getPackageManager().getPackageInfo(NTFY, 0);
            return true;
        } catch (PackageManager.NameNotFoundException e) {
            return false;
        }
    }

    /** Safe to repeat: ntfy answers with the same address (NEW_ENDPOINT) each time. */
    static void register(Context ctx) {
        Intent i = new Intent("org.unifiedpush.android.distributor.REGISTER")
                .setPackage(NTFY)
                .putExtra("token", token(ctx))
                .putExtra("message", "Live zone cards")
                .putExtra("pi", PendingIntent.getBroadcast(ctx, 0,
                        new Intent("org.unifiedpush.dummy").setPackage("org.unifiedpush.dummy_app"),
                        PendingIntent.FLAG_IMMUTABLE));
        BroadcastOptions o = BroadcastOptions.makeBasic();
        o.setShareIdentityEnabled(true);
        ctx.sendBroadcast(i, null, o.toBundle());
    }

    static void ack(Context ctx, String id) {
        if (id == null) return;
        Intent i = new Intent("org.unifiedpush.android.distributor.MESSAGE_ACK")
                .setPackage(NTFY).putExtra("token", token(ctx)).putExtra("id", id);
        BroadcastOptions o = BroadcastOptions.makeBasic();
        o.setShareIdentityEnabled(true);
        ctx.sendBroadcast(i, null, o.toBundle());
    }
}
