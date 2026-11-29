"""Brief ME2.1/M111 fault labels; not a diagnosis of the failed component.

Source: Mercedes Diagnostic Manual, Engines 10/01, section 9.2, 11/10–20.
https://www.mercedes-bulgaria.com/Download/repairs/Diagnostic/Engines/ME%20Sequential%20Multiport%20Fuel%20InjectionIgnition%20System%2C%20ME-SFI/Engine%20111%20as%20of%2008-96.pdf
Never apply Mercedes-specific P0 meanings
(e.g. P0806) to the SIM4LE generic-OBD fault reader.
"""
try:
    from .dashboard_i18n import tr
    from .sim4le_fault_descriptions import SIM4LE_DESCRIPTIONS
except ImportError:
    from dashboard_i18n import tr
    from sim4le_fault_descriptions import SIM4LE_DESCRIPTIONS

DESCRIPTIONS = {
    "P0100": ("Señal del caudalímetro", "MAF signal"),
    "P0105": ("Sensor de presión de admisión", "Intake pressure sensor"),
    "P0110": ("Sensor de temperatura de admisión", "Intake temperature sensor"),
    "P0115": ("Sensor de temperatura del refrigerante", "Coolant temperature sensor"),
    "P0120": ("Sensor de posición del acelerador", "Throttle position sensor"),
    "P0130": ("Señal lambda antes del catalizador", "Upstream oxygen sensor signal"),
    "P0133": ("Respuesta lenta de lambda anterior", "Slow upstream oxygen response"),
    "P0135": ("Calentador de lambda anterior", "Upstream oxygen heater"),
    "P0136": ("Señal lambda después del catalizador", "Downstream oxygen sensor signal"),
    "P0141": ("Calentador de lambda posterior", "Downstream oxygen heater"),
    "P0170": ("Adaptación de mezcla fuera de límites", "Fuel adaptation outside limits"),
    "P0243": ("Actuador de bypass del compresor", "Supercharger bypass actuator"),
    "P0300": ("Fallos de combustión múltiples", "Multiple misfires"),
    "P0325": ("Sensor de picado delantero", "Front knock sensor"),
    "P0335": ("Señal del sensor de cigüeñal", "Crankshaft sensor signal"),
    "P0341": ("Señal del sensor de árbol de levas", "Camshaft sensor signal"),
    "P0370": ("Desfase entre levas y cigüeñal", "Cam/crank timing mismatch"),
    "P0400": ("Funcionamiento de recirculación EGR", "EGR operation"),
    "P0410": ("Funcionamiento de aire secundario", "Secondary air operation"),
    "P0422": ("Eficacia insuficiente del catalizador", "Insufficient catalyst efficiency"),
    "P0440": ("Funcionamiento del sistema EVAP", "EVAP operation"),
    "P0441": ("Caudal de purga EVAP incorrecto", "Incorrect EVAP purge flow"),
    "P0442": ("Fuga pequeña en EVAP", "Small EVAP leak"),
    "P0443": ("Circuito de válvula de purga EVAP", "EVAP purge valve circuit"),
    "P0446": ("Válvula de cierre del cánister", "Canister shutoff valve"),
    "P0450": ("Sensor de presión del depósito", "Fuel tank pressure sensor"),
    "P0455": ("Fuga grande en EVAP", "Large EVAP leak"),
    "P0460": ("Señal de nivel de combustible baja", "Low fuel level signal"),
    "P0500": ("Señal de velocidad del vehículo", "Vehicle speed signal"),
    "P0507": ("Ralentí superior al esperado", "Idle speed too high"),
    "P0560": ("Alimentación eléctrica de la ECU", "ECU supply voltage"),
    "P0565": ("Mando del control de crucero", "Cruise control switch"),
    "P0600": ("Comunicación CAN con ESP", "ESP CAN communication"),
    "P0604": ("Memoria RAM de la ECU", "ECU RAM"),
    "P0605": ("Memoria ROM de la ECU", "ECU ROM"),
    "P0700": ("Avería comunicada por la caja", "Transmission reported fault"),
    "P0702": ("Sistema eléctrico de la caja", "Transmission electrical system"),
    "P0715": ("Sensor de velocidad de entrada de caja", "Transmission input speed sensor"),
    "P0720": ("Sensor de velocidad de salida de caja", "Transmission output speed sensor"),
    "P0730": ("Relación de transmisión incorrecta", "Incorrect transmission ratio"),
    "P0740": ("Bloqueo del convertidor de par", "Torque converter lockup"),
    "P0743": ("Circuito de bloqueo del convertidor", "Converter lockup circuit"),
    "P0748": ("Circuito de regulación de presión de caja", "Transmission pressure control circuit"),
    "P0753": ("Circuito de electroválvula A de caja", "Transmission solenoid A circuit"),
    "P0758": ("Circuito de electroválvula B de caja", "Transmission solenoid B circuit"),
    "P0763": ("Circuito de electroválvula C de caja", "Transmission solenoid C circuit"),
    "P0801": ("Electroventilador de refrigeración", "Cooling fan"),
    "P0803": ("Funcionamiento del compresor / bypass", "Supercharger / bypass operation"),
    "P0805": ("Etapa de potencia del actuador de bypass", "Bypass actuator output stage"),
    "P0806": ("Embrague electromagnético del compresor", "Supercharger electromagnetic clutch"),
    "P0809": ("Desfase entre levas y cigüeñal", "Cam/crank timing mismatch"),
    "P0811": ("Comunicación CAN con contacto electrónico", "Electronic ignition switch CAN"),
    "P1163": ("Interruptor de nivel de aceite", "Oil level switch"),
    "P1181": ("Funcionamiento del electroventilador", "Cooling fan operation"),
    "P1182": ("Relé de arranque", "Starter relay"),
    "P1186": ("Corte de combustible de seguridad", "Safety fuel cutoff"),
    "P1235": ("Etapa de potencia del actuador de bypass", "Bypass actuator output stage"),
    "P1236": ("Embrague electromagnético del compresor", "Supercharger electromagnetic clutch"),
    "P1386": ("Regulación de picado en el límite", "Knock regulation at limit"),
    "P1400": ("Válvula de control EGR", "EGR control valve"),
    "P1420": ("Válvula de aire secundario", "Secondary air valve"),
    "P1453": ("Relé de aire secundario", "Secondary air relay"),
    "P1481": ("Presión excesiva del aire acondicionado", "Excessive A/C pressure"),
    "P1519": ("Funcionamiento del ajuste de levas", "Camshaft adjustment operation"),
    "P1525": ("Circuito del solenoide de ajuste de levas", "Camshaft adjustment solenoid circuit"),
    "P1542": ("Sensor del pedal del acelerador", "Accelerator pedal sensor"),
    "P1551": ("Salida de desconexión del compresor A/C", "A/C compressor cutoff output"),
    "P1570": ("Autorización de arranque / comunicación DAS", "Start authorization / DAS communication"),
    "P1580": ("Actuador de la mariposa de aceleración", "Throttle actuator"),
    "P1584": ("Interruptor de luces de freno", "Brake light switch"),
    "P1603": ("Comunicación CAN con contacto electrónico", "Electronic ignition switch CAN"),
    "P1605": ("Señal de detección de firme irregular", "Rough road detection signal"),
    "P1642": ("Codificación de caja incorrecta en ECU", "Incorrect ECU transmission coding"),
    "P1643": ("Codificación de caja / comunicación CAN", "Transmission coding / CAN communication"),
    "P1644": ("Tensión baja en la unidad de la caja", "Low transmission module voltage"),
    "P1681": ("Señal de colisión no plausible", "Implausible crash signal"),
    "P1747": ("Comunicación CAN de caja / cuadro", "Transmission / instrument cluster CAN"),
    "P0201": ("Circuito del inyector 1", "Injector 1 circuit"),
    "P0301": ("Fallo de combustión en cilindro 1", "Cylinder 1 misfire"),
    "P0202": ("Circuito del inyector 2", "Injector 2 circuit"),
    "P0302": ("Fallo de combustión en cilindro 2", "Cylinder 2 misfire"),
    "P0203": ("Circuito del inyector 3", "Injector 3 circuit"),
    "P0303": ("Fallo de combustión en cilindro 3", "Cylinder 3 misfire"),
    "P0204": ("Circuito del inyector 4", "Injector 4 circuit"),
    "P0304": ("Fallo de combustión en cilindro 4", "Cylinder 4 misfire"),
}


def fault_description(code, scope=None):
    if scope == "confirmed_obd":
        labels = SIM4LE_DESCRIPTIONS.get(code)
        return tr(*labels) if labels else tr("Descripción SIM4LE no documentada", "SIM4LE description not documented")
    labels = DESCRIPTIONS.get(code)
    return tr(*labels) if labels else tr("Descripción ME2.1 no documentada", "ME2.1 description not documented")

