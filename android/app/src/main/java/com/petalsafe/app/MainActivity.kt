package com.petalsafe.app

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.util.Patterns
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.autofill.ContentType
import androidx.compose.ui.autofill.contentType
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.repeatOnLifecycle
import com.petalsafe.app.data.ApiException
import com.petalsafe.app.data.ApiConfig
import com.petalsafe.app.data.FlowerRepository
import com.petalsafe.app.data.KnownPlantsCache
import com.petalsafe.app.data.User
import com.petalsafe.app.ui.theme.Ml_flowerTheme
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.job
import kotlinx.coroutines.launch
import com.petalsafe.app.data.SessionStore

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        // The photo screen is launched from this context.  Passing the activity is
        // required here: `applicationContext.startActivity(...)` crashes unless the
        // intent is explicitly put in a new task.
        setContent { Ml_flowerTheme(dynamicColor = false) { FlowerApp(this) } }
    }
}

private sealed interface Screen { data object Loading : Screen; data object Email : Screen; data object RestoreError : Screen; data class Code(val email: String) : Screen; data class Profile(val user: User) : Screen }
private enum class AppTab { PLANTS, IDENTIFY, PROFILE }

@Composable
private fun FlowerApp(context: MainActivity) {
    var hasLocalNetworkAccess by remember {
        mutableStateOf(
            Build.VERSION.SDK_INT < 37 || !ApiConfig.USES_LOCAL_NETWORK ||
                ContextCompat.checkSelfPermission(context, Manifest.permission.ACCESS_LOCAL_NETWORK) == PackageManager.PERMISSION_GRANTED,
        )
    }
    val localNetworkPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        hasLocalNetworkAccess = it
    }
    LaunchedEffect(Unit) {
        if (!hasLocalNetworkAccess) localNetworkPermission.launch(Manifest.permission.ACCESS_LOCAL_NETWORK)
    }
    if (!hasLocalNetworkAccess) {
        AppSurface {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Text("Allow local network access to connect to your flower server.", textAlign = TextAlign.Center)
                Spacer(Modifier.height(16.dp))
                PrimaryButton("Allow local network access", false) {
                    localNetworkPermission.launch(Manifest.permission.ACCESS_LOCAL_NETWORK)
                }
            }
        }
        return
    }

    val sessionStore = remember { SessionStore(context) }
    val deviceId = remember { sessionStore.deviceId() }
    val repository = remember(deviceId) { FlowerRepository(deviceId) }
    val knownPlantsCache = remember { KnownPlantsCache(context.applicationContext) }
    var knownPlants by remember { mutableStateOf(knownPlantsCache.load()) }
    LaunchedEffect(context, repository, knownPlantsCache) {
        context.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            repository.knownPlants(knownPlants.versionName).getOrNull()?.let { updated ->
                knownPlantsCache.save(updated)
                knownPlants = updated
            }
        }
    }
    val scope = rememberCoroutineScope()
    val uploadState = rememberSaveable(saver = UploadUiState.Saver) { UploadUiState() }
    var authJob by remember { mutableStateOf<Job?>(null) }
    var screen by remember { mutableStateOf<Screen>(Screen.Loading) }
    var enteredEmail by rememberSaveable { mutableStateOf("") }
    var pendingEmail by rememberSaveable { mutableStateOf<String?>(null) }
    var pendingCode by rememberSaveable { mutableStateOf("") }
    var tab by rememberSaveable { mutableStateOf(AppTab.PLANTS) }
    var restoreAttempt by remember { mutableStateOf(0) }
    var restoreError by remember { mutableStateOf("We couldn’t restore your login. Try again.") }
    LaunchedEffect(restoreAttempt) {
        runCatching { sessionStore.token() }.fold(
            onSuccess = { token ->
                if (token == null) {
                    uploadState.clearForNewAccount()
                    screen = pendingEmail?.let(Screen::Code) ?: Screen.Email
                }
                else repository.me(token).fold(
                    onSuccess = { screen = Screen.Profile(it) },
                    onFailure = {
                        if (it is ApiException && it.statusCode == 401) {
                            runCatching { sessionStore.clearToken() }
                                .onSuccess { uploadState.clearForNewAccount(); pendingEmail = null; pendingCode = ""; screen = Screen.Email }
                                .onFailure { screen = Screen.RestoreError }
                        } else {
                            restoreError = it.message ?: "We couldn’t restore your login. Try again."
                            screen = Screen.RestoreError
                        }
                    },
                )
            },
            onFailure = {
                restoreError = "Couldn’t read your saved login. Try again."
                screen = Screen.RestoreError
            },
        )
    }
    when (val current = screen) {
        Screen.Loading -> AppSurface { CircularProgressIndicator() }
        Screen.RestoreError -> AppSurface {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Text("Could not connect", style = MaterialTheme.typography.titleLarge)
                Spacer(Modifier.height(8.dp))
                Text(restoreError, textAlign = TextAlign.Center)
                Spacer(Modifier.height(16.dp))
                PrimaryButton("Try again", false) { screen = Screen.Loading; restoreAttempt++ }
                TextButton(onClick = {
                    runCatching { sessionStore.clearToken() }
                        .onSuccess { uploadState.clearForNewAccount(); pendingEmail = null; pendingCode = ""; screen = Screen.Email }
                        .onFailure { restoreError = "Couldn’t change accounts. Try again." }
                }) { Text("Use another email") }
            }
        }
        Screen.Email -> EmailScreen(email = enteredEmail, onEmailChange = { enteredEmail = it }, onCancel = { authJob?.cancel() }) { email, done ->
            authJob = scope.launch {
                val activeJob = currentCoroutineContext().job
                try {
                    repository.requestCode(email)
                        .onSuccess { pendingEmail = email; pendingCode = ""; screen = Screen.Code(email) }
                        .onFailure { done(it.message ?: "Could not send a code.") }
                } finally { if (authJob === activeJob) authJob = null }
            }
        }
        is Screen.Code -> CodeScreen(
            email = current.email,
            code = pendingCode,
            onCodeChange = { pendingCode = it },
            back = { authJob?.cancel(); pendingEmail = null; pendingCode = ""; screen = Screen.Email },
            resend = { done ->
                authJob = scope.launch {
                    val activeJob = currentCoroutineContext().job
                    try {
                        repository.requestCode(current.email)
                            .onSuccess { done(null) }
                            .onFailure { done(it.message ?: "Could not resend the code.") }
                    } finally { if (authJob === activeJob) authJob = null }
                }
            },
            verify = { code, done ->
                authJob = scope.launch {
                    val activeJob = currentCoroutineContext().job
                    try {
                        repository.verify(current.email, code).onSuccess { login -> runCatching { sessionStore.saveToken(login.token) }
                            .onSuccess { pendingEmail = null; pendingCode = ""; tab = AppTab.PLANTS; screen = Screen.Profile(login.user) }
                            .onFailure { done("Could not save your login securely. Please try again.") } }
                            .onFailure { done(it.message ?: "That code is invalid or expired.") }
                    } finally { if (authJob === activeJob) authJob = null }
                }
            },
        )
        is Screen.Profile -> AuthenticatedHome(
            tab = tab,
            onTabChanged = { tab = it },
            plants = {
                PlantsScreen(
                    token = sessionStore.token().orEmpty(),
                    deviceId = deviceId,
                    supportedClasses = knownPlants.classes,
                    onSessionExpired = { sessionStore.clearToken(); uploadState.clearForNewAccount(); screen = Screen.Email },
                    onIdentify = { tab = AppTab.IDENTIFY },
                    uploadNotice = uploadState.uploadedNotice,
                    onDismissUploadNotice = { uploadState.uploadedNotice = null },
                )
            },
            profile = {
                ProfileScreen(current.user,
            onSave = { name, done -> scope.launch {
                repository.updateName(name, sessionStore.token().orEmpty())
                    .onSuccess { screen = Screen.Profile(it); done(null) }
                    .onFailure {
                        if (it is ApiException && it.statusCode == 401) {
                            sessionStore.clearToken()
                            uploadState.clearForNewAccount()
                            screen = Screen.Email
                        } else {
                            done(it.message ?: "Could not save your name.")
                        }
                    }
            } },
            onOpenDevices = { context.startActivity(Intent(context, DevicesActivity::class.java)) },
            onLogout = { done -> scope.launch {
                repository.logout(sessionStore.token().orEmpty())
                    .onSuccess { sessionStore.clearToken(); uploadState.clearForNewAccount(); screen = Screen.Email }
                    .onFailure {
                        if (it is ApiException && it.statusCode == 401) {
                            sessionStore.clearToken()
                            uploadState.clearForNewAccount()
                            screen = Screen.Email
                        } else {
                            done(it.message ?: "Could not sign out. Please try again.")
                        }
                    }
            } })
            },
            identify = {
                UploadScreen(
                    context = context,
                    repository = repository,
                    token = sessionStore.token().orEmpty(),
                    state = uploadState,
                    scope = scope,
                    onSessionExpired = { sessionStore.clearToken(); uploadState.clearForNewAccount(); screen = Screen.Email },
                    onShowPlants = { if (tab == AppTab.IDENTIFY) tab = AppTab.PLANTS },
                )
            },
        )
    }
}

@Composable
private fun AuthenticatedHome(
    tab: AppTab,
    onTabChanged: (AppTab) -> Unit,
    plants: @Composable () -> Unit,
    profile: @Composable () -> Unit,
    identify: @Composable () -> Unit,
) = Column(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background).imePadding()) {
    Box(Modifier.weight(1f)) {
        when (tab) {
            AppTab.PLANTS -> plants()
            AppTab.IDENTIFY -> identify()
            AppTab.PROFILE -> profile()
        }
    }
    NavigationBar(containerColor = MaterialTheme.colorScheme.surfaceContainer) {
        NavigationBarItem(selected = tab == AppTab.PLANTS, onClick = { onTabChanged(AppTab.PLANTS) }, icon = { Icon(painterResource(R.drawable.ic_plants), contentDescription = null) }, label = { Text("My plants") })
        NavigationBarItem(selected = tab == AppTab.IDENTIFY, onClick = { onTabChanged(AppTab.IDENTIFY) }, icon = { Icon(painterResource(R.drawable.ic_camera), contentDescription = null) }, label = { Text("Identify") })
        NavigationBarItem(selected = tab == AppTab.PROFILE, onClick = { onTabChanged(AppTab.PROFILE) }, icon = { Icon(painterResource(R.drawable.ic_profile), contentDescription = null) }, label = { Text("Profile") })
    }
}

@Composable internal fun AppSurface(content: @Composable BoxScope.() -> Unit) {
    Surface(
        modifier = Modifier.fillMaxSize(),
        color = MaterialTheme.colorScheme.background,
        contentColor = MaterialTheme.colorScheme.onBackground,
    ) {
        Box(Modifier.fillMaxSize().safeDrawingPadding().imePadding().padding(horizontal = 24.dp), contentAlignment = Alignment.Center) {
            Box(Modifier.widthIn(max = 600.dp).fillMaxWidth(), contentAlignment = Alignment.Center, content = content)
        }
    }
}
@Composable internal fun FlowerMark() = Box(Modifier.size(76.dp).background(MaterialTheme.colorScheme.primaryContainer, CircleShape), contentAlignment = Alignment.Center) { Text("✿", fontSize = 42.sp, color = MaterialTheme.colorScheme.primary) }
@Composable private fun Field(value: String, change: (String) -> Unit, label: String, secret: Boolean = false, keyboardType: KeyboardType = KeyboardType.Text, error: String? = null, autofill: ContentType? = null) = OutlinedTextField(value, change, Modifier.fillMaxWidth().then(if (autofill != null) Modifier.contentType(autofill) else Modifier), label = { Text(label) }, singleLine = true, shape = RoundedCornerShape(16.dp), keyboardOptions = KeyboardOptions(keyboardType = keyboardType), isError = error != null, supportingText = error?.let { { Text(it) } }, visualTransformation = if (secret) PasswordVisualTransformation() else VisualTransformation.None)
@Composable internal fun PrimaryButton(label: String, busy: Boolean, click: () -> Unit) = Button(click, Modifier.fillMaxWidth().height(54.dp), enabled = !busy, shape = RoundedCornerShape(16.dp)) { if (busy) CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.dp, color = MaterialTheme.colorScheme.onPrimary) else Text(label, fontWeight = FontWeight.Bold) }

@Composable
private fun EmailScreen(email: String, onEmailChange: (String) -> Unit, onCancel: () -> Unit, send: (String, (String) -> Unit) -> Unit) {
    var error by rememberSaveable { mutableStateOf<String?>(null) }; var busy by remember { mutableStateOf(false) }
    AppSurface { Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()), horizontalAlignment = Alignment.CenterHorizontally) {
        FlowerMark(); Spacer(Modifier.height(28.dp)); Text("Welcome to ML Flower", style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.Bold, textAlign = TextAlign.Center)
        Spacer(Modifier.height(10.dp)); Text("A calmer way to grow, one small step at a time.", color = MaterialTheme.colorScheme.onSurfaceVariant, textAlign = TextAlign.Center)
        Spacer(Modifier.height(36.dp)); Field(email, { onEmailChange(it); error = null }, "Email address", keyboardType = KeyboardType.Email, error = error, autofill = ContentType.EmailAddress); Spacer(Modifier.height(18.dp))
        PrimaryButton("Send me a code", busy) { if (!Patterns.EMAIL_ADDRESS.matcher(email.trim()).matches()) error = "Enter a valid email address." else { busy = true; send(email.trim()) { error = it; busy = false } } }
        if (busy) TextButton(onClick = { onCancel(); busy = false }) { Text("Cancel") }
        Spacer(Modifier.height(22.dp)); Text("We’ll email you a secure six-digit sign-in code.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant, textAlign = TextAlign.Center)
    } }
}

@Composable
private fun CodeScreen(email: String, code: String, onCodeChange: (String) -> Unit, back: () -> Unit, resend: (((String?) -> Unit) -> Unit), verify: (String, (String) -> Unit) -> Unit) {
    var error by rememberSaveable { mutableStateOf<String?>(null) }; var busy by remember { mutableStateOf(false) }
    var feedback by rememberSaveable { mutableStateOf<String?>(null) }
    var resendError by rememberSaveable { mutableStateOf<String?>(null) }
    var resendSeconds by rememberSaveable { mutableIntStateOf(0) }
    BackHandler(onBack = back)
    LaunchedEffect(resendSeconds > 0) {
        while (resendSeconds > 0) { delay(1_000); resendSeconds-- }
    }
    AppSurface { Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()), horizontalAlignment = Alignment.CenterHorizontally) {
        FlowerMark(); Spacer(Modifier.height(28.dp)); Text("Check your inbox", style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(10.dp)); Text("We sent a six-digit code to\n$email", color = MaterialTheme.colorScheme.onSurfaceVariant, textAlign = TextAlign.Center)
        Spacer(Modifier.height(36.dp)); Field(code, { if (it.length <= 6 && it.all(Char::isDigit)) { onCodeChange(it); error = null; feedback = null } }, "Six-digit code", keyboardType = KeyboardType.Number, error = error); Spacer(Modifier.height(18.dp))
        PrimaryButton("Verify & continue", busy) { if (code.length != 6) error = "Enter all six digits." else { busy = true; verify(code) { error = it; busy = false } } }
        feedback?.let { Text(it, Modifier.padding(top = 12.dp), color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.bodyMedium) }
        Spacer(Modifier.height(8.dp))
        TextButton(enabled = !busy && resendSeconds == 0, onClick = {
            busy = true
            feedback = null
            resendError = null
            resend { result ->
                resendError = result
                if (result == null) { onCodeChange(""); feedback = "A new code is on its way."; resendSeconds = 30 }
                busy = false
            }
        }) { Text(if (resendSeconds > 0) "Resend code in ${resendSeconds}s" else "Resend code") }
        resendError?.let { Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall) }
        TextButton(onClick = { busy = false; back() }) { Text("Use a different email") }
    } }
}

@Composable
private fun ProfileScreen(user: User, onSave: (String, (String?) -> Unit) -> Unit, onOpenDevices: () -> Unit, onLogout: ((String) -> Unit) -> Unit) {
    var name by rememberSaveable(user.id) { mutableStateOf(user.name.orEmpty()) }; var feedback by rememberSaveable { mutableStateOf<String?>(null) }; var busy by rememberSaveable { mutableStateOf(false) }
    AppSurface { Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(vertical = 24.dp)) {
        Text("Profile", style = MaterialTheme.typography.headlineMedium)
        Spacer(Modifier.height(24.dp))
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(16.dp)) {
            Box(Modifier.size(64.dp).background(MaterialTheme.colorScheme.primaryContainer, CircleShape), contentAlignment = Alignment.Center) {
                Text((user.name ?: user.email).first().uppercase(), style = MaterialTheme.typography.headlineMedium, color = MaterialTheme.colorScheme.onPrimaryContainer)
            }
            Column {
                Text(if (user.name.isNullOrBlank()) "Your account" else user.name, style = MaterialTheme.typography.titleLarge)
                Text(user.email, color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodyMedium)
            }
        }
        Spacer(Modifier.height(32.dp))
        Text("Personal details", style = MaterialTheme.typography.titleMedium)
        Spacer(Modifier.height(12.dp))
        Field(name, { name = it; feedback = null }, "Your name", autofill = ContentType.PersonFullName)
        feedback?.let { Text(it, Modifier.fillMaxWidth().padding(top = 8.dp), color = if (it.startsWith("Your")) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall) }
        Spacer(Modifier.height(16.dp))
        PrimaryButton("Save changes", busy) { if (name.trim().isEmpty()) feedback = "Please enter your name." else { busy = true; onSave(name.trim()) { feedback = it ?: "Your name has been saved."; busy = false } } }
        Spacer(Modifier.height(32.dp))
        Text("Account & privacy", style = MaterialTheme.typography.titleMedium)
        Spacer(Modifier.height(8.dp))
        OutlinedButton(onClick = onOpenDevices, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) { Text("Devices & privacy") }
        Spacer(Modifier.height(8.dp))
        TextButton(enabled = !busy, onClick = { busy = true; onLogout { feedback = it; busy = false } }, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp), colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error)) { Text("Log out") }
    } }
}
