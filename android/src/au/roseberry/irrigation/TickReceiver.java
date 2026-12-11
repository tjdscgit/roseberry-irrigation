package au.roseberry.irrigation;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Re-draws the cards so the progress bars move along. */
public class TickReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context ctx, Intent i) {
        ZoneCard.render(ctx);
    }
}
