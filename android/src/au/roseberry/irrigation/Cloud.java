package au.roseberry.irrigation;

import android.content.Context;
import android.content.SharedPreferences;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import org.json.JSONObject;

/**
 * The app's own sign-in to the planner database (same farm login as the web app) and the two
 * things it writes: this phone's push address, and Stop requests. Blocking: call off the main thread.
 * The password is never stored, only the session Supabase hands back.
 */
public class Cloud {
    static final String URL_BASE = "https://xgvmbuqefvpmzfbywqfw.supabase.co";
    static final String KEY = "sb_publishable_0Sjh0qMDrEYTnLGigxDkdQ_EizyMp1E"; // public key, same as the web app
    static final String FARM_EMAIL = "gday@roseberrygrowers.com.au";              // the planner's shared farm login

    static SharedPreferences prefs(Context ctx) {
        return ctx.getSharedPreferences("cloud", Context.MODE_PRIVATE);
    }

    static boolean signedIn(Context ctx) {
        return prefs(ctx).getString("refresh", null) != null;
    }

    static void signIn(Context ctx, String password) throws Exception {
        JSONObject body = new JSONObject().put("email", FARM_EMAIL).put("password", password);
        saveSession(ctx, call("POST", "/auth/v1/token?grant_type=password", body.toString(), null, null));
    }

    static synchronized String accessToken(Context ctx) throws Exception {
        SharedPreferences p = prefs(ctx);
        String refresh = p.getString("refresh", null);
        if (refresh == null) throw new IllegalStateException("not signed in");
        if (System.currentTimeMillis() < p.getLong("expires", 0) - 60_000) return p.getString("access", null);
        JSONObject body = new JSONObject().put("refresh_token", refresh);
        try {
            saveSession(ctx, call("POST", "/auth/v1/token?grant_type=refresh_token", body.toString(), null, null));
        } catch (HttpError e) {
            if (e.code == 400 || e.code == 401) p.edit().remove("refresh").apply(); // session gone: sign in again
            throw e;
        }
        return p.getString("access", null);
    }

    private static void saveSession(Context ctx, String json) throws Exception {
        JSONObject s = new JSONObject(json);
        prefs(ctx).edit()
                .putString("access", s.getString("access_token"))
                .putString("refresh", s.getString("refresh_token"))
                .putLong("expires", System.currentTimeMillis() + s.getLong("expires_in") * 1000)
                .apply();
    }

    /** Tell the bridge where to push this phone's cards. */
    static void savePhone(Context ctx, String token, String endpoint) throws Exception {
        JSONObject row = new JSONObject().put("Token", token).put("Endpoint", endpoint)
                .put("Device", android.os.Build.MODEL)
                .put("Updated at", new java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssXXX", java.util.Locale.ROOT)
                        .format(new java.util.Date()));
        call("POST", "/rest/v1/irrigation_phones?on_conflict=Token", row.toString(),
                accessToken(ctx), "resolution=merge-duplicates");
    }

    static void removePhone(Context ctx, String token) throws Exception {
        call("DELETE", "/rest/v1/irrigation_phones?Token=eq." + java.net.URLEncoder.encode(token, "UTF-8"),
                null, accessToken(ctx), null);
    }

    /** Ask the bridge to stop a zone, exactly like the web app's Stop button. */
    static String requestStop(Context ctx, String zoneId) throws Exception {
        JSONObject row = new JSONObject().put("Action", "stop").put("Zone", zoneId).put("Requested by", "phone card");
        String out = call("POST", "/rest/v1/irrigation_commands", row.toString(), accessToken(ctx),
                "return=representation");
        return new org.json.JSONArray(out).getJSONObject(0).getString("id");
    }

    /** {Status, Result} of one request, e.g. {"done", "stopped Z4 — Plot D"}. */
    static String[] commandStatus(Context ctx, String id) throws Exception {
        String out = call("GET", "/rest/v1/irrigation_commands?select=Status,Result&id=eq." + id, null,
                accessToken(ctx), null);
        JSONObject r = new org.json.JSONArray(out).getJSONObject(0);
        return new String[]{r.optString("Status"), r.optString("Result")};
    }

    static class HttpError extends Exception {
        final int code;
        HttpError(int code, String msg) { super("HTTP " + code + ": " + msg); this.code = code; }
    }

    private static String call(String method, String path, String body, String bearer, String prefer) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(URL_BASE + path).openConnection();
        c.setConnectTimeout(15000);
        c.setReadTimeout(15000);
        c.setRequestMethod(method);
        c.setRequestProperty("apikey", KEY);
        c.setRequestProperty("Content-Type", "application/json");
        if (bearer != null) c.setRequestProperty("Authorization", "Bearer " + bearer);
        if (prefer != null) c.setRequestProperty("Prefer", prefer);
        if (body != null) {
            c.setDoOutput(true);
            try (OutputStream o = c.getOutputStream()) { o.write(body.getBytes(StandardCharsets.UTF_8)); }
        }
        int code = c.getResponseCode();
        String text = read(code >= 400 ? c.getErrorStream() : c.getInputStream());
        c.disconnect();
        if (code >= 400) throw new HttpError(code, text.length() > 200 ? text.substring(0, 200) : text);
        return text;
    }

    private static String read(InputStream in) throws Exception {
        if (in == null) return "";
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        byte[] buf = new byte[4096];
        for (int n; (n = in.read(buf)) > 0; ) b.write(buf, 0, n);
        in.close();
        return b.toString("UTF-8");
    }
}
