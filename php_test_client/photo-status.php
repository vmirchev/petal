<?php
declare(strict_types=1);

require_once __DIR__ . '/auth_helpers.php';
require_once __DIR__ . '/includes/layout.php';
startBrowserSession();
header('Content-Type: application/json; charset=UTF-8');
header('Cache-Control: no-store');

function statusResponse(int $status, array $payload): never
{
    http_response_code($status);
    echo json_encode($payload, JSON_THROW_ON_ERROR);
    exit;
}

if ($_SERVER['REQUEST_METHOD'] !== 'GET') {
    header('Allow: GET');
    statusResponse(405, ['error' => 'Method not allowed.']);
}

$photoId = filter_var($_GET['id'] ?? null, FILTER_VALIDATE_INT, ['options' => ['min_range' => 1]]);
if (!is_int($photoId)) {
    statusResponse(400, ['error' => 'Invalid photo ID.']);
}
$token = $_SESSION['remember_token'] ?? null;
if (!is_string($token) || $token === '') {
    statusResponse(401, ['error' => 'Sign in again to see your results.']);
}

$apiUrl = rtrim(getenv('API_URL') ?: 'http://localhost:8080', '/');
[$statusCode, $photo, $requestError, $headers] = apiRequest(
    $apiUrl, 'GET', '/photos/' . $photoId . '/classification', $token
);
if ($requestError !== null) {
    statusResponse(503, ['error' => 'Could not check this result right now.']);
}
if ($statusCode === 401) {
    clearBrowserSession();
    statusResponse(401, ['error' => 'Your session expired. Please sign in again.']);
}
if ($statusCode === 404) {
    statusResponse(404, ['error' => 'This photo is no longer available.']);
}
if ($statusCode < 200 || $statusCode >= 300 || (int) ($photo['photo_id'] ?? 0) !== $photoId) {
    statusResponse(503, ['error' => 'Could not check this result right now.']);
}

ob_start();
require __DIR__ . '/includes/photo_result.php';
$html = ob_get_clean();
statusResponse(200, [
    'status' => $classificationStatus,
    'html' => $html,
]);
