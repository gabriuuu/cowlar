# Guion de exposición — Predefensa Cowlar

Exposición a tres voces · duración aproximada: 10 a 11 minutos · tiempos orientativos, ajústalos a lo que pida la institución.

## Reparto

| Parte | Diapositivas | Quién | Tiempo |
| :--- | :--- | :--- | :--- |
| 1. Presentación del problema | 1, 2 y 3 | **María Doménica** | 3:00 |
| 2. Diseño técnico y costos | 4 y 5 | **Carlos** | 3:30 |
| 3. Software, avance y cierre | 6 y 7 | **Aidan** | 4:00 |

> Cambien el reparto si prefieren, pero cada persona debe conocer a fondo la parte de las otras dos, porque el jurado puede preguntar a cualquiera.

---

### Diapositiva 1 · Portada (María Doménica, 0:30)
«Buenos días. Somos Aidan Gonzales, Carlos Rodríguez y María Doménica Orellana, estudiantes de Tercero de Bachillerato en Mecatrónica de la Unidad Educativa Técnico Salesiano Yanuncay. Hoy presentamos **Cowlar**, un collar inteligente para vacas lecheras que permite saber dónde están y qué están haciendo, incluso en potreros sin internet.»

### Diapositiva 2 · El problema (María Doménica, 1:15)
«En la ganadería de la Sierra, gran parte del monitoreo se hace a pie o a caballo. Eso tiene cuatro consecuencias.

Primero, una vaca que cae, se enreda en alambre o se aísla puede pasar horas sin que nadie lo note. Segundo, el extravío y el abigeato causan pérdidas económicas directas. Tercero, los potreros no tienen Wi-Fi ni cobertura celular confiable, y los rastreadores con tarjeta SIM cobran cada mes, algo difícil de pagar para un ganadero pequeño. Y cuarto, hoy no se mide el tiempo de pastoreo y de rumia, que son señales de la salud del animal.»

*Transición: «Con esto claro, pasamos a qué queremos lograr.» (nota: María Doménica sigue con la diapositiva 3, o pueden ceder el paso si ajustan el reparto).*

### Diapositiva 3 · Objetivos (María Doménica, 1:15)
«Nuestro objetivo general es diseñar un collar inteligente que integre un acelerómetro y un módulo LoRa, para transmitir la ubicación y detectar cambios de comportamiento en vacas lecheras.

Para lograrlo tenemos cuatro objetivos específicos: investigar el comportamiento del ganado y qué parámetros medir, seleccionar componentes seguros y con buena autonomía, construir y programar el prototipo con enlace LoRa a 915 MHz, y probarlo con vacas en campo real.»

*Transición: «Carlos les explica cómo funciona el sistema.»*

### Diapositiva 4 · Arquitectura (Carlos, 2:00)
«El sistema tiene cinco etapas. La primera es el collar: una placa Heltec ESP32 LoRa 32 V4, que ya trae GPS integrado, más un acelerómetro ADXL345 que mide la inclinación y el movimiento del cuello.

La segunda es el enlace LoRa a 915 MHz, una tecnología de radio de largo alcance que no necesita internet ni cobertura celular en el potrero.

La tercera es el gateway, un Heltec HT-M7603, que se ubica en la casa de la hacienda y recibe los datos de los collares. La cuarta es The Things Network, la red LoRaWAN que recibe esos datos, y la quinta es nuestra aplicación Cowlar, donde se ven el mapa y las alertas.

**[Completar con lo que decidan sobre el tramo final: cómo funciona cuando la casa tampoco tiene internet. Esa es la pregunta más probable del jurado.]**»

### Diapositiva 5 · Componentes y costos (Carlos, 1:30)
«Esta es la lista de componentes. Lo más costoso es el gateway, con US$135.50, y las tres placas con GPS, que suman US$119.97. Es decir, entre los dos son cerca del 86 % del gasto. El resto son el acelerómetro, la batería, el filamento para imprimir la carcasa en PETG, la tornillería y la correa de nylon.

El total estimado es de US$296.72. **[Si el presupuesto inicial aprobado era de unos US$250, expliquen aquí la diferencia: el gateway es el componente que más pesa.]**»

*Transición: «Aidan nos muestra el software y cómo vamos.»*

### Diapositiva 6 · Software Cowlar (Aidan, 1:45)
«Cowlar es una aplicación web que desarrollamos para ver los datos. Muestra un mapa en vivo del potrero, una geocerca de 100 por 100 metros que genera una alerta cuando el animal sale, y avisos de batería baja.

Con el acelerómetro calculamos el ángulo del cuello. Si la cabeza está agachada por debajo de −22 grados, lo clasificamos como pastando. Entre −18 y 15 grados con vibración rítmica, como rumia. Sin movimiento, reposo, y con más de 0.7 g, caminando o agitada.

Estos umbrales son una propuesta inicial, y los vamos a validar con datos reales de campo.»

### Diapositiva 7 · Avance y siguientes pasos (Aidan, 2:15)
«Hasta ahora **[completar: qué ya funciona, por ejemplo la lectura del acelerómetro y del GPS, el enlace LoRa, la carcasa]**. Estos son los resultados que tenemos: **[leer la tabla: alcance, autonomía medida, estado de la carcasa]**.

Los siguientes pasos son la prueba en el potrero en marzo y la defensa final en mayo.

*Cierre, todos juntos o Aidan:* «Con Cowlar queremos demostrar que se puede monitorear ganado en el campo con tecnología accesible y sin pagar mensualidades de datos. Gracias. Quedamos atentos a sus preguntas.»»

---

## Preguntas probables del jurado

- **¿Cómo funciona sin internet?** El collar y el gateway se comunican por radio, sin internet. La parte que sube los datos a TTN sí necesita internet en la casa. Definan y practiquen su respuesta, y confirmen si el gateway puede enviar a un servidor local por MQTT.
- **¿Por qué LoRa y no GSM o SIM?** LoRa llega lejos con muy poco consumo y no tiene costo mensual de datos.
- **¿Cuánto dura la batería?** Su propuesta estima unos 60 días con modo de sueño profundo, pero es un cálculo teórico. Si ya midieron la autonomía, digan esa cifra y aclaren cómo la midieron.
- **¿Cómo validan que clasifica bien pastoreo y rumia?** Los umbrales son propuestos. Se validan comparando con la observación directa de las vacas durante la prueba de campo.
- **¿Por qué el presupuesto pasó de lo previsto?** Expliquen qué componente lo causó y qué patrocinio o ajuste lo cubre.
- **¿Qué pasa si el collar se moja o se golpea?** La carcasa es de PETG con junta de silicona y tornillos inoxidables. Aclaren si ya la imprimieron y probaron.

## Consejos para exponer

- Ensayen con cronómetro al menos dos veces, y repartan las transiciones para que ninguno se quede esperando.
- Si hacen una demostración con la aplicación en modo simulación, avisen al jurado que son datos simulados. Usen datos reales solo cuando los tengan.
- No lean las diapositivas. Miren al jurado y usen las diapositivas como apoyo.
- Lleven el collar y el gateway físicos, aunque el prototipo esté en protoboard.
- Tengan una copia de la presentación en PDF por si falla la conexión.
