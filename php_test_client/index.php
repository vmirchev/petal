<?php
declare(strict_types=1);

require_once __DIR__ . '/auth_helpers.php';
startBrowserSession();

$token = $_SESSION['remember_token'] ?? null;
header('Location: ' . (is_string($token) && $token !== '' ? 'photos.php' : 'request-code.php'), true, 303);
exit;
