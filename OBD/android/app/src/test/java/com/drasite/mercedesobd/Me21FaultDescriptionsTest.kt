package com.drasite.mercedesobd

import org.junit.Assert.*
import org.junit.Test

class Me21FaultDescriptionsTest {
    @Test fun descriptionsRespectEcuScopeAndUnknownCodes() {
        assertNotNull(Me21FaultDescriptions.description("P0806", null))
        assertNull(Me21FaultDescriptions.description("P0806", "confirmed_obd"))
        assertNotEquals(Me21FaultDescriptions.description("P0806", null),
            Me21FaultDescriptions.description("P1999", null))
        assertEquals(Me21FaultDescriptions.description("P1999", null),
            Me21FaultDescriptions.description("PFFFF", null))
    }
}
