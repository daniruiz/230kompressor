package com.drasite.mercedesobd

import org.junit.Assert.*
import org.junit.Test

class Sim4le5114Test {
    @Test fun realShortFrameKeepsMissingFieldsAbsent() {
        val reply = "80F101AD61018D5F94005F115A112F03E0011CBE1C4943340219313C9D001A750A9E520959000064000200808080802FFE3FF90000D2FFC4FAD6FC00475EF9011A0E24039A1900000000010459303089140070FD3E002100A30062038031046B193158004A160F1415701700060A85E6F00CFF00080000FB046DFF0405D7FE8EF164FE6C00DF00000000000000000000E8600000006460010017035B02700DF40E00000063318204021500000000000000B9"
        val payload = Sim4leKwp.positive(reply, "2101", "6101", 173)
        val sample = Sim4leDecoder.decode(payload)
        assertEquals(171, sample.ecuRaw.size)
        val fields = Sim4leLog.snapshotFields(sample)
        assertNull(fields["bypass_pot1_raw"])
        assertNull(fields["bypass_pot2_raw"])
        for (i in 171..177) assertFalse(fields.containsKey("sim4le_2101_byte_${i.toString().padStart(3, '0')}"))
        for (bad in listOf(payload.dropLast(1).toByteArray(), payload + byteArrayOf(0))) {
            try {
                Sim4leDecoder.decode(bad)
                fail("Unexpected length must be rejected")
            } catch (_: DiagnosticException) {}
        }
    }
}
