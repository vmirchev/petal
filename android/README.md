# Android app: local setup

The Android debug app can use **HTTP on your local network**. HTTPS is not
required for local testing. The debug manifest permits cleartext traffic.
The app identifier was changed for the portfolio release, so an earlier debug
installation may appear as a separate app. Remove the earlier installation if
you want to avoid two launch icons.

Set the backend address in
[`app/src/debug/java/com/petalsafe/app/data/ApiConfig.kt`](app/src/debug/java/com/petalsafe/app/data/ApiConfig.kt):

```kotlin
const val BASE_URL = "http://YOUR_LAN_IP:8080"
```

Use the Mac's LAN address when testing on a physical phone. Both devices must
be on the same network. For the Android emulator, use
`http://10.0.2.2:8080` instead. The URL is compiled into the app, so rebuild
and reinstall after changing it.

Before opening the app, visit `http://YOUR_LAN_IP:8080/health` in the phone's
browser. It should return an OK response. The backend publishes port 8080 in
`backend/docker-compose.yml`. On Android 17, allow the app's **Local network
access** prompt.

This HTTP setup is for local development. A public release needs an HTTPS
endpoint. Release builds use a separate
[`ApiConfig.kt`](app/src/release/java/com/petalsafe/app/data/ApiConfig.kt)
with an intentionally invalid placeholder URL. Set that to the real HTTPS API
address before publishing. Cleartext HTTP is disabled in the release manifest.

## Connection and retry behavior

Network and timeout failures show a message with a retry path. My plants and
Devices & privacy offer **Try again** when their lists fail to load. An image
that fails to load offers **Retry image**, which refreshes its signed URL.
Pending classifications keep checking automatically. The Identify screen lets
you cancel an in-progress upload and retry the same image with its idempotency
key; a canceled request may already have reached the server, so the retry can
return the same photo instead of creating a duplicate.
