package com.drasite.mercedesobd

import org.junit.Assert.*
import org.junit.Test

class MapSelectionTest {
    @Test fun selectionPriorityAndColdOverride() {
        for (b in listOf(0, 2)) for (c in listOf(0, 128)) for (d in listOf(0, 1)) {
            val value = MapSelection(1, b, c, d)
            assertEquals(1, value.bank)
            assertEquals(if (d == 1) 1 else 2, value.ignition)
            assertEquals(if (b == 0) 3 else if (c == 128) 2 else 1, value.fuel)
        }
        assertEquals(1, MapSelection(12, 0, 128, 0, true).fuel)
        assertEquals(2, MapSelection(12, 2, 128, 0, true).fuel)
        assertEquals(2, MapSelection(12, 0, 0, 0).bank)
        assertNull(MapSelection(13, 0, 0, 0).bank)
        assertNull(FuelCorrections.fromMeasurements(CorrectionMeasurements()).maps)
    }
}
