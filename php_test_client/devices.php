<?php
declare(strict_types=1);
$page = 'devices';
$pageUrl = 'devices.php';
require __DIR__ . '/includes/dashboard.php';
require __DIR__ . '/includes/layout.php';
pageStart('Devices & privacy', $page);
showNotices($message, $error);
require __DIR__ . '/includes/devices_view.php';
pageEnd();
