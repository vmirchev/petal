<?php
declare(strict_types=1);

require_once __DIR__ . '/auth_helpers.php';
startBrowserSession();

$apiUrl = rtrim(getenv('API_URL') ?: 'http://localhost:8080', '/');
$error = null;
$rememberMe = $_SERVER['REQUEST_METHOD'] === 'POST' && ($_POST['remember_me'] ?? '') === '1';
if ($_SERVER['REQUEST_METHOD'] === 'POST') {
    $email = trim((string) ($_POST['email'] ?? ''));
    $code = trim((string) ($_POST['code'] ?? ''));
    if (!filter_var($email, FILTER_VALIDATE_EMAIL)) {
        $error = 'Enter a valid email address.';
    } elseif (!preg_match('/^\d{6}$/', $code)) {
        $error = 'Enter the six-digit code from the email.';
    } else {
        [$statusCode, $body, $requestError, $headers] = apiRequest($apiUrl, 'POST', '/auth/verify-code', null, ['email' => $email, 'code' => $code]);
        if ($requestError !== null) {
            $error = $requestError;
        } elseif ($statusCode >= 200 && $statusCode < 300 && is_string($body['remember_token'] ?? null)) {
            session_regenerate_id(true);
            $_SESSION['remember_token'] = $body['remember_token'];
            $_SESSION['remember_me'] = $rememberMe;
            refreshBrowserCookies($rememberMe);
            header('Location: photos.php', true, 303);
            exit;
        } else {
            $error = apiErrorMessage($statusCode, $body, $headers, 'Unable to verify the code.');
        }
    }
}
require_once __DIR__ . '/includes/layout.php';
pageStart('Verify code');
?>
<section class="auth-card">
<h1>Check your inbox.</h1><p>Enter the six-digit code we sent to your email to sign in.</p>
    <?php showNotices(null, $error); ?>
    <form method="post">
        <p><label>Email <input type="email" name="email" autocomplete="email" placeholder="you@example.com" value="<?= escapeHtml((string) ($_POST['email'] ?? $_SESSION['login_email'] ?? '')) ?>" required></label></p>
        <p><label>Code <input type="text" name="code" autocomplete="one-time-code" inputmode="numeric" pattern="\d{6}" maxlength="6" required></label></p>
        <p><label><input type="checkbox" name="remember_me" value="1"<?= $rememberMe ? ' checked' : '' ?>> Remember me on this device</label></p>
        <p class="help">If selected, cookies keep you signed in and recognize this browser for up to 365 days.
            Otherwise, the cookies last for this browser session. Backend session expiry still applies.
            You can stop remembering this browser from your profile.</p>
        <button type="submit">Verify and sign in</button>
    </form>
    <p class="auth-link"><a href="request-code.php">Request a code</a></p>
</section>
<?php pageEnd(); ?>
