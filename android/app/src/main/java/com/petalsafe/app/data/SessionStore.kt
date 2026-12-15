package com.petalsafe.app.data

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import java.security.GeneralSecurityException
import java.util.UUID
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** Only ciphertext is stored in preferences; the AES key stays in Android Keystore. */
class SessionStore(context: Context) {
    private val encrypted = context.applicationContext.getSharedPreferences(SECURE_PREFS, Context.MODE_PRIVATE)
    private val legacy = context.applicationContext.getSharedPreferences(LEGACY_PREFS, Context.MODE_PRIVATE)

    fun deviceId(): String = synchronized(LOCK) {
        legacy.getString("device_id", null) ?: UUID.randomUUID().toString().also {
            check(legacy.edit().putString("device_id", it).commit()) { "Could not save device identity." }
        }
    }

    fun token(): String? = synchronized(LOCK) {
        val stored = encrypted.getString(ENCRYPTED_TOKEN, null)
        if (stored != null) {
            // Never fall back to a stale plaintext token if the encrypted record is damaged.
            legacy.edit().remove(LEGACY_TOKEN).commit()
            try {
                val parts = stored.split(':')
                require(parts.size == 3 && parts[0] == "v1")
                val key = keyStore().getKey(KEY_ALIAS, null) as? SecretKey
                    ?: throw GeneralSecurityException("Session key is unavailable")
                val cipher = Cipher.getInstance("AES/GCM/NoPadding")
                cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, Base64.decode(parts[1], Base64.NO_WRAP)))
                cipher.updateAAD(AAD)
                String(cipher.doFinal(Base64.decode(parts[2], Base64.NO_WRAP)), Charsets.UTF_8)
            } catch (_: GeneralSecurityException) {
                discardUnreadableToken()
                null
            } catch (_: IllegalArgumentException) {
                discardUnreadableToken()
                null
            }
        } else {
            val oldToken = legacy.getString(LEGACY_TOKEN, null) ?: return@synchronized null
            // Commit the encrypted record before removing the previous value.
            saveToken(oldToken)
            oldToken
        }
    }

    fun saveToken(token: String) = synchronized(LOCK) {
        require(token.isNotBlank())
        val store = keyStore()
        val key = (store.getKey(KEY_ALIAS, null) as? SecretKey) ?: KeyGenerator.getInstance(
            KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore"
        ).apply {
            init(KeyGenParameterSpec.Builder(KEY_ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .setRandomizedEncryptionRequired(true)
                .build())
        }.generateKey()
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key) // Keystore generates a new random IV for every write.
        cipher.updateAAD(AAD)
        val value = "v1:" + Base64.encodeToString(cipher.iv, Base64.NO_WRAP) + ":" +
            Base64.encodeToString(cipher.doFinal(token.toByteArray(Charsets.UTF_8)), Base64.NO_WRAP)
        check(encrypted.edit().putString(ENCRYPTED_TOKEN, value).commit()) { "Could not save your login securely." }
        check(legacy.edit().remove(LEGACY_TOKEN).commit()) { "Could not finish upgrading login storage." }
    }

    fun clearToken() = synchronized(LOCK) {
        check(encrypted.edit().remove(ENCRYPTED_TOKEN).commit()) { "Could not remove the saved login." }
        check(legacy.edit().remove(LEGACY_TOKEN).commit()) { "Could not remove the previous login." }
    }

    private fun discardUnreadableToken() {
        clearToken()
        // A missing or invalidated key requires a fresh key on the next sign-in.
        keyStore().deleteEntry(KEY_ALIAS)
    }

    private fun keyStore() = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    companion object {
        private val LOCK = Any()
        internal const val SECURE_PREFS = "ml_flower_secure_session"
        internal const val LEGACY_PREFS = "ml_flower_session"
        internal const val ENCRYPTED_TOKEN = "encrypted_token"
        private const val LEGACY_TOKEN = "remember_token"
        private const val KEY_ALIAS = "ml_flower_session_aes_v1"
        private val AAD = "ml_flower/session/v1".toByteArray(Charsets.UTF_8)
    }
}
