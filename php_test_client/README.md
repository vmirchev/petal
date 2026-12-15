# Local browser client

The backend accepts images up to 10 MiB. PHP's default upload limit is often
smaller, so start the development server with matching limits from the project
root:

```bash
php -d upload_max_filesize=10M -d post_max_size=12M -S 127.0.0.1:8090 -t php_test_client
```

Open `http://127.0.0.1:8090/`. It redirects to sign-in or your plants. The client calls the backend at
`http://localhost:8080` by default; set `API_URL` when using another backend.

The verify-code page offers **Remember me on this device**, unchecked by default.
Without it, the HttpOnly login and device-ID cookies last for the browser
session. Selecting it makes both cookies persist for up to 365 days, subject to
the backend's own idle and maximum session limits. The bearer token stays on the
PHP server. Cookies use `Secure` when the PHP page is served over HTTPS.

The profile explains the cookies and offers **Stop remembering this browser**,
which converts both cookies back to session cookies while keeping the current
login. Logout clears the login and returns both cookies to session duration.
Existing persistent cookies from the previous implementation also return to
session duration unless the user has explicitly selected Remember me.

The profile page lists active sessions. Use **Sign out this session** beside an
old entry, or **Sign out all other sessions** to clear the backlog at once.
New logins with the same device ID replace its previous backend session.
When Remember me is off, closing the browser can discard that device ID;
a later login can therefore create a new entry. Users who want the browser
recognized across restarts should select Remember me.

## Pages

- **My plants** (`photos.php`): uploads, plant cards, classification progress,
  toxicity sources, supported classes, expandable energy details, and pagination.
  Pending results update in place about every five seconds while the tab is visible.
  The browser calls the same-origin `photo-status.php` endpoint, which checks
  the backend using the login held in the PHP session. The Refresh results link
  remains available if JavaScript is disabled.
- **Account** (`profile.php`): name, email, and sign out.
- **Devices & privacy** (`devices.php`): active sessions, revocation, and Remember me controls.

All pages share local CSS and JavaScript assets, with layouts for phones and
larger screens. After sign-in, the client opens My plants. The PHP development
server serves changes directly; reload your browser to use the new pages.

## Local network

To open the PHP client from another device on this network, run it from the
project root with `-S 0.0.0.0:8090` instead of `127.0.0.1:8090`, then visit
`http://YOUR_LAN_IP:8090/`. The PHP process still calls the
backend through `localhost:8080` when both run on this computer. The Android
development build needs an API URL such as `http://YOUR_LAN_IP:8080` and must
be rebuilt after an address change.
