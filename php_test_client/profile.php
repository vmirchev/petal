<?php
declare(strict_types=1);
$page = 'account';
$pageUrl = 'profile.php';
require __DIR__ . '/includes/dashboard.php';
require __DIR__ . '/includes/layout.php';
pageStart('Account', $page);
showNotices($message, $error);
require __DIR__ . '/includes/account_view.php';
pageEnd();
