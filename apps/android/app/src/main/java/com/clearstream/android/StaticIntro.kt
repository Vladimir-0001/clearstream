package com.clearstream.android

import android.content.Context
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF
import android.view.View
import android.view.ViewGroup

/** A drawing above the native phone UI. No surface, player, sound or input handler. */
internal class StaticIntro(context: Context, private val finished: () -> Unit) : View(context) {
    private val mark = BitmapFactory.decodeResource(resources, R.drawable.wordmark)
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG or Paint.FILTER_BITMAP_FLAG)
    private val bounds = RectF()
    private val screen = Path()
    private val bars = intArrayOf(0xfffaf1, 0xf2c476, 0x8fd5a4, 0x88c8ed, 0xff887b)
    private var began = 0L
    private val timeout = Runnable { dismiss() }

    fun start() {
        importantForAccessibility = IMPORTANT_FOR_ACCESSIBILITY_NO
        began = android.os.SystemClock.uptimeMillis()
        postDelayed(timeout, 1960L)
    }

    fun dismiss() {
        removeCallbacks(timeout)
        (parent as? ViewGroup)?.removeView(this)
        finished()
    }

    private fun ease(x: Float): Float {
        val f = x.coerceIn(0f, 1f)
        return f * f * (3 - 2 * f)
    }

    override fun onDraw(canvas: Canvas) {
        val t = (android.os.SystemClock.uptimeMillis() - began) / 1000f
        alpha = 1 - ease((t - 1.61f) / .35f)
        canvas.drawColor(0xff060609.toInt())
        canvas.translate(width / 2f, height / 2f)
        val unit = minOf(width * .68f, height * .76f) / 760f
        canvas.scale(unit, unit)
        val snap = ease((t - .52f) / .31f)
        if (t < .87f) {
            val a = (105 + 334 * snap) * ease(t / .15f)
            val b = 2 + 78 * ease((t - .1f) / .24f) * (1 - snap)
            canvas.save()
            screen.rewind()
            screen.addRoundRect(-a, -b, a, b, b * .42f, b * .42f, Path.Direction.CW)
            canvas.clipPath(screen)
            bars.forEachIndexed { i, color ->
                paint.color = color or 0xff000000.toInt()
                val x = -a + i * a * .4f
                canvas.drawRect(x, -b, x + a * .4f + .6f, b, paint)
            }
            paint.color = 0x44060609
            for (y in -78..78 step 4) canvas.drawRect(-a, y.toFloat(), a, y + 1.6f, paint)
            canvas.restore()
        }
        if (t > .72f) {
            val reveal = ease((t - .72f) / .34f)
            val z = 1 + .065f * (1 - ease((t - .77f) / .8f))
            canvas.scale(z, z)
            canvas.clipRect(-380f, -50 * reveal, 380f, 50 * reveal)
            bounds.set(-380f, -50f, 380f, 50f)
            paint.alpha = 255
            canvas.drawBitmap(mark, null, bounds, paint)
        }
        if (t < 1.96f) postInvalidateOnAnimation()
    }
}
