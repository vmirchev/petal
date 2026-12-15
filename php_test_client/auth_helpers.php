<?php
declare(strict_types=1);

const BROWSER_COOKIE_LIFETIME_SECONDS = 365 * 24 * 60 * 60;
const DEVICE_COOKIE_NAME = 'flower_device_id';

function browserCookieOptions(bool $remember = false): array
{
    return [
        'expires' => $remember ? time() + BROWSER_COOKIE_LIFETIME_SECONDS : 0,
        'path' => '/',
        'secure' => !empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off',
        'httponly' => true,
        'samesite' => 'Lax',
    ];
}

function refreshBrowserCookies(bool $remember): void
{
    setcookie(session_name(), session_id(), browserCookieOptions($remember));
    $deviceId = $_SESSION['device_id'] ?? null;
    if (is_string($deviceId) && preg_match('/^[a-f0-9]{32}$/', $deviceId)) {
        setcookie(DEVICE_COOKIE_NAME, $deviceId, browserCookieOptions($remember));
        $_COOKIE[DEVICE_COOKIE_NAME] = $deviceId;
    }
}

function startBrowserSession(): void
{
    // Keep the bearer token on the PHP server. The browser gets only the
    // opaque PHP session ID, persistent only after an explicit choice.
    ini_set('session.gc_maxlifetime', (string) BROWSER_COOKIE_LIFETIME_SECONDS);
    ini_set('session.use_strict_mode', '1');
    session_set_cookie_params([
        'lifetime' => 0,
        'path' => '/',
        'secure' => browserCookieOptions()['secure'],
        'httponly' => true,
        'samesite' => 'Lax',
    ]);
    session_start();
    browserDeviceId();
    $remember = ($_SESSION['remember_me'] ?? false) === true
        && is_string($_SESSION['remember_token'] ?? null);
    refreshBrowserCookies($remember);
}

function phpIniSizeBytes(string $value): int
{
    if (!preg_match('/^\s*(\d+(?:\.\d+)?)\s*([KMG]?)B?\s*$/i', $value, $matches)) {
        return 0;
    }
    $power = ['' => 0, 'K' => 1, 'M' => 2, 'G' => 3][strtoupper($matches[2])];
    return (int) ((float) $matches[1] * (1024 ** $power));
}

function photoUploadErrorMessage(int $code): string
{
    return match ($code) {
        UPLOAD_ERR_INI_SIZE => 'The image exceeds this PHP server’s ' . ini_get('upload_max_filesize') . ' file limit. Restart the PHP server with a higher upload_max_filesize and post_max_size.',
        UPLOAD_ERR_FORM_SIZE => 'The image exceeds the form’s upload limit.',
        UPLOAD_ERR_PARTIAL => 'The image upload was interrupted. Please try again.',
        UPLOAD_ERR_NO_FILE => 'Choose an image to upload.',
        UPLOAD_ERR_NO_TMP_DIR => 'The PHP server has no temporary upload directory.',
        UPLOAD_ERR_CANT_WRITE => 'The PHP server could not save the uploaded image.',
        UPLOAD_ERR_EXTENSION => 'A PHP extension blocked the image upload.',
        default => 'The image upload failed (PHP error ' . $code . ').',
    };
}

function browserDeviceId(): string
{
    $deviceId = $_COOKIE[DEVICE_COOKIE_NAME] ?? null;
    if (!is_string($deviceId) || !preg_match('/^[a-f0-9]{32}$/', $deviceId)) {
        $deviceId = $_SESSION['device_id'] ?? null;
        if (!is_string($deviceId) || !preg_match('/^[a-f0-9]{32}$/', $deviceId)) {
            $deviceId = bin2hex(random_bytes(16));
        }
    }
    $_SESSION['device_id'] = $deviceId;
    return $deviceId;
}

/** @return array{0:int, 1:array<string,mixed>, 2:?string, 3:array<string,string>} */
function apiRequest(string $apiUrl, string $method, string $path, ?string $token = null, ?array $payload = null): array
{
    $headers = ['Accept: application/json', 'Content-Type: application/json', 'X-Device-Id: ' . browserDeviceId()];
    if ($token !== null && $token !== '') {
        $headers[] = 'Authorization: Bearer ' . $token;
    }
    $responseHeaders = [];
    $request = curl_init($apiUrl . $path);
    $options = [
        CURLOPT_CUSTOMREQUEST => $method,
        CURLOPT_HTTPHEADER => $headers,
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_TIMEOUT => 10,
        CURLOPT_HEADERFUNCTION => static function ($curl, string $header) use (&$responseHeaders): int {
            $parts = explode(':', $header, 2);
            if (count($parts) === 2) {
                $responseHeaders[strtolower(trim($parts[0]))] = trim($parts[1]);
            }
            return strlen($header);
        },
    ];
    if ($payload !== null) {
        $options[CURLOPT_POSTFIELDS] = json_encode($payload, JSON_THROW_ON_ERROR);
    }
    curl_setopt_array($request, $options);
    $response = curl_exec($request);
    $statusCode = (int) curl_getinfo($request, CURLINFO_RESPONSE_CODE);
    $curlError = curl_error($request);
    curl_close($request);
    if ($response === false) {
        return [$statusCode, [], 'API request failed: ' . $curlError, $responseHeaders];
    }
    $body = $response === '' ? [] : json_decode($response, true);
    return [$statusCode, is_array($body) ? $body : [], null, $responseHeaders];
}

/** @return array{0:int, 1:array<string,mixed>, 2:?string, 3:array<string,string>} */
function apiMultipartRequest(string $apiUrl, string $path, string $token, string $filePath, string $originalName, string $idempotencyKey): array
{
    $responseHeaders = [];
    $request = curl_init($apiUrl . $path);
    $upload = new CURLFile($filePath, mime_content_type($filePath) ?: 'application/octet-stream', $originalName);
    curl_setopt_array($request, [
        CURLOPT_POST => true,
        CURLOPT_HTTPHEADER => ['Accept: application/json', 'Authorization: Bearer ' . $token, 'X-Device-Id: ' . browserDeviceId(), 'Idempotency-Key: ' . $idempotencyKey],
        CURLOPT_POSTFIELDS => ['file' => $upload],
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_TIMEOUT => 30,
        CURLOPT_HEADERFUNCTION => static function ($curl, string $header) use (&$responseHeaders): int {
            $parts = explode(':', $header, 2);
            if (count($parts) === 2) {
                $responseHeaders[strtolower(trim($parts[0]))] = trim($parts[1]);
            }
            return strlen($header);
        },
    ]);
    $response = curl_exec($request);
    $statusCode = (int) curl_getinfo($request, CURLINFO_RESPONSE_CODE);
    $curlError = curl_error($request);
    curl_close($request);
    if ($response === false) {
        return [$statusCode, [], 'API request failed: ' . $curlError, $responseHeaders];
    }
    $body = $response === '' ? [] : json_decode($response, true);
    return [$statusCode, is_array($body) ? $body : [], null, $responseHeaders];
}

/** @param array<string,mixed> $body @param array<string,string> $headers */
function apiErrorMessage(int $statusCode, array $body, array $headers, string $fallback): string
{
    $message = is_string($body['detail'] ?? null) ? $body['detail'] : $fallback;
    return $statusCode === 429 && isset($headers['retry-after'])
        ? $message . ' Try again in ' . (int) $headers['retry-after'] . ' seconds.'
        : $message;
}

function clearBrowserSession(): void
{
    $deviceId = $_SESSION['device_id'] ?? null;
    $_SESSION = [];
    session_regenerate_id(true);
    if (is_string($deviceId) && preg_match('/^[a-f0-9]{32}$/', $deviceId)) {
        $_SESSION['device_id'] = $deviceId;
    }
    refreshBrowserCookies(false);
}
