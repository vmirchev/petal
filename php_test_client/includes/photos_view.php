<header class="page-heading">
    <div><h1>My plants</h1><p>Identify what is growing at home and check what the result means for your cat.</p></div>
    <a class="quiet-action" href="photos.php">Refresh results</a>
</header>

<section class="upload-workbench" aria-labelledby="upload-title">
    <div class="workbench-intro">
        <span class="workbench-mark" aria-hidden="true"><img src="assets/petal-mark.svg" alt=""></span>
        <h2 id="upload-title">Start with a photo.</h2>
        <p>Photograph the leaves or flower in clear light. We’ll identify the plant, then show any cat safety information we have.</p>
        <span class="workbench-step">Photo <span aria-hidden="true">→</span> identification <span aria-hidden="true">→</span> cat safety</span>
    </div>
    <form class="upload-form" method="post" enctype="multipart/form-data">
        <input type="hidden" name="action" value="upload_photo">
        <input type="hidden" name="upload_form_key" value="<?= escapeHtml($photoUploadFormKey) ?>">
        <label for="photo-upload">Plant photo</label>
        <input id="photo-upload" type="file" name="photo" accept="image/jpeg,image/png,image/webp" aria-describedby="photo-help" required>
        <p id="photo-help" class="field-help">JPEG, PNG or WebP. Up to <?= escapeHtml((string) ini_get('upload_max_filesize')) ?>.</p>
        <div class="upload-preview" hidden><img alt="Selected photo preview"></div>
        <button type="submit">Upload photo</button>
    </form>
</section>

<div class="collection-heading"><div><h2>Saved photos</h2><p>Results update here as soon as identification finishes.</p></div>
<?php if ($supportedClasses !== []): ?>
    <details class="supported"><summary>Plants we can recognize <span><?= count($supportedClasses) ?></span></summary>
        <p>Photos outside these species may be marked as not recognized.</p>
        <ul><?php foreach ($supportedClasses as $className): ?><li><?= escapeHtml($className) ?></li><?php endforeach; ?></ul>
    </details>
<?php endif; ?>
</div>

<?php if ($photos === [] && $error === null): ?>
    <div class="empty-state"><span class="empty-icon" aria-hidden="true"><img src="assets/petal-mark.svg" alt=""></span>
        <h3>No photos yet</h3><p>Your first identification will appear here. Choose a plant photo to begin.</p>
        <a href="#photo-upload">Choose a photo</a>
    </div>
<?php elseif ($photos !== []): ?>
    <div class="photo-grid">
    <?php foreach ($photos as $photo): ?>
        <?php $url = $photo['thumbnail_url'] ?? $photo['image_url'] ?? null; ?>
        <article class="plant-card">
            <?php if (is_string($url) && $url !== ''): ?><img src="<?= escapeHtml($url) ?>" alt="Uploaded plant photo" class="plant-image" loading="lazy"><?php endif; ?>
            <div class="plant-content">
                <p class="metadata"><?= escapeHtml(friendlyDate((string) ($photo['created_at'] ?? ''))) ?> <span aria-hidden="true">·</span> <?= (int) ($photo['width'] ?? 0) ?> × <?= (int) ($photo['height'] ?? 0) ?> px</p>
                <div class="classification-result" data-photo-id="<?= (int) ($photo['photo_id'] ?? 0) ?>" data-status="<?= escapeHtml((string) ($photo['classification_status'] ?? 'not_classified')) ?>" aria-live="polite" aria-atomic="true">
                    <?php require __DIR__ . '/photo_result.php'; ?>
                </div>
                <form class="card-delete" method="post" onsubmit="return confirm('Permanently delete this image? This cannot be undone.');">
                    <input type="hidden" name="action" value="delete_photo">
                    <input type="hidden" name="photo_id" value="<?= (int) ($photo['photo_id'] ?? 0) ?>">
                    <button class="text-button danger" type="submit">Delete photo</button>
                </form>
            </div>
        </article>
    <?php endforeach; ?>
    </div>
<?php endif; ?>
<?php if ($nextCursor !== null): ?><div class="pagination"><a class="button secondary" href="photos.php?cursor=<?= rawurlencode($nextCursor) ?>">Next page</a></div><?php endif; ?>
