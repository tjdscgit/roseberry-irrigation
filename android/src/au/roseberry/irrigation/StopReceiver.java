package au.roseberry.irrigation;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Handler;
import android.os.Looper;
import android.widget.Toast;

/**
 * The card's Stop button. Sends the same Stop request as the web app; the bridge does the
 * stopping (with all its safety checks). The card then follows what the bridge says:
 * stopped -> card goes; refused or failed -> Stop button comes back and you're told why.
 */
public class StopReceiver extends BroadcastReceiver {
    static final long WAIT_MS = 45_000;

    @Override
    public void onReceive(Context ctx, Intent i) {
        String id = i.getStringExtra("id"), zone = i.getStringExtra("zone"), title = i.getStringExtra("title");
        if (id == null || zone == null) return;
        ZoneCard.markStopping(ctx, id, true);
        PendingResult pr = goAsync();
        new Thread(() -> {
            String msg;
            try {
                String cmd = Cloud.requestStop(ctx, zone);
                String[] st = waitForBridge(ctx, cmd);
                switch (st[0]) {
                    case "done":
                        msg = "Stopped " + title;
                        ZoneCard.remove(ctx, id);
                        break;
                    case "rejected":
                    case "failed":
                    case "expired":
                        msg = "Stop didn't work: " + st[1];
                        ZoneCard.markStopping(ctx, id, false);
                        break;
                    default:
                        msg = "Stop sent. The bridge hasn't answered yet; the card updates when it does.";
                }
            } catch (Exception e) {
                msg = "Couldn't send Stop. Open the app and try there.";
                ZoneCard.markStopping(ctx, id, false);   // put the Stop button back
            }
            String m = msg;
            new Handler(Looper.getMainLooper()).post(() -> {
                Toast.makeText(ctx, m, Toast.LENGTH_LONG).show();
                pr.finish();
            });
        }).start();
    }

    private static String[] waitForBridge(Context ctx, String cmd) throws Exception {
        long until = System.currentTimeMillis() + WAIT_MS;
        String[] st = {"pending", ""};
        while (System.currentTimeMillis() < until) {
            Thread.sleep(3000);
            st = Cloud.commandStatus(ctx, cmd);
            if (!st[0].equals("pending") && !st[0].equals("sent") && !st[0].equals("running")) break;
        }
        return st;
    }
}
