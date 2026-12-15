<?php
declare(strict_types=1);

// Run locally: php -S 127.0.0.1:8090 -t toxicity
if (!in_array($_SERVER['REMOTE_ADDR'] ?? '', ['127.0.0.1', '::1'], true)) {
    http_response_code(403);
    exit('This editor is available only from the local computer.');
}

session_set_cookie_params(['httponly' => true, 'samesite' => 'Strict']);
session_start();
$_SESSION['toxicity_editor_csrf'] ??= bin2hex(random_bytes(32));

const FINDINGS_FILE = __DIR__ . '/findings.json';
const FINDINGS = ['unknown', 'known_risk', 'reported_non_toxic'];
const RISK_DETAILS = ['known_toxicity_risk', 'high_toxicity_risk', 'irritant_risk', 'oral_irritant_risk'];

function escape(string $value): string
{
    return htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
}

/** @return array<string,mixed> */
function readCatalog(): array
{
    $raw = file_get_contents(FINDINGS_FILE);
    if ($raw === false) {
        throw new RuntimeException('Could not read findings.json.');
    }
    $catalog = json_decode($raw, true, 512, JSON_THROW_ON_ERROR);
    if (!is_array($catalog) || !is_array($catalog['plants'] ?? null)) {
        throw new RuntimeException('findings.json has an unexpected structure.');
    }
    return $catalog;
}

function validDate(string $value): bool
{
    $date = DateTimeImmutable::createFromFormat('!Y-m-d', $value);
    return $date !== false && $date->format('Y-m-d') === $value
        && $value <= gmdate('Y-m-d');
}

function validSourceUrl(string $value): bool
{
    $parts = parse_url($value);
    return filter_var($value, FILTER_VALIDATE_URL) !== false
        && is_array($parts)
        && ($parts['scheme'] ?? '') === 'https'
        && !empty($parts['host'])
        && !isset($parts['user'])
        && !isset($parts['pass']);
}

/** @param array<string,mixed> $catalog */
function plantPosition(array $catalog, int $classIndex): ?int
{
    foreach ($catalog['plants'] as $position => $plant) {
        if (is_array($plant) && ($plant['class_index'] ?? null) === $classIndex) {
            return $position;
        }
    }
    return null;
}

/** @param array<string,mixed> $input */
function savePlant(array $input): int
{
    if (!hash_equals((string) $_SESSION['toxicity_editor_csrf'], (string) ($input['csrf'] ?? ''))) {
        throw new RuntimeException('The form expired. Reload and try again.');
    }
    $classIndex = filter_var($input['class_index'] ?? null, FILTER_VALIDATE_INT);
    if ($classIndex === false || $classIndex === null || $classIndex < 0) {
        throw new RuntimeException('Choose a valid plant.');
    }
    $finding = (string) ($input['toxicity_finding'] ?? '');
    $detail = (string) ($input['evidence_finding'] ?? '');
    $reviewDate = (string) ($input['review_date'] ?? '');
    $sourceTitle = trim((string) ($input['source_title'] ?? ''));
    $sourceUrl = trim((string) ($input['source_url'] ?? ''));
    $summary = trim((string) ($input['summary'] ?? ''));
    if (!in_array($finding, FINDINGS, true) || !validDate($reviewDate)) {
        throw new RuntimeException('Choose a finding and a valid review date no later than today.');
    }
    if ($finding !== 'unknown') {
        if (($finding === 'known_risk' && !in_array($detail, RISK_DETAILS, true))
            || ($finding === 'reported_non_toxic' && $detail !== 'reported_non_toxic')) {
            throw new RuntimeException('Choose a detail that matches the finding.');
        }
        if ($sourceTitle === '' || strlen($sourceTitle) > 160 || !validSourceUrl($sourceUrl)
            || strlen($sourceUrl) > 1000 || $summary === '' || strlen($summary) > 500) {
            throw new RuntimeException('Enter a source name, HTTPS source URL, and short finding summary.');
        }
    }

    $lock = fopen(FINDINGS_FILE . '.lock', 'c');
    if ($lock === false || !flock($lock, LOCK_EX)) {
        throw new RuntimeException('Could not lock findings.json for editing.');
    }
    $tempPath = null;
    try {
        $current = file_get_contents(FINDINGS_FILE);
        if ($current === false) {
            throw new RuntimeException('Could not read findings.json.');
        }
        if (!hash_equals(hash('sha256', $current), (string) ($input['version'] ?? ''))) {
            throw new RuntimeException('The file changed since you opened the form. Reload before saving.');
        }
        $catalog = json_decode($current, true, 512, JSON_THROW_ON_ERROR);
        if (!is_array($catalog) || !is_array($catalog['plants'] ?? null)) {
            throw new RuntimeException('findings.json has an unexpected structure.');
        }
        $position = plantPosition($catalog, $classIndex);
        if ($position === null) {
            throw new RuntimeException('The selected plant is no longer in findings.json.');
        }
        $plant =& $catalog['plants'][$position];
        $plant['toxicity_finding'] = $finding;
        $plant['evidence'] = $finding === 'unknown' ? [] : [[
            'source' => 'manual_review',
            'source_title' => $sourceTitle,
            'url' => $sourceUrl,
            'section' => '',
            'finding' => $detail,
            'summary' => $summary,
        ]];
        $plant['review_date'] = $reviewDate;
        $plant['review_method'] = 'manual_entry';
        $plant['human_review_date'] = $reviewDate;
        unset($plant);

        $encoded = json_encode($catalog, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR) . "\n";
        $tempPath = tempnam(dirname(FINDINGS_FILE), '.findings-');
        if ($tempPath === false || file_put_contents($tempPath, $encoded) !== strlen($encoded)) {
            throw new RuntimeException('Could not write the updated JSON.');
        }
        chmod($tempPath, 0644);
        if (!rename($tempPath, FINDINGS_FILE)) {
            throw new RuntimeException('Could not replace findings.json.');
        }
        $tempPath = null;
        return $classIndex;
    } finally {
        if ($tempPath !== null && is_file($tempPath)) {
            unlink($tempPath);
        }
        flock($lock, LOCK_UN);
        fclose($lock);
    }
}

$error = null;
if (($_SERVER['REQUEST_METHOD'] ?? 'GET') === 'POST') {
    try {
        $savedIndex = savePlant($_POST);
        header('Location: editor.php?plant=' . $savedIndex . '&saved=1', true, 303);
        exit;
    } catch (Throwable $exception) {
        $error = $exception->getMessage();
    }
}

try {
    $catalog = readCatalog();
    $version = hash_file('sha256', FINDINGS_FILE);
    $requestedIndex = filter_var($_POST['class_index'] ?? $_GET['plant'] ?? 0, FILTER_VALIDATE_INT);
    $position = $requestedIndex !== false && $requestedIndex !== null
        ? plantPosition($catalog, $requestedIndex) : null;
    if ($position === null) {
        $position = 0;
    }
    $plant = $catalog['plants'][$position];
    $evidence = is_array($plant['evidence'][0] ?? null) ? $plant['evidence'][0] : [];
} catch (Throwable $exception) {
    http_response_code(500);
    exit(escape($exception->getMessage()));
}

$status = (string) ($_POST['toxicity_finding'] ?? $plant['toxicity_finding'] ?? 'unknown');
$detail = (string) ($_POST['evidence_finding'] ?? $evidence['finding'] ?? 'known_toxicity_risk');
$sourceTitle = (string) ($_POST['source_title'] ?? $evidence['source_title'] ?? $evidence['source'] ?? '');
$sourceUrl = (string) ($_POST['source_url'] ?? $evidence['url'] ?? '');
$summary = (string) ($_POST['summary'] ?? $evidence['summary'] ?? '');
$reviewDate = (string) ($_POST['review_date'] ?? $plant['human_review_date'] ?? gmdate('Y-m-d'));
?>
<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Edit plant toxicity findings</title></head>
<body>
    <h1>Edit plant toxicity findings</h1>
    <p>Local editor for <code>toxicity/findings.json</code>. A source-backed finding is informational; it does not certify that a photographed plant is safe for a cat.</p>
    <?php if (isset($_GET['saved'])): ?><p>Saved. Reloading the extractor will retain this manual entry.</p><?php endif; ?>
    <?php if ($error !== null): ?><p role="alert"><?= escape($error) ?></p><?php endif; ?>
    <form method="get">
        <label>Plant
            <select name="plant">
                <?php foreach ($catalog['plants'] as $item): ?>
                    <option value="<?= (int) $item['class_index'] ?>"<?= $item['class_index'] === $plant['class_index'] ? ' selected' : '' ?>><?= escape((string) $item['class_name']) ?></option>
                <?php endforeach; ?>
            </select>
        </label>
        <button type="submit">Open</button>
    </form>
    <h2><?= escape((string) $plant['class_name']) ?></h2>
    <p>Current finding: <?= escape((string) $plant['toxicity_finding']) ?>. Current review: <?= escape((string) ($plant['review_date'] ?? 'none')) ?> (<?= escape((string) ($plant['review_method'] ?? 'unknown')) ?>).</p>
    <form method="post">
        <input type="hidden" name="csrf" value="<?= escape((string) $_SESSION['toxicity_editor_csrf']) ?>">
        <input type="hidden" name="version" value="<?= escape((string) $version) ?>">
        <input type="hidden" name="class_index" value="<?= (int) $plant['class_index'] ?>">
        <p><label>Finding
            <select name="toxicity_finding">
                <?php foreach (FINDINGS as $option): ?>
                    <option value="<?= escape($option) ?>"<?= $status === $option ? ' selected' : '' ?>><?= escape($option) ?></option>
                <?php endforeach; ?>
            </select>
        </label></p>
        <p><label>Finding detail
            <select name="evidence_finding">
                <?php foreach ([...RISK_DETAILS, 'reported_non_toxic'] as $option): ?>
                    <option value="<?= escape($option) ?>"<?= $detail === $option ? ' selected' : '' ?>><?= escape($option) ?></option>
                <?php endforeach; ?>
            </select>
        </label></p>
        <p><label>Source name <input name="source_title" maxlength="160" value="<?= escape($sourceTitle) ?>"></label></p>
        <p><label>Source URL <input type="url" name="source_url" size="80" maxlength="1000" value="<?= escape($sourceUrl) ?>"></label></p>
        <p><label>Finding summary <textarea name="summary" rows="3" cols="80" maxlength="500"><?= escape($summary) ?></textarea></label></p>
        <p><label>Review date <input type="date" name="review_date" max="<?= gmdate('Y-m-d') ?>" value="<?= escape($reviewDate) ?>" required></label></p>
        <p>Saving replaces this plant’s current evidence with the source above. Selecting <code>unknown</code> clears its evidence.</p>
        <button type="submit">Save finding</button>
    </form>
</body>
</html>
