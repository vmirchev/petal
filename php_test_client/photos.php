<?php
declare(strict_types=1);
$page = 'photos';
$pageUrl = 'photos.php';
require __DIR__ . '/includes/dashboard.php';
require __DIR__ . '/includes/layout.php';
pageStart('My plants', $page);
showNotices($message, $error);
require __DIR__ . '/includes/photos_view.php';
pageEnd();
