package com.petalsafe.app.data

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.SocketTimeoutException
import java.net.URL
import java.net.URLConnection
import java.net.URLEncoder
import java.util.UUID
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

internal data class User(val id: Int, val email: String, val name: String?)
internal data class Login(val token: String, val user: User)
internal data class UploadedPhoto(val id: Long, val contentType: String, val width: Int, val height: Int)
internal data class Prediction(val className: String, val confidence: Double)
internal data class ToxicityEvidence(val url: String, val summary: String)
internal data class CatToxicity(val finding: String, val evidence: List<ToxicityEvidence>)
internal data class Classification(val status: String, val model: String?, val recognitionStatus: String?, val predictions: List<Prediction>, val catToxicity: CatToxicity?, val energyScore: Double?, val energyThreshold: Double?)
internal data class AccountPhoto(val id: Long, val imageUrl: String, val thumbnailUrl: String?, val width: Int, val height: Int, val classification: Classification)
internal data class PhotoPage(val photos: List<AccountPhoto>, val nextCursor: String?)
internal data class DeviceSession(val id: Long, val deviceId: String?, val lastUsedAt: String, val isCurrent: Boolean)
internal class ApiException(val statusCode: Int, message: String) : IllegalStateException(message)

private fun usefulNetworkError(error: Exception): Exception = when (error) {
    is SocketTimeoutException -> IOException("The server took too long to respond. Check your connection and try again.", error)
    is IOException -> IOException("Can't reach the server. Check your connection and try again.", error)
    else -> error
}

private suspend fun <T> networkResult(block: suspend () -> T): Result<T> = try {
    Result.success(block())
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (error: Exception) {
    Result.failure(usefulNetworkError(error))
}

internal suspend fun <T> withConnection(url: String, block: (HttpURLConnection) -> T): T =
    suspendCancellableCoroutine { continuation ->
        val connection = try {
            URL(url).openConnection() as HttpURLConnection
        } catch (error: Throwable) {
            continuation.resumeWithException(error)
            return@suspendCancellableCoroutine
        }
        continuation.invokeOnCancellation { connection.disconnect() }
        try {
            if (continuation.isActive) {
                val result = block(connection)
                if (continuation.isActive) continuation.resume(result)
            }
        } catch (error: Throwable) {
            if (continuation.isActive) continuation.resumeWithException(error)
        } finally {
            connection.disconnect()
        }
    }

/** Application-facing API boundary. UI code depends on this rather than HTTP. */
internal class FlowerRepository(deviceId: String) {
    private val client = ApiClient(deviceId)

    suspend fun requestCode(email: String) = client.requestCode(email)
    suspend fun verify(email: String, code: String) = client.verify(email, code)
    suspend fun me(token: String) = client.me(token)
    suspend fun updateName(name: String, token: String) = client.updateName(name, token)
    suspend fun logout(token: String) = client.logout(token)
    suspend fun logoutAll(token: String) = client.logoutAll(token)
    suspend fun listSessions(token: String) = client.listSessions(token)
    suspend fun revokeSession(sessionId: Long, token: String) = client.revokeSession(sessionId, token)
    suspend fun revokeOtherSessions(token: String) = client.revokeOtherSessions(token)
    suspend fun deletePhoto(photoId: Long, token: String) = client.deletePhoto(photoId, token)
    suspend fun listPhotos(token: String, cursor: String? = null) = client.listPhotos(token, cursor)
    suspend fun classification(photoId: Long, token: String) = client.classification(photoId, token)
    suspend fun retryClassification(photoId: Long, token: String) = client.retryClassification(photoId, token)
    suspend fun knownPlants(versionName: String?) = client.knownPlants(versionName)
    suspend fun uploadPhotoWithRetry(file: File, token: String, idempotencyKey: String) =
        client.uploadPhotoWithRetry(file, token, idempotencyKey)
}

/** HTTP transport implementation; keep request construction and JSON parsing out of Compose. */
private class ApiClient(private val deviceId: String) {
    suspend fun requestCode(email: String) = request("POST", "/auth/request-code", JSONObject().put("email", email)).map { }
    suspend fun verify(email: String, code: String) = request("POST", "/auth/verify-code", JSONObject().put("email", email).put("code", code)).map { Login(it.getString("remember_token"), user(it)) }
    suspend fun me(token: String) = request("GET", "/auth/me", token = token).map(::user)
    suspend fun updateName(name: String, token: String) = request("PUT", "/auth/me", JSONObject().put("full_name", name), token).map(::user)
    suspend fun logout(token: String) = request("POST", "/auth/logout", token = token).map { }
    suspend fun logoutAll(token: String) = request("POST", "/auth/logout-all", token = token).map { }
    suspend fun listSessions(token: String) = request("GET", "/auth/sessions", token = token).map { response ->
        val sessions = response.getJSONArray("sessions")
        buildList {
            for (index in 0 until sessions.length()) {
                val item = sessions.getJSONObject(index)
                add(DeviceSession(
                    item.getLong("session_id"),
                    item.optString("device_id").takeIf { it.isNotBlank() && it != "null" },
                    item.getString("last_used_at"),
                    item.getBoolean("is_current"),
                ))
            }
        }
    }
    suspend fun revokeSession(sessionId: Long, token: String) = request("POST", "/auth/sessions/$sessionId/revoke", token = token).map { }
    suspend fun revokeOtherSessions(token: String) = request("POST", "/auth/sessions/revoke-others", token = token).map { }
    suspend fun deletePhoto(photoId: Long, token: String) = request("DELETE", "/photos/$photoId", token = token).map { }
    suspend fun classification(photoId: Long, token: String) = request("GET", "/photos/$photoId/classification", token = token).map(::classificationFromJson)
    suspend fun retryClassification(photoId: Long, token: String) = request("POST", "/photos/$photoId/classification/retry", token = token).map { }
    suspend fun knownPlants(versionName: String?): Result<KnownPlants?> = request("GET", buildString {
        append("/model/classes")
        versionName?.let { append("?version_name=").append(URLEncoder.encode(it, "UTF-8")) }
    }).mapCatching { response ->
        if (response.length() == 0) null else KnownPlants.fromJson(response)
    }

    suspend fun listPhotos(token: String, cursor: String? = null) = request("GET", buildString {
        append("/photos?limit=50")
        cursor?.let { append("&cursor=").append(URLEncoder.encode(it, "UTF-8")) }
    }, token = token).map { response ->
        val photos = response.getJSONArray("photos")
        val items = buildList {
            for (index in 0 until photos.length()) {
                val photo = photos.getJSONObject(index)
                add(AccountPhoto(
                    photo.getLong("photo_id"),
                    photo.getString("image_url"),
                    photo.optString("thumbnail_url").takeIf { it.isNotBlank() && it != "null" },
                    photo.getInt("width"),
                    photo.getInt("height"),
                    classificationFromJson(photo),
                ))
            }
        }
        PhotoPage(items, response.optString("next_cursor").takeIf { it.isNotBlank() && it != "null" })
    }

    /** Retries only failures that may have occurred after the server received the upload. */
    suspend fun uploadPhotoWithRetry(file: File, token: String, idempotencyKey: String): Result<UploadedPhoto> {
        var result = uploadPhoto(file, token, idempotencyKey)
        for (delayMillis in listOf(0L, 3_000L, 6_000L)) {
            val failure = result.exceptionOrNull() ?: return result
            if (!isRetryableUploadFailure(failure)) return result
            if (delayMillis > 0) delay(delayMillis)
            result = uploadPhoto(file, token, idempotencyKey)
        }
        return result
    }

    private suspend fun uploadPhoto(file: File, token: String, idempotencyKey: String): Result<UploadedPhoto> = withContext(Dispatchers.IO) { networkResult {
        if (!file.isFile || !file.canRead()) {
            throw IllegalStateException("Selected image is no longer available. Choose it again.")
        }
        val boundary = "MLFlower-${UUID.randomUUID()}"
        val requestContext = currentCoroutineContext()
        withConnection(ApiConfig.BASE_URL + "/photos") { connection ->
        connection.apply {
            requestMethod = "POST"; connectTimeout = 15_000; readTimeout = 30_000; doOutput = true
            setRequestProperty("Accept", "application/json"); setRequestProperty("Authorization", "Bearer $token")
            setRequestProperty("X-Device-Id", deviceId); setRequestProperty("Idempotency-Key", idempotencyKey); setRequestProperty("Content-Type", "multipart/form-data; boundary=$boundary")
        }
        connection.outputStream.buffered().use { output ->
            val contentType = URLConnection.guessContentTypeFromName(file.name) ?: "application/octet-stream"
            output.write("--$boundary\r\nContent-Disposition: form-data; name=\"file\"; filename=\"${file.name}\"\r\nContent-Type: $contentType\r\n\r\n".toByteArray())
            file.inputStream().use { input ->
                val buffer = ByteArray(64 * 1024)
                while (true) {
                    requestContext.ensureActive()
                    val count = input.read(buffer)
                    if (count < 0) break
                    output.write(buffer, 0, count)
                }
            }
            output.write("\r\n--$boundary--\r\n".toByteArray())
        }
        val status = connection.responseCode
        val text = (if (status in 200..299) connection.inputStream else connection.errorStream)?.bufferedReader()?.use { it.readText() }.orEmpty()
        if (status !in 200..299) {
            val detail = runCatching { JSONObject(text).getString("detail") }.getOrDefault("Image upload failed. Please try again.")
            throw ApiException(status, detail)
        }
        val json = JSONObject(text)
        UploadedPhoto(json.getLong("photo_id"), json.getString("content_type"), json.getInt("width"), json.getInt("height"))
        }
    } }

    private suspend fun request(method: String, path: String, body: JSONObject? = null, token: String? = null): Result<JSONObject> = withContext(Dispatchers.IO) { networkResult {
        withConnection(ApiConfig.BASE_URL + path) { connection ->
        connection.apply {
            requestMethod = method; connectTimeout = 10_000; readTimeout = 10_000; setRequestProperty("Accept", "application/json"); setRequestProperty("X-Device-Id", deviceId)
            token?.let { setRequestProperty("Authorization", "Bearer $it") }
            body?.let { doOutput = true; setRequestProperty("Content-Type", "application/json"); outputStream.use { out -> out.write(it.toString().toByteArray()) } }
        }
        val status = connection.responseCode
        val text = (if (status in 200..299) connection.inputStream else connection.errorStream)?.bufferedReader()?.use { it.readText() }.orEmpty()
        if (status !in 200..299) {
            val detail = runCatching { JSONObject(text).getString("detail") }.getOrDefault("Something went wrong. Please try again.")
            val retryAfter = connection.getHeaderField("Retry-After")?.toIntOrNull()
            throw ApiException(status, if (status == 429 && retryAfter != null) "$detail Try again in ${retryAfter}s." else detail)
        }
        if (text.isBlank()) JSONObject() else JSONObject(text)
        }
    } }

    private fun user(json: JSONObject) = User(json.getInt("u_id"), json.getString("u_email"), json.optString("u_full_name").takeIf { it.isNotBlank() && it != "null" })
    private fun classificationFromJson(json: JSONObject): Classification {
        val predictions = json.optJSONArray("predictions")
        val toxicity = json.optJSONObject("cat_toxicity")
        val evidence = toxicity?.optJSONArray("evidence")
        return Classification(
            json.optString("classification_status", "not_classified"),
            json.optString("classification_model").takeIf { it.isNotBlank() && it != "null" },
            json.optString("recognition_status").takeIf { it.isNotBlank() && it != "null" },
            buildList {
                if (predictions != null) for (index in 0 until predictions.length()) {
                    val item = predictions.getJSONObject(index)
                    add(Prediction(item.getString("class_name"), item.getDouble("confidence")))
                }
            },
            toxicity?.let { finding ->
                CatToxicity(finding.optString("finding", "unknown"), buildList {
                    if (evidence != null) for (index in 0 until evidence.length()) {
                        val item = evidence.optJSONObject(index) ?: continue
                        add(ToxicityEvidence(item.optString("url"), item.optString("summary")))
                    }
                })
            },
            json.optDouble("energy_score").takeIf { !it.isNaN() && it.isFinite() },
            json.optDouble("energy_threshold").takeIf { !it.isNaN() && it.isFinite() },
        )
    }
    private fun isRetryableUploadFailure(error: Throwable): Boolean =
        error is java.io.IOException || (error is ApiException && (error.statusCode == 408 || error.statusCode == 429 || error.statusCode >= 500))
}
