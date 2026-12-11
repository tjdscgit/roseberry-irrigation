package au.roseberry.irrigation;

import android.app.Service;
import android.content.Intent;
import android.os.Binder;
import android.os.IBinder;

/** UnifiedPush asks for this: ntfy binds to it briefly so a card update isn't held back. */
public class RaiseService extends Service {
    @Override
    public IBinder onBind(Intent intent) {
        return new Binder();
    }
}
