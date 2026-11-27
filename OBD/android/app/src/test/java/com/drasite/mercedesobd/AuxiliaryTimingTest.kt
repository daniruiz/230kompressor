package com.drasite.mercedesobd

import org.junit.Assert.*
import org.junit.Test

class AuxiliaryTimingTest {
    private class Adapter : Wire {
        val commands = mutableListOf<String>()
        var timeout = false
        var rejectSuffix = false
        override fun close() {}
        override fun exchange(command: String, timeoutMs: Long, timing: ExchangeTiming): String {
            commands.add(command)
            if (command.startsWith("23")) {
                if (timeout) throw LinkTimeout("lost prompt")
                if (rejectSuffix && command.endsWith(" 1")) return "?"
                return "63009C0C0000"
            }
            return "OK"
        }
    }

    private fun reader(adapter: Adapter): Elm {
        val log = object : Events { override fun event(type: String, vararg values: Pair<String, Any?>) {} }
        val elm = Elm(adapter, log, pause = {}, now = { 1000L })
        for ((name, value) in listOf("p3" to true, "p3Ms" to 25L, "p4" to true, "gap" to 0L)) {
            Elm::class.java.getDeclaredField(name).apply { isAccessible = true }.set(elm, value)
        }
        return elm
    }

    @Test fun auxiliaryReadPreservesGroupTiming() {
        val adapter = Adapter()
        val elm = reader(adapter)
        elm.query("23009C0C")
        elm.query("2A0101")
        assertEquals(listOf("STPTRQ 60", "23009C0C 1", "STPTRQ 25", "2A0101 1"), adapter.commands)
    }

    @Test fun timeoutDoesNotSendMoreCommands() {
        val adapter = Adapter().apply { timeout = true }
        val elm = reader(adapter)
        try { elm.query("23009C0C"); fail("timeout expected") } catch (_: LinkTimeout) {}
        assertEquals(listOf("STPTRQ 60", "23009C0C 1"), adapter.commands)
    }

    @Test fun rejectionKeepsConservativeFallback() {
        val adapter = Adapter().apply { rejectSuffix = true }
        val elm = reader(adapter)
        elm.query("23009C0C")
        assertFalse(elm.fast)
        assertFalse(adapter.commands.contains("STPTRQ 25"))
        assertTrue(adapter.commands.contains("STIP4 5"))
    }
}
