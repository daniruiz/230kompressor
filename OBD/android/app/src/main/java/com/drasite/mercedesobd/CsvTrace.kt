package com.drasite.mercedesobd

import java.io.BufferedReader
import java.io.Reader
import java.io.InputStream
import java.io.FilterInputStream
import java.io.IOException
import java.time.Instant
import kotlin.math.abs

internal data class TraceSignal(val key: String, val es: String, val en: String, val unit: String,
    val knockChannel: Int? = null, val fixedMax: Float? = null)

internal object TraceSignals {
    val tracks = listOf(
        listOf(TraceSignal("rpm", "RPM", "RPM", ""), TraceSignal("speed_kph", "Velocidad", "Speed", "km/h")),
        listOf(TraceSignal("iat_C", "Admisión", "Intake", "°C"), TraceSignal("coolant_C", "Refrigerante", "Coolant", "°C"),
            TraceSignal("ignition_temperature_correction_deg", "Ret. temp.", "Temp. retard", "°")),
        listOf(TraceSignal("advance_deg", "Avance", "Ignition", "°", fixedMax = 41f),
            TraceSignal("oxygen_voltage_V", "Lambda", "Lambda", "V", fixedMax = 1f)) +
            (1..4).map { TraceSignal("knock_channel_${it}_deg", "Ret. $it", "Ret. $it", "°", knockChannel = it) },
        listOf(TraceSignal("bypass_pct", "Boost", "Boost", "%"), TraceSignal("load_raw", "Carga", "Load", "/255"),
            TraceSignal("map_kpa", "MAP", "MAP", "kPa"), TraceSignal("throttle_pct", "Acelerador", "Throttle", "%"),
            TraceSignal("maf_g_s", "MAF", "MAF", "g/s"), TraceSignal("injector_duty_pct", "Inyección", "Injection", "%")),
    )
    val all = tracks.flatten()
}

internal data class TraceColumn(val values: FloatArray, val min: Float, val max: Float) {
    val available get() = min.isFinite()
}

internal data class CsvTrace(val times: DoubleArray, val columns: List<TraceColumn>, val skipped: Int) {
    val duration get() = times.last()
    // Keep all cylinders comparable across the entire log, including while zooming.
    val knockCeiling = TraceSignals.all.indices
        .filter { TraceSignals.all[it].knockChannel != null && columns[it].available }
        .fold(12f) { ceiling, i -> maxOf(ceiling, columns[i].max) }

    fun nearest(time: Double): Int {
        val i = times.binarySearch(time)
        if (i >= 0) return i
        val right = (-i - 1).coerceIn(0, times.lastIndex)
        val left = (right - 1).coerceAtLeast(0)
        return if (abs(times[left] - time) <= abs(times[right] - time)) left else right
    }

    companion object {
        /** Enforce the limit while reading, including providers with unknown file size. */
        fun readStream(input: InputStream, byteLimit: Long = 64L * 1024 * 1024): CsvTrace {
            require(byteLimit > 0)
            val bounded = object : FilterInputStream(input) {
                var total = 0L
                fun counted(count: Int) {
                    if (count > 0) total += count
                    if (total > byteLimit) throw IOException(tr("El CSV supera el tamaño permitido", "CSV exceeds the size limit"))
                }
                override fun read(): Int = `in`.read().also { if (it >= 0) counted(1) }
                override fun read(buffer: ByteArray, offset: Int, length: Int): Int =
                    `in`.read(buffer, offset, length).also { counted(it) }
            }
            return read(bounded.reader(Charsets.UTF_8))
        }

        /** Streaming RFC4180 records, including quoted commas, escaped quotes and newlines. */
        private fun record(reader: BufferedReader): List<String>? {
            val cells = ArrayList<String>()
            val cell = StringBuilder()
            var quoted = false
            var count = 0
            while (true) {
                if (Thread.currentThread().isInterrupted) throw InterruptedException()
                val n = reader.read()
                if (n < 0) {
                    require(!quoted) { "CSV: unterminated quote" }
                    if (count == 0) return null
                    cells.add(cell.toString())
                    return cells
                }
                require(++count <= 1_048_576) { "CSV: record too large" }
                val c = n.toChar()
                when {
                    c == '"' -> {
                        if (quoted) {
                            reader.mark(1)
                            if (reader.read() == '"'.code) cell.append('"')
                            else { quoted = false; reader.reset() }
                        } else { require(cell.isEmpty()) { "CSV: unexpected quote" }; quoted = true }
                    }
                    !quoted && c == ',' -> { cells.add(cell.toString()); cell.setLength(0) }
                    !quoted && (c == '\n' || c == '\r') -> {
                        if (c == '\r') { reader.mark(1); if (reader.read() != '\n'.code) reader.reset() }
                        cells.add(cell.toString())
                        return cells
                    }
                    else -> cell.append(c)
                }
            }
        }

        fun read(input: Reader): CsvTrace {
            val reader = input.buffered()
            val header = record(reader)?.map { it.trim().removePrefix("\uFEFF") }
                ?: throw IllegalArgumentException(tr("CSV vacío", "Empty CSV"))
            val timeIndex = header.indexOfFirst { it.equals("Time", true) }
            val utcIndex = header.indexOf("utc")
            require(timeIndex >= 0 || utcIndex >= 0) { tr("Falta la columna Time o utc", "Missing Time or utc column") }
            val indices = TraceSignals.all.map { header.indexOf(it.key) }
            val familyIndex = header.indexOf("ecu_family")
            val scaledIndex = header.indexOf("scaled_load_raw")
            val loadIndex = TraceSignals.all.indexOfFirst { it.key == "load_raw" }
            val times = ArrayList<Double>()
            val rows = ArrayList<FloatArray>()
            var origin: Double? = null
            var skipped = 0
            fun cell(row: List<String>, index: Int) = row.getOrNull(index)?.trim().orEmpty()
            while (true) {
                val row = record(reader) ?: break
                if (row.all { it.isBlank() }) continue
                val t = if (timeIndex >= 0) cell(row, timeIndex).toDoubleOrNull() else runCatching {
                    val instant = Instant.parse(cell(row, utcIndex))
                    instant.epochSecond + instant.nano / 1e9
                }.getOrNull()
                if (row.size != header.size || t == null || !t.isFinite() || (origin != null && t - origin < times.last())) {
                    skipped++; continue
                }
                require(rows.size < 200_000) { tr("El CSV supera 200.000 muestras", "CSV exceeds 200,000 samples") }
                if (origin == null) origin = t
                times.add(t - origin)
                val values = FloatArray(indices.size) { i ->
                    cell(row, indices[i]).toFloatOrNull()?.takeIf { it.isFinite() } ?: Float.NaN
                }
                // SIM4LE historical load_raw is a different 16-bit quantity.
                if (cell(row, familyIndex).equals("SIM4LE", true) || cell(row, scaledIndex).isNotEmpty()) {
                    values[loadIndex] = cell(row, scaledIndex).toFloatOrNull()?.takeIf { it.isFinite() } ?: Float.NaN
                }
                if (values[loadIndex] !in 0f..255f) values[loadIndex] = Float.NaN
                rows.add(values)
            }
            require(rows.isNotEmpty()) { tr("No hay muestras válidas", "No valid samples") }
            val columns = indices.indices.map { i ->
                val values = FloatArray(rows.size) { rows[it][i] }
                var min = Float.POSITIVE_INFINITY
                var max = Float.NEGATIVE_INFINITY
                for (value in values) if (value.isFinite()) { min = minOf(min, value); max = maxOf(max, value) }
                TraceColumn(values, min, max)
            }
            require(columns.any { it.available }) { tr("No hay señales compatibles", "No compatible signals") }
            return CsvTrace(times.toDoubleArray(), columns, skipped)
        }
    }
}

/** All tracks share a time viewport; the cursor stays at its centre. */
internal class TraceViewport(val duration: Double) {
    val fullSpan = duration.coerceAtLeast(1.0)
    var span = fullSpan
        private set
    var center = duration / 2
        private set
    val start get() = center - span / 2
    fun pan(seconds: Double) { center = (center + seconds).coerceIn(0.0, duration) }
    fun zoom(factor: Double) {
        if (factor.isFinite() && factor > 0) span = (span / factor).coerceIn(minOf(0.25, fullSpan), fullSpan)
    }
    fun reset() { span = fullSpan; center = duration / 2 }
}
