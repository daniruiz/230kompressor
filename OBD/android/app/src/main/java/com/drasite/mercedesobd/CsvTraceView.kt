package com.drasite.mercedesobd

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.view.MotionEvent
import android.view.ScaleGestureDetector
import android.view.View
import java.util.Locale
import kotlin.math.floor

internal class CsvTraceView(context: Context, private val trace: CsvTrace) : View(context) {
    val viewport = TraceViewport(trace.duration)
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val density = resources.displayMetrics.density
    private val colors = intArrayOf(0xFFFFA544.toInt(), 0xFF5DE4F2.toInt(), 0xFFEFA9FF.toInt(),
        0xFF82EC9B.toInt(), 0xFFFF758D.toInt(), 0xFF87ADFF.toInt(), 0xFFFFED85.toInt())
    private val knockColors = intArrayOf(0xFFFF4141.toInt(), 0xFFFF4658.toInt(),
        0xFFFF4A6E.toInt(), 0xFFFF4F85.toInt())
    private var lastX = 0f
    private var dragging = false
    private val scale = ScaleGestureDetector(context, object : ScaleGestureDetector.SimpleOnScaleGestureListener() {
        override fun onScale(detector: ScaleGestureDetector): Boolean {
            viewport.zoom(detector.scaleFactor.toDouble())
            invalidate()
            return true
        }
    })

    init {
        setBackgroundColor(0xFF0B1725.toInt())
        contentDescription = tr("Cuatro pistas. Arrastra para cambiar el tiempo; pellizca para ampliar. Cursor central.",
            "Four tracks. Drag to change time; pinch to zoom. Centre cursor.")
        isClickable = true
    }

    fun zoom(factor: Double) { viewport.zoom(factor); invalidate() }
    fun reset() { viewport.reset(); invalidate() }
    private fun dp(value: Float) = value * density
    private fun number(value: Float): String = when {
        !value.isFinite() -> "—"
        kotlin.math.abs(value) >= 100 -> String.format(Locale.ROOT, "%.0f", value)
        kotlin.math.abs(value) >= 10 -> String.format(Locale.ROOT, "%.1f", value)
        else -> String.format(Locale.ROOT, "%.2f", value)
    }
    private fun text(canvas: Canvas, value: String, x: Float, y: Float, color: Int, size: Float = 9f) {
        paint.color = color; paint.textSize = dp(size); paint.style = Paint.Style.FILL
        canvas.drawText(value, x, y, paint)
    }

    private fun fittedText(canvas: Canvas, value: String, x: Float, y: Float, color: Int, size: Float, width: Float) {
        paint.textSize = dp(size)
        val fittedSize = size * minOf(1f, width.coerceAtLeast(1f) / paint.measureText(value).coerceAtLeast(1f))
        text(canvas, value, x, y, color, fittedSize)
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val left = dp(8f)
        val right = (width - dp(8f)).coerceAtLeast(left + 1)
        val plotWidth = right - left
        val timeHeight = dp(20f)
        val trackHeight = (height - timeHeight) / 4f
        val selected = trace.nearest(viewport.center)
        val from = lowerBound(viewport.start).let { (it - 1).coerceAtLeast(0) }
        val until = (lowerBound(viewport.start + viewport.span) + 1).coerceAtMost(trace.times.size)
        var column = 0
        TraceSignals.tracks.forEachIndexed { track, signals ->
            val top = track * trackHeight
            val bottom = top + trackHeight
            paint.color = if (track % 2 == 0) 0xFF101F30.toInt() else 0xFF14263A.toInt()
            canvas.drawRect(0f, top, width.toFloat(), bottom - dp(2f), paint)
            val graphTop = top + dp(27f)
            val graphBottom = (bottom - dp(3f)).coerceAtLeast(graphTop + 1)
            val visibleCount = signals.indices.count { trace.columns[column + it].available }
            val labelWidth = plotWidth / visibleCount.coerceAtLeast(1)
            var slot = 0
            signals.forEachIndexed signalLoop@ { index, signal ->
                val data = trace.columns[column++]
                if (!data.available) return@signalLoop
                val channel = signal.knockChannel
                val color = if (channel == null) colors[index] else knockColors[channel - 1]
                val x = left + slot++ * labelWidth
                val unit = if (signal.unit.isEmpty()) "" else " ${signal.unit}"
                val title = "${tr(signal.es, signal.en)}: ${number(data.values[selected])}$unit"
                val range = "Min=${number(data.min)} Max=${number(data.max)}"
                canvas.save()
                canvas.clipRect(x, top, x + labelWidth - dp(2f), bottom)
                fittedText(canvas, title, x, top + dp(11f), color, 9f, labelWidth - dp(3f))
                fittedText(canvas, range, x, top + dp(23f), color, 8f, labelWidth - dp(3f))
                canvas.restore()
                canvas.save()
                canvas.clipRect(left, graphTop, right, graphBottom)
                val scaleMax = signal.fixedMax ?: if (channel == null) data.max else trace.knockCeiling
                val scaleMin = when {
                    channel != null -> 0f
                    signal.fixedMax != null && data.min >= scaleMax -> 0f
                    else -> data.min
                }
                drawSignal(canvas, data, from, until, left, right, graphTop, graphBottom, color, scaleMin, scaleMax)
                canvas.restore()
            }
            paint.color = 0xAAFFFFFF.toInt(); paint.strokeWidth = dp(1f)
            canvas.drawLine((left + right) / 2, graphTop, (left + right) / 2, graphBottom, paint)
        }
        val y = height - dp(5f)
        text(canvas, "${String.format(Locale.ROOT, "%.2f", viewport.start)} s", left, y, Color.LTGRAY)
        val current = String.format(Locale.ROOT, "%.2f s", trace.times[selected])
        paint.textSize = dp(9f)
        text(canvas, current, (left + right - paint.measureText(current)) / 2, y, Color.WHITE)
        val end = String.format(Locale.ROOT, "%.2f s", viewport.start + viewport.span)
        text(canvas, end, right - paint.measureText(end), y, Color.LTGRAY)
    }

    private fun lowerBound(time: Double): Int {
        var low = 0; var high = trace.times.size
        while (low < high) { val mid = (low + high) / 2; if (trace.times[mid] < time) low = mid + 1 else high = mid }
        return low
    }

    /** Envelope per screen pixel: preserve peaks rather than dropping every Nth sample. */
    private fun drawSignal(canvas: Canvas, data: TraceColumn, from: Int, until: Int,
        left: Float, right: Float, top: Float, bottom: Float, color: Int, scaleMin: Float, scaleMax: Float) {
        paint.color = color; paint.strokeWidth = dp(1.2f)
        var bucket = Int.MIN_VALUE
        var x = 0f; var first = 0f; var last = 0f; var min = 0f; var max = 0f
        var previousX = 0f; var previousY = 0f; var connected = false
        fun flush() {
            if (bucket == Int.MIN_VALUE) return
            if (connected) canvas.drawLine(previousX, previousY, x, first, paint)
            canvas.drawLine(x, min, x, max, paint)
            canvas.drawPoint(x, last, paint)
            previousX = x; previousY = last; connected = true
        }
        for (i in from until until) {
            val value = data.values[i]
            if (!value.isFinite()) { flush(); bucket = Int.MIN_VALUE; connected = false; continue }
            val px = left + ((trace.times[i] - viewport.start) / viewport.span * (right - left)).toFloat()
            val py = if (scaleMax == scaleMin) (top + bottom) / 2
                else bottom - (minOf(value, scaleMax) - scaleMin) / (scaleMax - scaleMin) * (bottom - top)
            val bin = floor(px).toInt()
            if (bin != bucket) {
                flush(); bucket = bin; x = px; first = py; min = py; max = py
            } else { min = minOf(min, py); max = maxOf(max, py) }
            last = py
        }
        flush()
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        scale.onTouchEvent(event)
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> { lastX = event.x; dragging = false; parent.requestDisallowInterceptTouchEvent(true) }
            MotionEvent.ACTION_MOVE -> {
                if (!scale.isInProgress && event.pointerCount == 1) {
                    val dx = event.x - lastX
                    if (kotlin.math.abs(dx) > dp(1f)) dragging = true
                    viewport.pan(-dx / (width - dp(16f)).coerceAtLeast(1f) * viewport.span)
                    invalidate()
                }
                lastX = event.x
            }
            MotionEvent.ACTION_POINTER_UP -> lastX = event.getX(if (event.actionIndex == 0) 1 else 0)
            MotionEvent.ACTION_UP -> { if (!dragging) performClick(); parent.requestDisallowInterceptTouchEvent(false) }
            MotionEvent.ACTION_CANCEL -> parent.requestDisallowInterceptTouchEvent(false)
        }
        return true
    }
    override fun performClick(): Boolean { super.performClick(); return true }
}
