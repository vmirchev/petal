package com.petalsafe.app.data

import android.content.Context
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import java.security.KeyStore

class SessionStoreTest {
    private val context = InstrumentationRegistry.getInstrumentation().targetContext
    private val secure get() = context.getSharedPreferences(SessionStore.SECURE_PREFS, Context.MODE_PRIVATE)
    private val legacy get() = context.getSharedPreferences(SessionStore.LEGACY_PREFS, Context.MODE_PRIVATE)

    @Before fun reset() {
        secure.edit().clear().commit()
        legacy.edit().clear().commit()
        KeyStore.getInstance("AndroidKeyStore").apply { load(null); deleteEntry("ml_flower_session_aes_v1") }
    }

    @After fun cleanup() = reset()

    @Test fun encryptedTokenSurvivesStoreRecreationAndUsesFreshIv() {
        val store = SessionStore(context)
        store.saveToken("test-login-token")
        val first = secure.getString(SessionStore.ENCRYPTED_TOKEN, null)
        assertNotNull(first)
        assertFalse(first!!.contains("test-login-token"))
        assertNull(legacy.getString("remember_token", null))
        assertEquals("test-login-token", SessionStore(context).token())
        store.saveToken("test-login-token")
        assertNotEquals(first, secure.getString(SessionStore.ENCRYPTED_TOKEN, null))
    }

    @Test fun migratesLegacyLoginAndPreservesDeviceOnLogout() {
        legacy.edit().putString("remember_token", "legacy-token").putString("device_id", "existing-device").commit()
        val store = SessionStore(context)
        assertEquals("legacy-token", store.token())
        assertFalse(legacy.contains("remember_token"))
        assertEquals("existing-device", store.deviceId())
        store.clearToken()
        assertNull(SessionStore(context).token())
        assertEquals("existing-device", SessionStore(context).deviceId())
    }

    @Test fun missingKeyRequiresSignInAndAllowsFreshLogin() {
        val store = SessionStore(context)
        store.saveToken("old-token")
        KeyStore.getInstance("AndroidKeyStore").apply { load(null); deleteEntry("ml_flower_session_aes_v1") }
        assertNull(store.token())
        store.saveToken("new-token")
        assertEquals("new-token", store.token())
    }

    @Test fun damagedCiphertextNeverFallsBackToPlaintext() {
        val store = SessionStore(context)
        store.saveToken("valid-token")
        secure.edit().putString(SessionStore.ENCRYPTED_TOKEN, "v1:broken:payload").commit()
        legacy.edit().putString("remember_token", "stale-token").commit()
        assertNull(store.token())
        assertFalse(legacy.contains("remember_token"))
        assertFalse(secure.contains(SessionStore.ENCRYPTED_TOKEN))
    }
}
