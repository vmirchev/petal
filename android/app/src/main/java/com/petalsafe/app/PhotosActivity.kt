package com.petalsafe.app

import android.content.Context
import android.media.ExifInterface
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Matrix
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.Saver
import androidx.compose.runtime.saveable.listSaver
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import com.petalsafe.app.data.AccountPhoto
import com.petalsafe.app.data.ApiException
import com.petalsafe.app.data.FlowerRepository
import com.petalsafe.app.data.withConnection
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.UUID
import kotlin.math.max

data class LocalPhoto(val id: Long, val path: String, val createdAt: Long)

object PhotoStore {
    private const val STORE_PREFS = "ml_flower_photos"
    private const val STORE_KEY = "photos"

    fun importUri(context: Context, uri: Uri): File {
        val directory = File(context.filesDir, "photos").apply { mkdirs() }
        val extension = when (context.contentResolver.getType(uri)) {
            "image/jpeg" -> "jpg"
            "image/png" -> "png"
            "image/webp" -> "webp"
            else -> error("Choose a JPEG, PNG, or WebP image.")
        }
        val file = File(directory, "pending-${UUID.randomUUID()}.$extension")
        context.contentResolver.openInputStream(uri)?.use { input -> file.outputStream().use { input.copyTo(it) } }
            ?: error("Unable to read selected image.")
        return file
    }

    fun cameraFile(context: Context): File {
        val directory = File(context.filesDir, "photos").apply { mkdirs() }
        return File(directory, "pending-${UUID.randomUUID()}.jpg")
    }

    fun add(context: Context, photo: LocalPhoto) {
        val items = all(context).filterNot { it.id == photo.id }.toMutableList().apply { add(0, photo) }
        val json = JSONArray()
        items.forEach { json.put(JSONObject().put("id", it.id).put("path", it.path).put("createdAt", it.createdAt)) }
        context.getSharedPreferences(STORE_PREFS, Context.MODE_PRIVATE).edit().putString(STORE_KEY, json.toString()).apply()
    }

    /** Removes the app's stored copy and its saved record. */
    fun remove(context: Context, photoId: Long): Boolean = runCatching {
        val items = all(context)
        val local = items.firstOrNull { it.id == photoId }
        if (local != null) {
            val managedDirectory = File(context.filesDir, "photos").canonicalFile
            val file = File(local.path).canonicalFile
            if (file.parentFile != managedDirectory || (file.exists() && !file.delete())) return@runCatching false
        }
        val json = JSONArray()
        items.filterNot { it.id == photoId }.forEach {
            json.put(JSONObject().put("id", it.id).put("path", it.path).put("createdAt", it.createdAt))
        }
        context.getSharedPreferences(STORE_PREFS, Context.MODE_PRIVATE)
            .edit().putString(STORE_KEY, json.toString()).commit()
    }.getOrDefault(false)

    fun all(context: Context): List<LocalPhoto> = runCatching {
        val value = context.getSharedPreferences(STORE_PREFS, Context.MODE_PRIVATE).getString(STORE_KEY, "[]") ?: "[]"
        val json = JSONArray(value)
        buildList {
            for (index in 0 until json.length()) {
                val item = json.getJSONObject(index)
                val path = item.getString("path")
                if (File(path).exists()) add(LocalPhoto(item.getLong("id"), path, item.getLong("createdAt")))
            }
        }
    }.getOrDefault(emptyList())
}

internal class UploadUiState(
    selected: String? = null,
    pendingCamera: String? = null,
    key: String = UUID.randomUUID().toString(),
    notice: String? = null,
    interrupted: Boolean = false,
) {
    var selectedPath by mutableStateOf(selected)
    var pendingCameraPath by mutableStateOf(pendingCamera)
    var uploadIdempotencyKey by mutableStateOf(key)
    var message by mutableStateOf<String?>(if (interrupted && selected != null) "Upload interrupted. Tap Upload photo to check or retry with the same photo." else null)
    var uploadedNotice by mutableStateOf(notice)
    var uploading by mutableStateOf(false)
    var uploadJob by mutableStateOf<Job?>(null)

    fun clearForNewAccount() {
        uploadJob?.cancel()
        selectedPath?.let(::File)?.delete()
        pendingCameraPath?.let(::File)?.delete()
        selectedPath = null
        pendingCameraPath = null
        message = null
        uploadedNotice = null
        uploading = false
        uploadJob = null
        uploadIdempotencyKey = UUID.randomUUID().toString()
    }

    companion object {
        val Saver: Saver<UploadUiState, Any> = listSaver(
            save = { listOf(it.selectedPath.orEmpty(), it.pendingCameraPath.orEmpty(), it.uploadIdempotencyKey, it.uploadedNotice.orEmpty(), it.uploading.toString()) },
            restore = { UploadUiState(it[0].ifEmpty { null }, it[1].ifEmpty { null }, it[2], it[3].ifEmpty { null }, it[4].toBoolean()) },
        )
    }
}

@Composable
internal fun UploadScreen(context: Context, repository: FlowerRepository, token: String, state: UploadUiState, scope: CoroutineScope, onSessionExpired: () -> Unit, onShowPlants: () -> Unit) {
    val selected = state.selectedPath?.let(::File)
    val galleryLauncher = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        if (uri != null) scope.launch {
            try {
                val file = withContext(Dispatchers.IO) { PhotoStore.importUri(context, uri) }
                state.selectedPath = file.absolutePath
                state.uploadIdempotencyKey = UUID.randomUUID().toString()
                state.message = null
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                state.message = error.message ?: "Could not read that image."
            }
        }
    }
    val cameraLauncher = rememberLauncherForActivityResult(ActivityResultContracts.TakePicture()) { saved ->
        if (saved) {
            state.selectedPath = state.pendingCameraPath
            state.uploadIdempotencyKey = UUID.randomUUID().toString()
            state.message = null
        } else { state.pendingCameraPath?.let(::File)?.delete() }
        state.pendingCameraPath = null
    }
    var preview by remember(selected?.absolutePath) { mutableStateOf<Bitmap?>(null) }
    LaunchedEffect(selected?.absolutePath) {
        preview = withContext(Dispatchers.IO) { selected?.let(::loadOrientedPreview) }
    }
    AppSurface {
        Column(Modifier.fillMaxWidth().verticalScroll(androidx.compose.foundation.rememberScrollState()).padding(vertical = 24.dp), horizontalAlignment = Alignment.Start) {
            Text("Identify a plant", style = MaterialTheme.typography.headlineMedium)
            Spacer(Modifier.height(8.dp)); Text("Take a clear photo or choose one from your gallery.", color = MaterialTheme.colorScheme.onSurfaceVariant)
            Spacer(Modifier.height(24.dp))
            if (preview != null) Image(bitmap = preview!!.asImageBitmap(), contentDescription = "Selected flower", contentScale = ContentScale.Fit, modifier = Modifier.fillMaxWidth().height(190.dp).background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(20.dp)))
            else Box(Modifier.fillMaxWidth().height(190.dp).background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(20.dp)), contentAlignment = Alignment.Center) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    Icon(androidx.compose.ui.res.painterResource(R.drawable.ic_camera), contentDescription = null, modifier = Modifier.size(32.dp), tint = MaterialTheme.colorScheme.primary)
                    Spacer(Modifier.height(8.dp))
                    Text("Your photo will appear here", color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
            Spacer(Modifier.height(16.dp))
            val stackChoices = LocalDensity.current.fontScale >= 1.3f || LocalConfiguration.current.screenWidthDp < 360
            val takePhoto = {
                    val file = PhotoStore.cameraFile(context); state.pendingCameraPath = file.absolutePath
                    cameraLauncher.launch(FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", file))
            }
            if (stackChoices) Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(enabled = !state.uploading, onClick = { galleryLauncher.launch("image/*") }, modifier = Modifier.fillMaxWidth()) { Text("Choose from gallery") }
                OutlinedButton(enabled = !state.uploading, onClick = takePhoto, modifier = Modifier.fillMaxWidth()) { Text("Take a photo") }
            } else Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                OutlinedButton(enabled = !state.uploading, onClick = { galleryLauncher.launch("image/*") }, modifier = Modifier.weight(1f)) { Text("Gallery") }
                OutlinedButton(enabled = !state.uploading, onClick = takePhoto, modifier = Modifier.weight(1f)) { Text("Camera") }
            }
            state.message?.let { Text(it, Modifier.fillMaxWidth().padding(top = 12.dp), color = MaterialTheme.colorScheme.error, textAlign = TextAlign.Center) }
            Spacer(Modifier.height(24.dp)); PrimaryButton("Upload photo", state.uploading) {
                val file = selected
                if (file == null) state.message = "Choose or take a photo first."
                else {
                    state.uploading = true
                    state.uploadJob = scope.launch {
                        try {
                        repository.uploadPhotoWithRetry(file, token, state.uploadIdempotencyKey).onSuccess { uploaded ->
                            PhotoStore.add(context, LocalPhoto(uploaded.id, file.absolutePath, System.currentTimeMillis()))
                            state.uploadedNotice = "Photo uploaded. Identification is starting."
                            state.message = null
                            state.selectedPath = null
                            state.uploadIdempotencyKey = UUID.randomUUID().toString()
                            onShowPlants()
                        }.onFailure {
                            if (it is ApiException && it.statusCode == 401) onSessionExpired() else state.message = it.message ?: "Could not upload photo."
                        }
                        } finally {
                            state.uploading = false
                            state.uploadJob = null
                        }
                    }
                }
            }
            if (state.uploading) TextButton(onClick = {
                state.uploadJob?.cancel()
                state.message = "Upload canceled. You can retry with the same photo."
            }) { Text("Cancel upload") }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun PlantsScreen(token: String, deviceId: String, supportedClasses: List<String>, onSessionExpired: () -> Unit, onIdentify: () -> Unit, uploadNotice: String?, onDismissUploadNotice: () -> Unit) {
            val context = LocalContext.current
            var photos by remember { mutableStateOf<List<AccountPhoto>>(emptyList()) }
            var loading by remember { mutableStateOf(true) }
            var nextCursor by remember { mutableStateOf<String?>(null) }
            var loadingMore by remember { mutableStateOf(false) }
            var loadMoreError by remember { mutableStateOf<String?>(null) }
            var error by remember { mutableStateOf<String?>(null) }
            var photoPendingConfirmation by remember { mutableStateOf<AccountPhoto?>(null) }
            var deletingPhotoId by remember { mutableStateOf<Long?>(null) }
            var deleteError by remember { mutableStateOf<String?>(null) }
            var retryingPhotoId by remember { mutableStateOf<Long?>(null) }
            var retryError by remember { mutableStateOf<String?>(null) }
            var retryErrorPhotoId by remember { mutableStateOf<Long?>(null) }
            var refreshError by remember { mutableStateOf<String?>(null) }
            var refreshing by remember { mutableStateOf(false) }
            var refreshAttempt by remember { mutableIntStateOf(0) }
            var showSupportedClasses by remember { mutableStateOf(false) }
            var showMoreMenu by remember { mutableStateOf(false) }
            val scope = rememberCoroutineScope()
            val repository = remember(deviceId) { FlowerRepository(deviceId) }
            LaunchedEffect(token, deviceId, refreshAttempt) {
                if (token.isBlank() || deviceId.isBlank()) {
                    error = "Your session has expired. Please sign in again."
                } else {
                    repository.listPhotos(token).onSuccess { page ->
                        photos = page.photos
                        nextCursor = page.nextCursor
                        error = null
                        refreshError = null
                    }
                        .onFailure {
                            if (it is ApiException && it.statusCode == 401) onSessionExpired()
                            else error = it.message ?: "Could not load your images."
                        }
                }
                loading = false
                refreshing = false
            }
            val pendingIds = photos.filter { it.classification.status in listOf("queued", "processing") }.map { it.id }
            LaunchedEffect(token, deviceId, pendingIds) {
                if (token.isBlank()) return@LaunchedEffect
                while (pendingIds.isNotEmpty()) {
                    delay(5_000)
                    for (photoId in pendingIds) {
                        repository.classification(photoId, token).onSuccess { classification ->
                            photos = photos.map { if (it.id == photoId) it.copy(classification = classification) else it }
                            refreshError = null
                        }.onFailure {
                            if (it is ApiException && it.statusCode == 404) {
                                photos = photos.filterNot { photo -> photo.id == photoId }
                            } else {
                                refreshError = it.message ?: "Could not refresh classification."
                            }
                        }
                    }
                }
            }
            Scaffold(contentWindowInsets = WindowInsets(0, 0, 0, 0), topBar = { TopAppBar(title = { Text("My plants") }, actions = {
                TextButton(enabled = !refreshing && !token.isBlank(), onClick = {
                    refreshing = true
                    refreshAttempt++
                }) { Text(if (refreshing) "…" else "Refresh") }
                Box {
                    IconButton(onClick = { showMoreMenu = true }) {
                        Icon(androidx.compose.ui.res.painterResource(R.drawable.ic_more), contentDescription = "More options")
                    }
                    DropdownMenu(expanded = showMoreMenu, onDismissRequest = { showMoreMenu = false }) {
                        DropdownMenuItem(text = { Text("Known plants") }, onClick = { showMoreMenu = false; showSupportedClasses = true })
                    }
                }
            }) }) { padding ->
                if (loading) Box(Modifier.fillMaxSize().padding(padding), contentAlignment = Alignment.Center) { CircularProgressIndicator() }
                else if (error != null) Box(Modifier.fillMaxSize().padding(padding).padding(24.dp), contentAlignment = Alignment.Center) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Text(error!!, textAlign = TextAlign.Center, color = MaterialTheme.colorScheme.error)
                        Spacer(Modifier.height(12.dp))
                        OutlinedButton(enabled = !refreshing, onClick = { refreshing = true; refreshAttempt++ }) { Text("Try again") }
                    }
                }
                else if (photos.isEmpty()) Box(Modifier.fillMaxSize().padding(padding).padding(24.dp), contentAlignment = Alignment.Center) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        uploadNotice?.let { UploadNotice(it, onDismissUploadNotice); Spacer(Modifier.height(24.dp)) }
                        FlowerMark()
                        Spacer(Modifier.height(24.dp))
                        Text("Your plant collection starts here", style = MaterialTheme.typography.titleLarge, textAlign = TextAlign.Center)
                        Spacer(Modifier.height(8.dp))
                        Text("Take a photo or choose one from your gallery to identify a plant and see its cat safety information.", color = MaterialTheme.colorScheme.onSurfaceVariant, textAlign = TextAlign.Center)
                        Spacer(Modifier.height(24.dp))
                        PrimaryButton("Identify a plant", false, onIdentify)
                    }
                }
                else LazyColumn(
                    Modifier.fillMaxSize().padding(padding).padding(horizontal = 16.dp),
                    contentPadding = PaddingValues(vertical = 16.dp),
                    verticalArrangement = Arrangement.spacedBy(14.dp),
                ) {
                    if (uploadNotice != null) item { UploadNotice(uploadNotice, onDismissUploadNotice) }
                    if (refreshError != null) item { Text(refreshError!!, color = MaterialTheme.colorScheme.error) }
                    items(photos, key = { it.id }) { photo ->
                        PhotoCard(
                            photo = photo,
                            deleting = deletingPhotoId == photo.id,
                            retrying = retryingPhotoId == photo.id,
                            retryError = if (retryErrorPhotoId == photo.id) retryError else null,
                            onRetryImage = { refreshing = true; refreshAttempt++ },
                            onRetry = {
                                retryingPhotoId = photo.id
                                retryErrorPhotoId = photo.id
                                retryError = null
                                scope.launch {
                                    repository.retryClassification(photo.id, token).onSuccess {
                                        photos = photos.map { if (it.id == photo.id) it.copy(classification = it.classification.copy(status = "queued")) else it }
                                    }.onFailure { retryError = it.message ?: "Could not retry classification." }
                                    retryingPhotoId = null
                                }
                            },
                            onDelete = { deleteError = null; photoPendingConfirmation = photo },
                        )
                    }
                    if (nextCursor != null || loadMoreError != null) {
                        item {
                            Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.fillMaxWidth()) {
                                loadMoreError?.let { Text(it, color = MaterialTheme.colorScheme.error, textAlign = TextAlign.Center) }
                                TextButton(
                                    enabled = !loadingMore && nextCursor != null,
                                    onClick = {
                                        nextCursor?.let { cursor ->
                                            loadingMore = true
                                            loadMoreError = null
                                            scope.launch {
                                                repository.listPhotos(token, cursor).onSuccess { page ->
                                                    photos = photos + page.photos
                                                    nextCursor = page.nextCursor
                                                }.onFailure {
                                                    loadMoreError = it.message ?: "Could not load more images."
                                                }
                                                loadingMore = false
                                            }
                                        }
                                    },
                                ) { Text(if (loadingMore) "Loading…" else "Load more") }
                            }
                        }
                    }
                }
            }
            photoPendingConfirmation?.let { photo ->
                AlertDialog(
                    onDismissRequest = { if (deletingPhotoId == null) photoPendingConfirmation = null },
                    title = { Text("Delete image?") },
                    text = {
                        Column {
                            Text("This deletes Image #${photo.id} from your account and this device. It cannot be undone.")
                            deleteError?.let { Text(it, Modifier.padding(top = 12.dp), color = MaterialTheme.colorScheme.error) }
                        }
                    },
                    confirmButton = {
                        TextButton(
                            enabled = deletingPhotoId == null,
                            onClick = {
                                deletingPhotoId = photo.id
                                scope.launch {
                                    val localRemoved = withContext(Dispatchers.IO) { PhotoStore.remove(context, photo.id) }
                                    if (!localRemoved) {
                                        deleteError = "Could not delete the copy on this device. Try again."
                                    } else {
                                        repository.deletePhoto(photo.id, token).onSuccess {
                                            photos = photos.filterNot { it.id == photo.id }
                                            photoPendingConfirmation = null
                                        }.onFailure {
                                            deleteError = "The local copy was deleted, but the account copy could not be deleted. Try again. ${it.message.orEmpty()}"
                                        }
                                    }
                                    deletingPhotoId = null
                                }
                            },
                        ) { Text(if (deletingPhotoId == photo.id) "Deleting…" else "Delete") }
                    },
                    dismissButton = {
                        TextButton(enabled = deletingPhotoId == null, onClick = { photoPendingConfirmation = null }) { Text("Cancel") }
                    },
                )
            }
            if (showSupportedClasses) AlertDialog(
                onDismissRequest = { showSupportedClasses = false },
                title = { Text("Plants we can recognize · ${supportedClasses.size} species") },
                text = { Column {
                    Text("Photos outside these classes may be marked as not recognized.")
                    Spacer(Modifier.height(12.dp))
                    LazyColumn(Modifier.heightIn(max = 360.dp)) {
                        items(supportedClasses) { name -> Text(name.replaceFirstChar { it.uppercase() }, Modifier.padding(vertical = 3.dp)) }
                    }
                } },
                confirmButton = { TextButton(onClick = { showSupportedClasses = false }) { Text("Done") } },
            )
}

@Composable
private fun UploadNotice(message: String, onDismiss: () -> Unit) {
    Surface(color = MaterialTheme.colorScheme.primaryContainer, shape = RoundedCornerShape(12.dp)) {
        Row(Modifier.fillMaxWidth().padding(start = 16.dp, top = 8.dp, bottom = 8.dp, end = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(message, Modifier.weight(1f), color = MaterialTheme.colorScheme.onPrimaryContainer, style = MaterialTheme.typography.bodyMedium)
            TextButton(onClick = onDismiss) { Text("Dismiss") }
        }
    }
}

@Composable
private fun SafetyFinding(title: String, message: String, tone: SafetyTone) {
    val background = when (tone) {
        SafetyTone.RISK -> MaterialTheme.colorScheme.errorContainer
        SafetyTone.UNKNOWN -> MaterialTheme.colorScheme.surfaceVariant
        SafetyTone.LISTED_NON_TOXIC -> MaterialTheme.colorScheme.primaryContainer
    }
    val foreground = when (tone) {
        SafetyTone.RISK -> MaterialTheme.colorScheme.onErrorContainer
        SafetyTone.UNKNOWN -> MaterialTheme.colorScheme.onSurfaceVariant
        SafetyTone.LISTED_NON_TOXIC -> MaterialTheme.colorScheme.onPrimaryContainer
    }
    Surface(color = background, shape = RoundedCornerShape(12.dp)) {
        Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(title, style = MaterialTheme.typography.titleMedium, color = foreground)
            Text(message, style = MaterialTheme.typography.bodyMedium, color = foreground)
        }
    }
}

private enum class SafetyTone { RISK, UNKNOWN, LISTED_NON_TOXIC }

@Composable
private fun PhotoCard(photo: AccountPhoto, deleting: Boolean, retrying: Boolean, retryError: String?, onRetryImage: () -> Unit, onRetry: () -> Unit, onDelete: () -> Unit) {
    val uriHandler = LocalUriHandler.current
    val displayUrl = photo.thumbnailUrl ?: photo.imageUrl
    val title = when (photo.classification.status) {
        "queued" -> "Identification pending"
        "processing" -> "Identifying plant"
        "completed" -> if (photo.classification.recognitionStatus == "unknown") "Plant not recognized"
            else photo.classification.predictions.firstOrNull()?.className?.trim()
                ?.takeIf { it.isNotEmpty() }
                ?.split(' ')?.joinToString(" ") { word -> word.replaceFirstChar { it.titlecase() } }
                ?: "Your plant"
        "failed" -> "Classification failed"
        "upload_failed" -> "Image upload failed"
        else -> "Your plant"
    }
    var bitmap by remember(displayUrl) { mutableStateOf<Bitmap?>(null) }
    var imageFailed by remember(displayUrl) { mutableStateOf(false) }
    var imageAttempt by remember(displayUrl) { mutableIntStateOf(0) }
    var showDetails by remember(photo.id) { mutableStateOf(false) }
    LaunchedEffect(displayUrl, imageAttempt) {
        imageFailed = false
        bitmap = loadThumbnail(displayUrl)
        imageFailed = bitmap == null
    }
    val thumbnail = bitmap
    Card(Modifier.fillMaxWidth(), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceContainer), shape = RoundedCornerShape(20.dp)) {
        Column(Modifier.padding(16.dp)) {
            if (thumbnail != null) Image(thumbnail.asImageBitmap(), "Uploaded image", contentScale = ContentScale.Crop, modifier = Modifier.fillMaxWidth().height(180.dp).background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(12.dp)))
            else Box(Modifier.fillMaxWidth().height(180.dp).background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(12.dp)), contentAlignment = Alignment.Center) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(if (imageFailed) "Couldn’t load image. Check your connection." else "Loading image…", style = MaterialTheme.typography.labelSmall, textAlign = TextAlign.Center)
                    if (imageFailed) TextButton(onClick = { imageAttempt++; onRetryImage() }) { Text("Retry image") }
                }
            }
            Spacer(Modifier.height(12.dp))
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(title, style = MaterialTheme.typography.titleLarge)
                Text("${photo.width} × ${photo.height} image", color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodySmall)
                when (photo.classification.status) {
                    "queued" -> Text("Your photo is waiting for identification.", style = MaterialTheme.typography.bodySmall)
                    "processing" -> Text("Your photo is being identified.", style = MaterialTheme.typography.bodySmall)
                    "completed" -> {
                        if (photo.classification.recognitionStatus == "unknown") {
                            SafetyFinding("Cat safety unknown", "This photo could not be matched to a supported plant. Try a clearer photo before relying on this result.", SafetyTone.UNKNOWN)
                        } else {
                            val toxicity = photo.classification.catToxicity
                            val findingTitle = when (toxicity?.finding) {
                                "known_risk" -> "Known risk to cats"
                                "reported_non_toxic" -> "Listed as non-toxic to cats"
                                else -> "Cat safety unknown"
                            }
                            val findingMessage = when (toxicity?.finding) {
                                "known_risk" -> "If your cat may have eaten this plant, contact a veterinarian or pet poison control promptly."
                                "reported_non_toxic" -> "This listing does not guarantee that eating the plant is harmless."
                                else -> "Cat-toxicity risk is not established for this identification."
                            }
                            val tone = when {
                                toxicity?.finding == "known_risk" -> SafetyTone.RISK
                                toxicity?.finding == "reported_non_toxic" && photo.classification.recognitionStatus != "not_evaluated" -> SafetyTone.LISTED_NON_TOXIC
                                else -> SafetyTone.UNKNOWN
                            }
                            SafetyFinding(findingTitle, findingMessage, tone)
                            if (photo.classification.recognitionStatus == "not_evaluated") {
                                Text("Unknown-plant screening was not performed. Verify the plant before relying on this safety result.", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                            Text("Image identification can be wrong. Check the plant before acting on this result.", style = MaterialTheme.typography.bodySmall)
                            toxicity?.let {
                                toxicity.evidence.forEach { source ->
                                    if (source.url.startsWith("https://")) {
                                        Text("${source.summary} Source", modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable { uriHandler.openUri(source.url) }.padding(vertical = 12.dp), style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.primary)
                                    }
                                }
                            }
                        }
                        TextButton(onClick = { showDetails = !showDetails }) { Text(if (showDetails) "Hide identification details" else "Identification details") }
                        if (showDetails) {
                            photo.classification.predictions.forEach { prediction ->
                                Text("${prediction.className}: ${"%.1f".format(java.util.Locale.US, (prediction.confidence * 100).coerceIn(0.0, 100.0))}%", style = MaterialTheme.typography.bodySmall)
                            }
                            val score = photo.classification.energyScore
                            val threshold = photo.classification.energyThreshold
                            if (score != null && threshold != null) {
                                Text("Energy score: ${"%.6f".format(java.util.Locale.US, score)}", style = MaterialTheme.typography.labelSmall)
                                Text("Cutoff: ${"%.6f".format(java.util.Locale.US, threshold)}", style = MaterialTheme.typography.labelSmall)
                                Text("Margin: ${"%+.6f".format(java.util.Locale.US, score - threshold)}. A score below the cutoff is treated as unknown.", style = MaterialTheme.typography.labelSmall)
                            }
                            photo.classification.model?.let { Text("Model: $it", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                        }
                    }
                    "failed" -> {
                        Text("Classification failed.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
                        TextButton(enabled = !retrying, onClick = onRetry) { Text(if (retrying) "Retrying…" else "Retry classification") }
                        retryError?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error) }
                    }
                    "upload_failed" -> Text("Upload failed.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
                    else -> Text("Not classified", style = MaterialTheme.typography.bodySmall)
                }
            }
            TextButton(
                enabled = !deleting,
                onClick = onDelete,
                colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error),
            ) { Text(if (deleting) "Deleting…" else "Delete") }
        }
    }
}

private fun loadOrientedPreview(file: File): Bitmap? = runCatching {
    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeFile(file.absolutePath, bounds)
    var sampleSize = 1
    while (max(bounds.outWidth, bounds.outHeight) / sampleSize > 1600) sampleSize *= 2
    val bitmap = BitmapFactory.decodeFile(file.absolutePath, BitmapFactory.Options().apply { inSampleSize = sampleSize })
        ?: return@runCatching null
    val orientation = runCatching {
        ExifInterface(file.absolutePath).getAttributeInt(
            ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL,
        )
    }.getOrDefault(ExifInterface.ORIENTATION_NORMAL)
    val matrix = Matrix().apply {
        when (orientation) {
            ExifInterface.ORIENTATION_FLIP_HORIZONTAL -> postScale(-1f, 1f)
            ExifInterface.ORIENTATION_ROTATE_180 -> postRotate(180f)
            ExifInterface.ORIENTATION_FLIP_VERTICAL -> postScale(1f, -1f)
            ExifInterface.ORIENTATION_TRANSPOSE -> { postRotate(90f); postScale(-1f, 1f) }
            ExifInterface.ORIENTATION_ROTATE_90 -> postRotate(90f)
            ExifInterface.ORIENTATION_TRANSVERSE -> { postRotate(90f); postScale(1f, -1f) }
            ExifInterface.ORIENTATION_ROTATE_270 -> postRotate(270f)
        }
    }
    if (matrix.isIdentity) bitmap else Bitmap.createBitmap(bitmap, 0, 0, bitmap.width, bitmap.height, matrix, true)
}.getOrNull()

private suspend fun loadThumbnail(url: String): Bitmap? = withContext(Dispatchers.IO) {
    try {
        withConnection(url) { connection ->
            connection.connectTimeout = 10_000
            connection.readTimeout = 20_000
            if (connection.responseCode !in 200..299) error("Image download failed.")
            val bytes = connection.inputStream.use { it.readBytes() }
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
            var sampleSize = 1
            while (max(bounds.outWidth, bounds.outHeight) / sampleSize > 640) sampleSize *= 2
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size, BitmapFactory.Options().apply { inSampleSize = sampleSize })
        }
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (_: Exception) {
        null
    }
}
