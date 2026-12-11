package au.roseberry.irrigation;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Insets;
import android.view.Window;
import android.view.WindowInsets;
import android.net.Uri;
import android.os.Bundle;
import android.text.InputType;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.Toast;

/** Shows the irrigation web app, and sets this phone up for live zone cards. */
public class MainActivity extends Activity {
    static final String APP_URL = "https://tjdscgit.github.io/roseberry-irrigation/";
    private WebView web;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        requestWindowFeature(Window.FEATURE_NO_TITLE);   // no "Roseberry Irrigation" bar on top
        web = new WebView(this);
        // Keep the page clear of the status bar and gesture bar: the web view sits in a frame
        // whose padding is the size of those bars (padding on a web view itself is ignored).
        FrameLayout frame = new FrameLayout(this);
        frame.addView(web);
        frame.setOnApplyWindowInsetsListener((v, insets) -> {
            Insets bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.ime());
            v.setPadding(bars.left, bars.top, bars.right, bars.bottom);
            return WindowInsets.CONSUMED;
        });
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        web.setWebViewClient(new WebViewClient());
        web.setWebChromeClient(new WebChromeClient());   // shows the page's "Are you sure?" pop-ups
        setContentView(frame);
        // Behind the bars: match the page's own background, light or dark.
        boolean dark = (getResources().getConfiguration().uiMode
                & android.content.res.Configuration.UI_MODE_NIGHT_MASK) == android.content.res.Configuration.UI_MODE_NIGHT_YES;
        frame.setBackgroundColor(dark ? 0xFF121716 : 0xFFF4F3EF);
        if (saved == null) web.loadUrl(APP_URL); else web.restoreState(saved);

        ZoneCard.render(this);
        if (checkSelfPermission("android.permission.POST_NOTIFICATIONS") == PackageManager.PERMISSION_GRANTED) {
            setUpCards();
        } else {
            requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, 1);
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        if (results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) setUpCards();
    }

    /** ntfy installed? signed in? then (re)register with ntfy. Repeating this is harmless. */
    private void setUpCards() {
        if (!Push.ntfyInstalled(this)) {
            new AlertDialog.Builder(this)
                    .setTitle("Live cards need ntfy")
                    .setMessage("Zone cards reach this phone through the ntfy app. Install ntfy, then open this app again.")
                    .setPositiveButton("Get ntfy", (d, w) -> startActivity(new Intent(Intent.ACTION_VIEW,
                            Uri.parse("market://details?id=" + Push.NTFY))))
                    .setNegativeButton("Later", null)
                    .show();
            return;
        }
        if (Cloud.signedIn(this)) {
            Push.register(this);
            return;
        }
        EditText pw = new EditText(this);
        pw.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        pw.setHint("Farm password");
        new AlertDialog.Builder(this)
                .setTitle("Turn on live zone cards")
                .setMessage("Enter the farm password (same as the irrigation app). It's only used once to sign this phone in; it isn't stored.")
                .setView(pw)
                .setPositiveButton("Sign in", (d, w) -> signIn(pw.getText().toString()))
                .setNegativeButton("Not now", null)
                .show();
    }

    private void signIn(String password) {
        new Thread(() -> {
            String msg;
            try {
                Cloud.signIn(this, password);
                msg = "Signed in. Live zone cards are on.";
            } catch (Exception e) {
                msg = "Sign-in didn't work: " + e.getMessage();
            }
            String m = msg;
            runOnUiThread(() -> {
                Toast.makeText(this, m, Toast.LENGTH_LONG).show();
                if (Cloud.signedIn(this)) Push.register(this);
            });
        }).start();
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) web.goBack(); else super.onBackPressed();
    }
}
