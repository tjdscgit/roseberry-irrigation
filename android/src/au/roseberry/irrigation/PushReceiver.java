package au.roseberry.irrigation;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.util.Log;
import java.nio.charset.StandardCharsets;

/** Messages from the ntfy app: our push address, and the bridge's card updates. */
public class PushReceiver extends BroadcastReceiver {
    static final String TAG = "RoseberryPush";

    @Override
    public void onReceive(Context ctx, Intent i) {
        String action = i.getAction();
        if (action == null || !Push.token(ctx).equals(i.getStringExtra("token"))) return;
        switch (action) {
            case "org.unifiedpush.android.connector.NEW_ENDPOINT": {
                String endpoint = i.getStringExtra("endpoint");
                Push.ack(ctx, i.getStringExtra("id"));
                if (endpoint == null) return;
                Push.prefs(ctx).edit().putString("endpoint", endpoint).apply();
                PendingResult pr = goAsync();
                new Thread(() -> {
                    try {
                        Cloud.savePhone(ctx, Push.token(ctx), endpoint);
                        Push.prefs(ctx).edit().putString("saved", endpoint).apply();
                        // Addresses this phone used before are dead now: take them off the list.
                        for (String old : Push.oldTokens(ctx)) {
                            Cloud.removePhone(ctx, old);
                            Push.forgetOld(ctx, old);
                        }
                    } catch (Exception e) {
                        Log.w(TAG, "couldn't save push address", e);
                    } finally {
                        pr.finish();
                    }
                }).start();
                break;
            }
            case "org.unifiedpush.android.connector.MESSAGE": {
                byte[] b = i.getByteArrayExtra("bytesMessage");
                Push.ack(ctx, i.getStringExtra("id"));
                if (b != null) ZoneCard.update(ctx, new String(b, StandardCharsets.UTF_8));
                break;
            }
            case "org.unifiedpush.android.connector.UNREGISTERED":
            case "org.unifiedpush.android.connector.REGISTRATION_FAILED":
                Log.w(TAG, action + " " + i.getStringExtra("reason"));
                Push.retireToken(ctx);
                break;
            default:
                break;
        }
    }
}
