// Irrigation bridge watchdog. Runs on Google's servers, not the shed PC, so it can
// tell you when the shed PC, its internet or the bridge has stopped.
//
// Paste this whole file into its own Apps Script project, separate from the Outback
// Monitor's, so the two heartbeats can never cover for each other. It holds no secrets:
// add these under Project Settings > Script Properties instead (values are in
// scratch\watchdog-values.txt after running tools\make_watchdog_script.py):
//   SECRET      must match watchdog_secret in config.toml
//   NTFY_TOPIC  your ntfy topic
//   NTFY_TOKEN  only if your ntfy topic needs a login (otherwise leave it out)
// Set-up steps are in README.md ("Watchdog").

var NTFY_SERVER = "https://ntfy.sh";
// The bridge checks in every 15 minutes; alert after this long without one.
var SILENCE_MINUTES = 45;

function setting(name) {
  return PropertiesService.getScriptProperties().getProperty(name) || "";
}

function doPost(e) {
  var body = {};
  try { body = JSON.parse(e.postData.contents); } catch (err) {}
  var secret = setting("SECRET");
  if (!secret || body.secret !== secret) { return reply({ok: false}); }
  var props = PropertiesService.getScriptProperties();
  props.setProperty("lastHeartbeat", new Date().toISOString());
  if (props.getProperty("alerted") === "yes") {
    props.deleteProperty("alerted");
    push("Irrigation bridge is back",
         "Heartbeats have resumed from " + (body.host || "the shed PC") + ".", 3);
  }
  return reply({ok: true});
}

// Run by a time-driven trigger every 10 minutes (Triggers > Add trigger).
function checkHeartbeat() {
  var props = PropertiesService.getScriptProperties();
  var last = props.getProperty("lastHeartbeat");
  if (!last) { return; }
  var minutes = (Date.now() - new Date(last).getTime()) / 60000;
  if (minutes < SILENCE_MINUTES || props.getProperty("alerted") === "yes") { return; }
  props.setProperty("alerted", "yes");
  push("Irrigation bridge has STOPPED",
       "No heartbeat for " + Math.round(minutes) + " minutes. The shed PC, its internet or " +
       "the bridge is down. Anything watering still stops on the controller's own timer, " +
       "but no new runs, alerts or weather are being handled.", 5);
}

// Run this once by hand from the editor to check your phone gets the message.
function testNotification() {
  push("Irrigation watchdog test", "If you can read this, the watchdog can reach your phone.", 3);
}

function push(title, message, priority) {
  var token = setting("NTFY_TOKEN");
  var headers = token ? {Authorization: "Bearer " + token} : {};
  var payload = JSON.stringify({topic: setting("NTFY_TOPIC"), title: title, message: message,
                                priority: priority, tags: ["droplet"]});
  // ntfy.sh limits messages per internet address, and Google runs everyone's scripts from
  // shared ones, so it sometimes answers 429 "too many requests". Try a few times.
  var waits = [0, 10, 30];
  for (var i = 0; i < waits.length; i++) {
    if (waits[i]) { Utilities.sleep(waits[i] * 1000); }
    var code = UrlFetchApp.fetch(NTFY_SERVER, {
      method: "post", contentType: "application/json", headers: headers,
      muteHttpExceptions: true, payload: payload
    }).getResponseCode();
    Logger.log("ntfy answered " + code);
    if (code === 200) { return; }
  }
}

function reply(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
