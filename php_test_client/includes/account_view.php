<div class="section-heading"><div><h1>Account</h1><p>Manage your name and sign-in details.</p></div></div>
<div class="settings-grid"><section class="panel"><h2>Personal details</h2><p class="muted">Your email is used to sign you in.</p>
<label>Email address<input type="email" value="<?= escapeHtml((string) ($profile['u_email'] ?? '')) ?>" disabled></label>
<form method="post"><input type="hidden" name="action" value="update_name">
<label>Your name<input type="text" name="full_name" maxlength="255" value="<?= escapeHtml($fullName) ?>" autocomplete="name" placeholder="What should we call you?" required></label>
<button type="submit">Save changes</button></form></section>
<aside class="panel accent"><h2>Your plant collection</h2><p>Review saved photos, identification progress, and cat safety findings in one place.</p><a class="button" href="photos.php">View my plants</a></aside></div>
<section class="panel signout"><div><h2>Sign out</h2><p>End your session in this browser. Your saved photos remain in your account.</p></div><form method="post"><input type="hidden" name="action" value="logout"><button class="secondary" type="submit">Sign out of this browser</button></form></section>
