package com.drasite.mercedesobd

import org.junit.Assert.*
import org.junit.Test

class Sim4leFaultDescriptionsTest {
    @Test fun knownCodesAreSeparateFromNativeIdsAndMe21() {
        val unknown = Sim4leFaultDescriptions.description("PFFFF")
        for (code in listOf("P0123", "P0243", "P0244", "P0638", "P0171", "P0705")) {
            assertNotEquals(unknown, Sim4leFaultDescriptions.description(code))
        }
        assertEquals(unknown, Sim4leFaultDescriptions.description("P2038"))
        assertEquals(unknown, Sim4leFaultDescriptions.description("P0806"))
        assertNotEquals(Me21FaultDescriptions.description("P0243", null),
            Sim4leFaultDescriptions.description("P0243"))
    }
}
