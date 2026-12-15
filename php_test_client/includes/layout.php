<?php
declare(strict_types=1);

function escapeHtml(string $value): string
{
    return htmlspecialchars($value, ENT_QUOTES, 'UTF-8');
}

function friendlyDate(string $value): string
{
    try {
        return (new DateTimeImmutable($value))->format('M j, Y · H:i');
    } catch (Exception) {
        return 'Date unavailable';
    }
}

function pageStart(string $title, string $active = ''): void
{
    ?>
    <!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="theme-color" content="#f3f7f2">
    <title><?= escapeHtml($title) ?> | Petal</title><link rel="stylesheet" href="assets/app.css"></head>
    <body><a class="skip-link" href="#main">Skip to content</a>
    <header class="site-header"><div class="header-inner"><a class="brand" href="<?= $active !== '' ? 'photos.php' : 'request-code.php' ?>" aria-label="Petal home"><span class="brand-mark" aria-hidden="true"><img src="assets/petal-mark.svg" alt=""></span><span>petal</span></a>
    <?php if ($active !== ''): ?><nav aria-label="Main navigation">
    <?php foreach (['photos' => ['photos.php', 'My plants'], 'account' => ['profile.php', 'Account'], 'devices' => ['devices.php', 'Devices & privacy']] as $key => [$url, $label]): ?>
        <a href="<?= $url ?>"<?= $key === $active ? ' class="active" aria-current="page"' : '' ?>><?= escapeHtml($label) ?></a>
    <?php endforeach; ?></nav><?php else: ?><span class="header-note">Plants, with peace of mind.</span><?php endif; ?>
    </div></header><main id="main" class="page <?= $active === '' ? 'auth-page' : '' ?>">
    <?php
}

function showNotices(?string $message, ?string $error): void
{
    if ($message !== null) {
        echo '<div class="notice success" role="status">' . escapeHtml($message) . '</div>';
    }
    if ($error !== null) {
        echo '<div class="notice error" role="alert">' . escapeHtml($error) . '</div>';
    }
}

function pageEnd(): void
{
    ?>
    </main><footer class="site-footer"><span>Petal</span><span>Identification can be wrong. Verify a plant before acting on its cat safety result.</span></footer>
    <script src="assets/app.js" defer></script></body></html>
    <?php
}
