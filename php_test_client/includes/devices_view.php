<div class="section-heading"><div><h1>Devices &amp; privacy</h1><p>Manage signed-in browsers and how long this browser remembers you.</p></div></div>
<section class="panel"><h2>Remember this browser</h2>
    <p>We use cookies to keep you signed in and identify this browser in your sessions list.
        They are HttpOnly and are not used for advertising or analytics.</p>
    <?php if (($_SESSION['remember_me'] ?? false) === true): ?>
        <p>This browser is remembered for up to 365 days, subject to session expiry or revocation.</p>
        <form method="post"><input type="hidden" name="action" value="forget_browser"><button type="submit">Stop remembering this browser</button></form>
    <?php else: ?>
        <p>Your login cookies last for this browser session.</p>
    <?php endif; ?>
</section><section class="panel"><h2>Signed-in devices</h2>
    <?php if ($sessions === []): ?><p>No active sessions found.</p><?php else: ?><ul class="device-list">
        <?php foreach ($sessions as $session): ?><li>
            <?= !empty($session['is_current']) ? '<strong>This browser</strong> — ' : '' ?>
            <span class="device-label">Browser ID</span> <?= htmlspecialchars((string) ($session['device_id'] ?? 'Unknown'), ENT_QUOTES, 'UTF-8') ?>;
            last used <?= htmlspecialchars(friendlyDate((string) ($session['last_used_at'] ?? '')), ENT_QUOTES, 'UTF-8') ?>
            <?php if (empty($session['is_current'])): ?>
                <form method="post">
                    <input type="hidden" name="action" value="revoke_session">
                    <input type="hidden" name="session_id" value="<?= (int) ($session['session_id'] ?? 0) ?>">
                    <button type="submit">Sign out this session</button>
                </form>
            <?php endif; ?>
        </li><?php endforeach; ?>
    </ul><?php endif; ?>
    <?php if (count($sessions) > 1): ?>
        <form method="post"><input type="hidden" name="action" value="revoke_others"><button type="submit">Sign out all other sessions</button></form>
    <?php endif; ?>
    <form method="post"><input type="hidden" name="action" value="logout_all"><button class="secondary danger" type="submit">Sign out everywhere</button></form>
</section>
