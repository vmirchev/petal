package com.petalsafe.app.ui.theme

import android.os.Build
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.graphics.Color

private val DarkColorScheme = darkColorScheme(
    primary = LeafDark,
    onPrimary = Color(0xFF003824),
    primaryContainer = Color(0xFF174D37),
    onPrimaryContainer = Color(0xFFB8F2D0),
    background = Color(0xFF101A14),
    surface = Color(0xFF101A14),
    surfaceContainer = Color(0xFF1C2A21),
    onBackground = Color(0xFFEAF2E9),
    onSurface = Color(0xFFEAF2E9),
    onSurfaceVariant = Color(0xFFBCCBBF),
    surfaceVariant = Color(0xFF2A3B30),
)

private val LightColorScheme = lightColorScheme(
    primary = Leaf,
    onPrimary = Color.White,
    primaryContainer = SoftLeaf,
    onPrimaryContainer = Color(0xFF174A34),
    background = Canvas,
    surface = Canvas,
    surfaceContainer = Color.White,
    onBackground = Ink,
    onSurface = Ink,
    onSurfaceVariant = MutedInk,
    surfaceVariant = Color(0xFFE8EFE8),
)

@Composable
fun Ml_flowerTheme(
    darkTheme: Boolean = isSystemInDarkTheme(),
    // Dynamic color is available on Android 12+
    dynamicColor: Boolean = true,
    content: @Composable () -> Unit
) {
    val colorScheme = when {
        dynamicColor && Build.VERSION.SDK_INT >= Build.VERSION_CODES.S -> {
            val context = LocalContext.current
            if (darkTheme) dynamicDarkColorScheme(context) else dynamicLightColorScheme(context)
        }

        darkTheme -> DarkColorScheme
        else -> LightColorScheme
    }

    MaterialTheme(
        colorScheme = colorScheme,
        typography = Typography,
        content = content
    )
}
