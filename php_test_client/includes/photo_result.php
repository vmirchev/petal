<?php
$classificationStatus = (string) ($photo['classification_status'] ?? 'not_classified');
$recognitionStatus = (string) ($photo['recognition_status'] ?? '');
$predictions = is_array($photo['predictions'] ?? null) ? $photo['predictions'] : [];
$catToxicity = is_array($photo['cat_toxicity'] ?? null) ? $photo['cat_toxicity'] : null;
$finding = (string) ($catToxicity['finding'] ?? 'unknown');
$energyScore = is_numeric($photo['energy_score'] ?? null) ? (float) $photo['energy_score'] : null;
$energyThreshold = is_numeric($photo['energy_threshold'] ?? null) ? (float) $photo['energy_threshold'] : null;
$model = $photo['classification_model'] ?? null;
?>
<?php if ($classificationStatus === 'queued'): ?>
    <span class="status-chip pending">In the queue</span><h3>Identification pending</h3>
    <p>We’ll update this photo when its result is ready.</p>
<?php elseif ($classificationStatus === 'processing'): ?>
    <span class="status-chip pending">In progress</span><h3>Identifying this plant</h3>
    <p>The result will update automatically.</p>
<?php elseif ($classificationStatus === 'completed'): ?>
    <?php if ($recognitionStatus === 'unknown'): ?>
        <span class="status-chip unknown">Not recognized</span><h3>Plant not recognized</h3>
        <div class="safety-result unknown"><strong>Cat safety unknown</strong><p>We couldn’t match this photo to a supported plant. Try a clearer photo before relying on this result.</p></div>
    <?php else: ?>
        <span class="status-chip ready">Identification ready</span>
        <h3 class="plant-name"><?= escapeHtml(ucwords((string) ($predictions[0]['class_name'] ?? 'Your plant'))) ?></h3>
        <?php if ($finding === 'known_risk'): ?>
            <div class="safety-result risk"><strong>Known risk to cats</strong><p>If your cat may have eaten this plant, contact a veterinarian or pet poison control promptly.</p></div>
        <?php elseif ($finding === 'reported_non_toxic'): ?>
            <div class="safety-result <?= $recognitionStatus === 'not_evaluated' ? 'unknown' : 'listed' ?>"><strong>Listed as non-toxic to cats</strong><p>This listing does not guarantee that eating the plant is harmless.</p></div>
        <?php else: ?>
            <div class="safety-result unknown"><strong>Cat safety unknown</strong><p>Cat-toxicity risk is not established for this identification.</p></div>
        <?php endif; ?>
        <?php if ($recognitionStatus === 'not_evaluated'): ?><p class="result-caveat">Unknown-plant screening was not performed. Verify the plant before relying on this safety result.</p><?php endif; ?>
        <p class="result-caveat">Image identification can be wrong. Check the plant before acting on this result.</p>
        <?php
            $evidence = is_array($catToxicity['evidence'] ?? null) ? $catToxicity['evidence'] : [];
            $validEvidence = array_values(array_filter($evidence, static fn ($source): bool =>
                is_array($source) && filter_var($source['url'] ?? null, FILTER_VALIDATE_URL)
                && str_starts_with((string) $source['url'], 'https://')));
        ?>
        <?php if ($validEvidence !== []): ?><div class="source-list"><p>Sources</p>
            <?php foreach ($validEvidence as $source): ?>
                <?php $summary = trim((string) ($source['summary'] ?? '')); ?>
                <a href="<?= escapeHtml((string) $source['url']) ?>" target="_blank" rel="noopener noreferrer"><?= escapeHtml($summary !== '' ? $summary : 'View source') ?></a>
            <?php endforeach; ?></div><?php endif; ?>
    <?php endif; ?>
    <details class="technical"><summary>Identification details</summary>
        <?php if ($predictions !== []): ?><ol>
            <?php foreach ($predictions as $prediction): ?>
                <?php if (is_array($prediction)): ?><li><?= escapeHtml((string) ($prediction['class_name'] ?? 'Unknown plant')) ?><?php if (is_numeric($prediction['confidence'] ?? null)): ?> — <?= number_format(max(0, min(100, (float) $prediction['confidence'] * 100)), 1) ?>%<?php endif; ?></li><?php endif; ?>
            <?php endforeach; ?>
        </ol><?php endif; ?>
        <?php if ($energyScore !== null && $energyThreshold !== null && is_finite($energyScore) && is_finite($energyThreshold)): ?>
            <p>Score <?= number_format($energyScore, 6, '.', '') ?>; cutoff <?= number_format($energyThreshold, 6, '.', '') ?>; margin <?= sprintf('%+.6f', $energyScore - $energyThreshold) ?>. A score below the cutoff is treated as unknown.</p>
        <?php endif; ?>
        <?php if (is_string($model) && $model !== ''): ?><p>Model: <?= escapeHtml($model) ?></p><?php endif; ?>
    </details>
<?php elseif ($classificationStatus === 'failed'): ?>
    <span class="status-chip unknown">Needs another try</span><h3>Identification failed</h3><p>Your photo is still here. Try identifying it again.</p>
    <form method="post"><input type="hidden" name="action" value="retry_classification"><input type="hidden" name="photo_id" value="<?= (int) ($photo['photo_id'] ?? 0) ?>"><button type="submit" class="secondary">Retry identification</button></form>
<?php elseif ($classificationStatus === 'upload_failed'): ?>
    <span class="status-chip unknown">Upload failed</span><h3>Photo unavailable</h3><p>Refresh the page to check its status.</p>
<?php else: ?>
    <span class="status-chip unknown">No result yet</span><h3>Not identified</h3>
<?php endif; ?>
