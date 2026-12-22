package com.drasite.mercedesobd

import org.junit.Assert.*
import org.junit.Test

class CsvTraceTest {
    @Test fun knockScaleUsesOnlyCylinderPeaksAndPreservesMeasuredExtrema() {
        val csv = "Time,advance_deg,knock_channel_1_deg,knock_channel_4_deg\n0,35,3,0\n"
        assertEquals(12f, CsvTrace.read(csv.reader()).knockCeiling)
        val trace = CsvTrace.read((csv + "1,30,6,14.25\n").reader())
        assertEquals(14.25f, trace.knockCeiling)
        assertEquals(3f, column(trace, "knock_channel_1_deg").min)
        assertEquals(6f, column(trace, "knock_channel_1_deg").max)
    }

    @Test fun readsProviderStreamsAndRejectsOversizedUnknownLengthStreams() {
        val bytes = "Time,rpm\n0,1000\n".toByteArray()
        // Providers need not implement available(), seeking or file-length metadata.
        val source = object : java.io.ByteArrayInputStream(bytes) { override fun available() = 0 }
        source.use { assertEquals(1000f, column(CsvTrace.readStream(it), "rpm").max) }
        bytes.inputStream().use { assertEquals(0.0, CsvTrace.readStream(it, bytes.size.toLong()).duration, 0.0) }
        try {
            bytes.inputStream().use { CsvTrace.readStream(it, bytes.size.toLong() - 1) }
            fail("Oversized provider stream accepted")
        } catch (_: java.io.IOException) {}
    }

    private fun column(trace: CsvTrace, key: String) = trace.columns[TraceSignals.all.indexOfFirst { it.key == key }]

    @Test fun readsRealExporterFormatAndKeepsMissingValuesAsGaps() {
        val csv = CsvLog.row(CsvLog.fields) +
            CsvLog.sampleRow(mapOf("rpm" to 1000, "coolant_C" to 80, "oxygen_voltage_V" to .8, "maf_g_s" to 12.5), 1000) +
            CsvLog.sampleRow(mapOf("rpm" to 6000, "oxygen_voltage_V" to .1, "maf_g_s" to 180.5), 2000)
        val trace = CsvTrace.read(csv.reader())
        assertArrayEquals(doubleArrayOf(0.0, 1.0), trace.times, 0.0)
        assertEquals(6000f, column(trace, "rpm").max)
        assertEquals(1000f, column(trace, "rpm").min)
        assertEquals(180.5f, column(trace, "maf_g_s").max)
        assertEquals(12.5f, column(trace, "maf_g_s").min)
        assertTrue(column(trace, "coolant_C").values[1].isNaN())
        assertFalse(column(trace, "map_kpa").available)
    }

    @Test fun sim4leLoadUsesByteScaleNotHistoricalWord() {
        val trace = CsvTrace.read(("Time,ecu_family,load_raw,scaled_load_raw,rpm\n" +
            "0,SIM4LE,46000,200,1000\n1,SIM4LE,50000,,2000\n2,ME2.1,180,,3000\n").reader())
        assertEquals(200f, column(trace, "load_raw").values[0])
        assertTrue(column(trace, "load_raw").values[1].isNaN())
        assertEquals(180f, column(trace, "load_raw").values[2])
    }

    @Test fun readsQuotedMultilineBomUtcAndSkipsInvalidRows() {
        val csv = "\uFEFFutc,rpm,note\r\n" +
            "2026-11-30T12:00:00+00:00,900,\"one,\"\"two\"\"\nthree\"\r\n" +
            "invalid,2000,x\r\n2026-11-30T12:00:02+00:00,NaN,x\r\n" +
            "2026-11-30T12:00:01+00:00,3000,x\r\n"
        val trace = CsvTrace.read(csv.reader())
        assertArrayEquals(doubleArrayOf(0.0, 2.0), trace.times, 0.0)
        assertEquals(2, trace.skipped)
        assertEquals(900f, column(trace, "rpm").max)
        assertTrue(column(trace, "rpm").values[1].isNaN())
    }

    @Test fun nearestSampleAndViewportBoundaries() {
        val trace = CsvTrace.read("Time,rpm\n0,800\n1,1200\n4,2000\n".reader())
        assertEquals(1, trace.nearest(2.0))
        assertEquals(2, trace.nearest(3.5))
        assertEquals(0, trace.nearest(-10.0))
        val viewport = TraceViewport(trace.duration)
        viewport.zoom(4.0)
        assertEquals(1.0, viewport.span, 0.0)
        viewport.pan(100.0)
        assertEquals(4.0, viewport.center, 0.0)
        viewport.pan(-100.0)
        assertEquals(0.0, viewport.center, 0.0)
        viewport.zoom(Double.NaN)
        assertEquals(1.0, viewport.span, 0.0)
        viewport.reset()
        assertEquals(2.0, viewport.center, 0.0)
    }

    @Test fun acceptsSingleSampleAndRejectsUnusableCsv() {
        assertEquals(0.0, CsvTrace.read("Time,rpm\n10,1000\n".reader()).duration, 0.0)
        for (csv in listOf("", "rpm\n1000\n", "Time,rpm\n0,NaN\n", "Time,rpm\n0,\"1000")) {
            try { CsvTrace.read(csv.reader()); fail("Invalid CSV accepted") } catch (_: IllegalArgumentException) {}
        }
    }
}
