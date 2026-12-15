<?php
declare(strict_types=1);

require_once __DIR__ . '/auth_helpers.php';
startBrowserSession();

$apiUrl = rtrim(getenv('API_URL') ?: 'http://localhost:8080', '/');
$message = null;
$error = null;
if ($_SERVER['REQUEST_METHOD'] === 'POST') {
    $email = trim((string) ($_POST['email'] ?? ''));
    if (!filter_var($email, FILTER_VALIDATE_EMAIL)) {
        $error = 'Enter a valid email address.';
    } else {
        [$statusCode, $body, $requestError, $headers] = apiRequest($apiUrl, 'POST', '/auth/request-code', null, ['email' => $email]);
        if ($requestError !== null) {
            $error = $requestError;
        } elseif ($statusCode >= 200 && $statusCode < 300) {
            $_SESSION['login_email'] = $email;
            header('Location: verify-code.php', true, 303);
            exit;
        } else {
            $error = apiErrorMessage($statusCode, $body, $headers, 'Unable to request a verification code.');
        }
    }
}
require_once __DIR__ . '/includes/layout.php';
pageStart('Sign in');
?>
<section class="auth-card">
<h1>Know the plant. Check the risk.</h1><p>Sign in to save your plant photos and see their cat safety results. We’ll email you a six-digit code.</p>
    <?php showNotices($message, $error); ?>
    <form method="post"><p><label>Email address <input type="email" name="email" autocomplete="email" placeholder="you@example.com" value="<?= escapeHtml($email ?? '') ?>" required></label></p><button type="submit">Send sign-in code</button></form>
    <p class="auth-link"><a href="verify-code.php">Verify a code</a></p>
</section>
<?php pageEnd(); ?>
