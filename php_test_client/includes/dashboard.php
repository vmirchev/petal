<?php
declare(strict_types=1);

require_once dirname(__DIR__) . '/auth_helpers.php';
startBrowserSession();

$apiUrl = rtrim(getenv('API_URL') ?: 'http://localhost:8080', '/');
$token = $_SESSION['remember_token'] ?? null;
if (!is_string($token) || $token === '') {
    header('Location: verify-code.php', true, 303);
    exit;
}

$message = $_SESSION['profile_notice'] ?? null;
unset($_SESSION['profile_notice']);
$error = null;
$photoUploadFormKey = $_SESSION['photo_upload_idempotency_key'] ??= bin2hex(random_bytes(32));
$action = $_SERVER['REQUEST_METHOD'] === 'POST' ? ($_POST['action'] ?? '') : '';
$allowedActions = match ($page) {
    'photos' => ['upload_photo', 'delete_photo', 'retry_classification'],
    'devices' => ['revoke_session', 'revoke_others', 'logout_all', 'forget_browser'],
    default => ['update_name', 'logout'],
};
if ($action !== '' && !in_array($action, $allowedActions, true)) {
    $action = '';
    $error = 'This action is not available on this page.';
}
$requestBytes = (int) ($_SERVER['CONTENT_LENGTH'] ?? 0);
$postMax = (string) ini_get('post_max_size');
$postMaxBytes = phpIniSizeBytes($postMax);
if ($_SERVER['REQUEST_METHOD'] === 'POST' && $action === '' && $postMaxBytes > 0 && $requestBytes > $postMaxBytes) {
    $error = 'The request exceeds this PHP server’s ' . $postMax . ' total upload limit. Restart the PHP server with a higher post_max_size.';
}

if ($action === 'logout' || $action === 'logout_all') {
    $path = $action === 'logout_all' ? '/auth/logout-all' : '/auth/logout';
    [$statusCode, $body, $requestError, $headers] = apiRequest($apiUrl, 'POST', $path, $token);
    if ($requestError === null && $statusCode >= 200 && $statusCode < 300) {
        clearBrowserSession();
        header('Location: request-code.php', true, 303);
        exit;
    }
    $error = $requestError ?? apiErrorMessage($statusCode, $body, $headers, 'Unable to sign out. Please try again.');
}

if ($action === 'forget_browser') {
    $_SESSION['remember_me'] = false;
    refreshBrowserCookies(false);
    $message = 'This browser will no longer remember your login after this browser session ends.';
}

if ($action === 'revoke_session' || $action === 'revoke_others') {
    $sessionId = filter_var($_POST['session_id'] ?? null, FILTER_VALIDATE_INT, ['options' => ['min_range' => 1]]);
    if ($action === 'revoke_session' && !is_int($sessionId)) {
        $error = 'Choose a valid session to sign out.';
    } else {
        $path = $action === 'revoke_others'
            ? '/auth/sessions/revoke-others'
            : '/auth/sessions/' . $sessionId . '/revoke';
        [$statusCode, $body, $requestError, $headers] = apiRequest($apiUrl, 'POST', $path, $token);
        if ($requestError !== null) {
            $error = $requestError;
        } elseif ($statusCode === 401) {
            clearBrowserSession();
            header('Location: verify-code.php', true, 303);
            exit;
        } elseif ($statusCode >= 200 && $statusCode < 300) {
            $_SESSION['profile_notice'] = $action === 'revoke_others'
                ? 'Other sessions have been signed out.' : 'The selected session has been signed out.';
            header('Location: ' . $pageUrl, true, 303);
            exit;
        } else {
            $error = apiErrorMessage($statusCode, $body, $headers, 'Unable to sign out the session.');
        }
    }
}

if ($action === 'update_name') {
    $fullName = trim((string) ($_POST['full_name'] ?? ''));
    if ($fullName === '') {
        $error = 'Enter your name.';
    } else {
        [$statusCode, $body, $requestError, $headers] = apiRequest($apiUrl, 'PUT', '/auth/me', $token, ['full_name' => $fullName]);
        if ($requestError !== null) {
            $error = $requestError;
        } elseif ($statusCode === 401) {
            clearBrowserSession();
            header('Location: verify-code.php', true, 303);
            exit;
        } elseif ($statusCode >= 200 && $statusCode < 300) {
            $_SESSION['profile_notice'] = 'Your name has been updated.';
            header('Location: profile.php', true, 303);
            exit;
        } else {
            $error = apiErrorMessage($statusCode, $body, $headers, 'Unable to update your name.');
        }
    }
}

if ($action === 'upload_photo') {
    $upload = $_FILES['photo'] ?? null;
    if (!is_array($upload)) {
        $error = 'Choose an image to upload.';
    } elseif (($upload['error'] ?? UPLOAD_ERR_NO_FILE) !== UPLOAD_ERR_OK) {
        $error = photoUploadErrorMessage((int) $upload['error']);
    } elseif (!is_string($upload['tmp_name'] ?? null) || $upload['tmp_name'] === '') {
        $error = 'The PHP server did not provide a temporary upload file. Please try again.';
    } elseif (!is_uploaded_file($upload['tmp_name'])) {
        $error = 'The image upload could not be verified.';
    } elseif (($imageHash = hash_file('sha256', $upload['tmp_name'])) === false) {
        $error = 'The uploaded image could not be read. Please try again.';
    } else {
        $formKey = $_POST['upload_form_key'] ?? null;
        // Forms opened before this update can still retry with their original key.
        $idempotencyKey = is_string($formKey)
            ? hash_hmac('sha256', $imageHash, $formKey)
            : (string) ($_POST['idempotency_key'] ?? '');
        [$statusCode, $body, $requestError, $headers] = apiMultipartRequest(
            $apiUrl, '/photos', $token, $upload['tmp_name'], (string) ($upload['name'] ?? 'image'), $idempotencyKey
        );
        if ($requestError !== null) {
            $error = $requestError;
        } elseif ($statusCode === 401) {
            clearBrowserSession();
            header('Location: verify-code.php', true, 303);
            exit;
        } elseif ($statusCode >= 200 && $statusCode < 300) {
            $message = 'Your image has been uploaded.';
            unset($_SESSION['photo_upload_idempotency_key']);
            $_SESSION['profile_notice'] = $message;
            header('Location: photos.php', true, 303);
            exit;
        } else {
            $error = apiErrorMessage($statusCode, $body, $headers, 'Unable to upload the image.');
        }
    }
}

if ($action === 'delete_photo') {
    $photoId = filter_var(
        $_POST['photo_id'] ?? null,
        FILTER_VALIDATE_INT,
        ['options' => ['min_range' => 1]],
    );
    if ($photoId === false) {
        $error = 'Choose a valid image to delete.';
    } else {
        [$statusCode, $body, $requestError, $headers] = apiRequest(
            $apiUrl, 'DELETE', '/photos/' . $photoId, $token
        );
        if ($requestError !== null) {
            $error = $requestError;
        } elseif ($statusCode === 401) {
            clearBrowserSession();
            header('Location: verify-code.php', true, 303);
            exit;
        } elseif ($statusCode >= 200 && $statusCode < 300) {
            $message = 'Your image has been queued for permanent deletion.';
            $_SESSION['profile_notice'] = $message;
            header('Location: photos.php', true, 303);
            exit;
        } else {
            $error = apiErrorMessage($statusCode, $body, $headers, 'Unable to delete your image.');
        }
    }
}

if ($action === 'retry_classification') {
    $photoId = filter_var(
        $_POST['photo_id'] ?? null,
        FILTER_VALIDATE_INT,
        ['options' => ['min_range' => 1]],
    );
    if ($photoId === false) {
        $error = 'Choose a valid image to retry.';
    } else {
        [$statusCode, $body, $requestError, $headers] = apiRequest(
            $apiUrl, 'POST', '/photos/' . $photoId . '/classification/retry', $token
        );
        if ($requestError !== null) {
            $error = $requestError;
        } elseif ($statusCode === 401) {
            clearBrowserSession();
            header('Location: verify-code.php', true, 303);
            exit;
        } elseif ($statusCode >= 200 && $statusCode < 300) {
            $_SESSION['profile_notice'] = 'Classification has been queued again. Reload this page later to see the result.';
            header('Location: ' . $pageUrl, true, 303);
            exit;
        } else {
            $error = apiErrorMessage($statusCode, $body, $headers, 'Unable to retry classification.');
        }
    }
}

[$statusCode, $profile, $requestError, $headers] = apiRequest($apiUrl, 'GET', '/auth/me', $token);
if ($requestError !== null) {
    $error = $requestError;
    $profile = [];
} elseif ($statusCode === 401) {
    clearBrowserSession();
    header('Location: verify-code.php', true, 303);
    exit;
} elseif ($statusCode < 200 || $statusCode >= 300) {
    $error = apiErrorMessage($statusCode, $profile, $headers, 'Unable to load your profile.');
    $profile = [];
}

$sessions = [];
$photos = [];
$nextCursor = null;
if ($profile !== []) {
    if ($page === 'devices') {
    [$sessionStatus, $sessionBody, $sessionError, $sessionHeaders] = apiRequest($apiUrl, 'GET', '/auth/sessions', $token);
    if ($sessionError !== null) {
        $error = $sessionError;
    } elseif ($sessionStatus >= 200 && $sessionStatus < 300) {
        $sessions = is_array($sessionBody['sessions'] ?? null) ? $sessionBody['sessions'] : [];
    } elseif ($sessionStatus === 401) {
        clearBrowserSession();
        header('Location: verify-code.php', true, 303);
        exit;
    } else {
        $error = apiErrorMessage($sessionStatus, $sessionBody, $sessionHeaders, 'Unable to load active sessions.');
    }

    }
    if ($page === 'photos') {
    [$photosStatus, $photosBody, $photosError, $photosHeaders] = apiRequest($apiUrl, 'GET', '/photos?limit=24' . (is_string($_GET['cursor'] ?? null) ? '&cursor=' . rawurlencode($_GET['cursor']) : ''), $token);
    if ($photosError !== null) {
        $error = $photosError;
    } elseif ($photosStatus >= 200 && $photosStatus < 300) {
        $photos = is_array($photosBody['photos'] ?? null) ? $photosBody['photos'] : [];
        $nextCursor = is_string($photosBody['next_cursor'] ?? null) ? $photosBody['next_cursor'] : null;
    } elseif ($photosStatus === 401) {
        clearBrowserSession();
        header('Location: verify-code.php', true, 303);
        exit;
    } else {
        $error = apiErrorMessage($photosStatus, $photosBody, $photosHeaders, 'Unable to load your images.');
    }
    }
}
$fullName = trim((string) ($profile['u_full_name'] ?? ''));
$supportedClasses = [];
if ($page === 'photos') {
    [$classesStatus, $classesBody, $classesError] = apiRequest($apiUrl, 'GET', '/model/classes');
    if ($classesError === null && $classesStatus === 200 && is_array($classesBody['classes'] ?? null)) {
        $supportedClasses = array_values(array_filter($classesBody['classes'], 'is_string'));
    }
}
