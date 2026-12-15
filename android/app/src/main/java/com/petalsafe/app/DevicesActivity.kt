package com.petalsafe.app

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.unit.dp
import com.petalsafe.app.data.ApiException
import com.petalsafe.app.data.DeviceSession
import com.petalsafe.app.data.FlowerRepository
import com.petalsafe.app.data.SessionStore
import com.petalsafe.app.ui.theme.Ml_flowerTheme
import kotlinx.coroutines.launch
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

@OptIn(ExperimentalMaterial3Api::class)
class DevicesActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent { Ml_flowerTheme(dynamicColor = false) {
            val store = remember { SessionStore(this) }
            val token = remember { runCatching { store.token() }.getOrNull() }
            val repository = remember { FlowerRepository(store.deviceId()) }
            var sessions by remember { mutableStateOf<List<DeviceSession>>(emptyList()) }
            var loading by remember { mutableStateOf(true) }
            var busy by remember { mutableStateOf(false) }
            var error by remember { mutableStateOf<String?>(null) }
            var retryAttempt by remember { mutableIntStateOf(0) }
            var confirmLogoutAll by remember { mutableStateOf(false) }
            val scope = rememberCoroutineScope()

            fun returnToLogin() {
                runCatching { store.clearToken() }
                startActivity(Intent(this, MainActivity::class.java).apply {
                    flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK
                })
            }

            LaunchedEffect(token, retryAttempt) {
                if (token.isNullOrBlank()) {
                    returnToLogin()
                } else {
                    repository.listSessions(token).onSuccess { sessions = it; error = null }
                        .onFailure {
                            if (it is ApiException && it.statusCode == 401) returnToLogin()
                            else error = it.message ?: "Could not load signed-in devices."
                        }
                }
                loading = false
            }

            Scaffold(topBar = { TopAppBar(title = { Text("Devices & privacy") }, navigationIcon = {
                IconButton(onClick = { finish() }) { Icon(painterResource(R.drawable.ic_back), contentDescription = "Back") }
            }) }) { padding ->
                if (loading) Box(Modifier.fillMaxSize().padding(padding), contentAlignment = Alignment.Center) { CircularProgressIndicator() }
                else LazyColumn(
                    Modifier.fillMaxSize().padding(padding),
                    contentPadding = PaddingValues(20.dp),
                    verticalArrangement = Arrangement.spacedBy(16.dp),
                ) {
                    item {
                        Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.primaryContainer)) { Column(Modifier.padding(20.dp)) {
                            Text("Your login on this device", style = MaterialTheme.typography.titleMedium)
                            Spacer(Modifier.height(8.dp))
                            Text("Your sign-in token is encrypted on this device. It stays available until you sign out or the server session expires. It is not used for advertising or analytics.", style = MaterialTheme.typography.bodyMedium)
                        } }
                    }
                    item { Text("Signed-in devices", style = MaterialTheme.typography.titleLarge) }
                    error?.let { message -> item {
                        Column {
                            Text(if (sessions.isEmpty()) message else "$message Showing the last loaded device list.", color = MaterialTheme.colorScheme.error)
                            TextButton(enabled = !busy, onClick = { retryAttempt++ }) { Text("Try again") }
                        }
                    } }
                    if (sessions.isEmpty() && error == null) item { Text("No active sessions found.") }
                    items(sessions, key = { it.id }) { session ->
                        Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceContainer)) { Column(Modifier.fillMaxWidth().padding(20.dp)) {
                            Text(if (session.isCurrent) "This device" else "Other device", style = MaterialTheme.typography.titleMedium)
                            Spacer(Modifier.height(4.dp))
                            Text("Device ID: ${session.deviceId ?: "Unknown"}", style = MaterialTheme.typography.bodySmall)
                            Text("Last used: ${formatSessionTime(session.lastUsedAt)}", style = MaterialTheme.typography.bodySmall)
                            if (!session.isCurrent) TextButton(enabled = !busy, onClick = {
                                busy = true; error = null
                                scope.launch {
                                    repository.revokeSession(session.id, token.orEmpty())
                                        .onSuccess { sessions = sessions.filterNot { it.id == session.id } }
                                        .onFailure {
                                            if (it is ApiException && it.statusCode == 401) returnToLogin()
                                            else error = it.message ?: "Could not sign out that device."
                                        }
                                    busy = false
                                }
                            }) { Text("Sign out this session") }
                        } }
                    }
                    if (sessions.size > 1) item {
                        OutlinedButton(enabled = !busy, onClick = {
                            busy = true; error = null
                            scope.launch {
                                repository.revokeOtherSessions(token.orEmpty())
                                    .onSuccess { sessions = sessions.filter { it.isCurrent } }
                                    .onFailure {
                                        if (it is ApiException && it.statusCode == 401) returnToLogin()
                                        else error = it.message ?: "Could not sign out other devices."
                                    }
                                busy = false
                            }
                        }, modifier = Modifier.fillMaxWidth()) { Text("Sign out all other sessions") }
                    }
                    item {
                        OutlinedButton(enabled = !busy, onClick = { confirmLogoutAll = true }, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp), colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.error)) {
                            Text("Sign out everywhere")
                        }
                    }
                }
            }
            if (confirmLogoutAll) AlertDialog(
                onDismissRequest = { if (!busy) confirmLogoutAll = false },
                title = { Text("Sign out everywhere?") },
                text = { Text("This will end every active session, including this device.") },
                confirmButton = { TextButton(enabled = !busy, onClick = {
                    busy = true; error = null
                    scope.launch {
                        repository.logoutAll(token.orEmpty())
                            .onSuccess { returnToLogin() }
                            .onFailure {
                                if (it is ApiException && it.statusCode == 401) returnToLogin()
                                else error = it.message ?: "Could not sign out everywhere."
                            }
                        busy = false
                        confirmLogoutAll = false
                    }
                }) { Text("Sign out") } },
                dismissButton = { TextButton(enabled = !busy, onClick = { confirmLogoutAll = false }) { Text("Cancel") } },
            )
        } }
    }
}

private fun formatSessionTime(value: String): String = runCatching {
    DateTimeFormatter.ofPattern("MMM d, yyyy · HH:mm")
        .format(Instant.parse(value).atZone(ZoneId.systemDefault()))
}.getOrDefault("Date unavailable")
