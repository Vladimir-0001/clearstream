package com.clearstream.android.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

// docs/BRAND.md: ink tile #0b0b0f, one accent: the aqua-to-sky gradient. Deliberately not Netflix red.
object Brand {
    val Ink = Color(0xFF0B0B0F)
    val Surface = Color(0xFF171E28)
    val Raised = Color(0xFF212B38)
    val Outline = Color(0xFF536478)
    val Poster = Brush.linearGradient(listOf(Color(0xFF224E61), Raised, Color(0xFF10141B)))
    val Backdrop = Brush.verticalGradient(listOf(Color(0xFF112432), Ink))
    val Aqua = Color(0xFF5EEAD4)
    val Sky = Color(0xFF38BDF8)
    val Text = Color(0xFFF5F5F7)
    val Muted = Color(0xFFB5C2D3)
    val Warning = Color(0xFFFBBF24)
    val Bad = Color(0xFFF87171)
    val Gradient = Brush.horizontalGradient(listOf(Aqua, Sky))
}

/** True on Android TV / Google TV / Fire TV: 10-foot layout and D-pad focus everywhere. */
val LocalTv = compositionLocalOf { false }

@Composable
fun ClearstreamTheme(content: @Composable () -> Unit) {
    val base = Typography()
    MaterialTheme(
        colorScheme = darkColorScheme(
            primary = Brand.Aqua,
            onPrimary = Brand.Ink,
            secondary = Brand.Sky,
            onSecondary = Brand.Ink,
            outline = Brand.Outline,
            primaryContainer = Brand.Raised,
            onPrimaryContainer = Brand.Aqua,
            background = Brand.Ink,
            onBackground = Brand.Text,
            surface = Brand.Surface,
            onSurface = Brand.Text,
            surfaceVariant = Brand.Raised,
            onSurfaceVariant = Brand.Muted,
            error = Brand.Bad,
        ),
        typography = base.copy(
            headlineLarge = base.headlineLarge.copy(fontWeight = FontWeight.ExtraBold, letterSpacing = (-0.8).sp),
            headlineMedium = base.headlineMedium.copy(fontWeight = FontWeight.Bold, letterSpacing = (-0.5).sp),
            titleLarge = base.titleLarge.copy(fontWeight = FontWeight.SemiBold),
        ),
        content = content,
    )
}

val RowTitle = TextStyle(fontSize = 18.sp, fontWeight = FontWeight.Bold, letterSpacing = (-0.3).sp, color = Brand.Text)

