/*
 =====================================================================================
   PROYECTO DE GRADO: COWLAR — NODO TRANSMISOR (COLLAR BOVINO)
   Hardware: Heltec ESP32 LoRa 32 V4 / Wireless Tracker [ESP32-S3 + SX1262 915MHz]
   Sensores: GNSS Quectel L76K (Integrado) + Acelerómetro ADXL345 (GY-291 de Plexylab)
   Red: LoRaWAN 915 MHz (US915) -> Gateway Heltec HT-M7603 -> The Things Network (TTN)
   Alimentación: Batería Li-Ion 1S 3.7V (18650 3000mAh) con Deep Sleep
 =====================================================================================
*/

#include <Arduino.h>
#include <Wire.h>
#include <TinyGPS++.h>
#include <HardwareSerial.h>

// Librería oficial de Heltec para ESP32
#include "LoRaWan_APP.h"

// -----------------------------------------------------------------------------------
// 1. SELECCIÓN DE SENSORES Y ASIGNACIÓN DE PINES
// -----------------------------------------------------------------------------------
// Sensor de aceleración: true = ADXL345 (Plexylab GY-291), false = MPU-6050
#define USE_ADXL345     true

// Pines I2C para el Acelerómetro (SDA y SCL)
#define I2C_SDA_PIN     41
#define I2C_SCL_PIN     42

// Direcciones I2C
#define ADXL345_ADDR    0x53  // Módulo ADXL345 (GY-291 con SDO conectado a GND)
#define MPU6050_ADDR    0x68  // Dirección alternativa MPU-6050

// Registros de control ADXL345
#define ADXL345_POWER_CTL   0x2D
#define ADXL345_DATA_FORMAT 0x31
#define ADXL345_DATAX0      0x32

// Pines UART para el Módulo GNSS / GPS L76K en Heltec WiFi LoRa 32 V4
// Conector SH1.25-8Pin integrado: RX=39 (desde TX del GPS), TX=38 (hacia RX del GPS), CTRL=36
#define GPS_RX_PIN      39
#define GPS_TX_PIN      38
#define VGNSS_CTRL_PIN  36  // LOW activa alimentación 3.3V del GNSS L76K
#define GPS_BAUDRATE    9600

// Pin de lectura de Batería (Divisor resistivo interno Heltec V4)
#define BATTERY_PIN     1
#define ADC_CTRL_PIN    37  // Control del divisor de batería en Heltec V3/V4

// Intervalo entre envíos en milisegundos:
// - 20000 ms (20 seg) para pruebas de prototipo en mesa
// - 600000 ms (10 min) recomendado para operación real en potrero
uint32_t appTxDutyCycle = 20000;

// -----------------------------------------------------------------------------------
// 2. PARÁMETROS LORAWAN / THE THINGS NETWORK (TTN) - US915
// IMPORTANTE: Reemplaza estos 3 arreglos con los de TU dispositivo en la consola TTN
// -----------------------------------------------------------------------------------
uint8_t devEui[] = { 0x70, 0xB3, 0xD5, 0x7E, 0xD0, 0x05, 0xAB, 0xCD };
uint8_t appEui[] = { 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 };
uint8_t appKey[] = { 0x2B, 0x7E, 0x15, 0x16, 0x28, 0xAE, 0xD2, 0xA6, 0xAB, 0xF7, 0x15, 0x88, 0x09, 0xCF, 0x4F, 0x3C };

// Claves ABP requeridas por la librería Heltec aunque uses OTAA (no modificar si usas OTAA)
uint8_t nwkSKey[] = { 0x15, 0xb1, 0xd0, 0xef, 0xa4, 0x63, 0xdf, 0xbe, 0x3d, 0x11, 0x18, 0x1e, 0x1e, 0xc7, 0xda, 0x85 };
uint8_t appSKey[] = { 0xd7, 0x2c, 0x78, 0x75, 0x8c, 0xdc, 0xca, 0xbf, 0x55, 0xee, 0x4a, 0x77, 0x8d, 0x16, 0xef, 0x67 };
uint32_t devAddr = (uint32_t)0x007e6ae1;

// Sub-banda 2 (FSB 2) para TTN en US915 (Canales 8 a 15 -> 0xFF00)
uint16_t userChannelsMask[6] = { 0xFF00, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000 };

// Parámetros de radiofrecuencia LoRaWAN (seleccionar US915 en Herramientas -> LoRaWan Region)
LoRaMacRegion_t loraWanRegion = ACTIVE_REGION;
DeviceClass_t  loraWanClass = CLASS_A;
bool overTheAirActivation = true;
bool loraWanAdr = true;
bool isTxConfirmed = false;
uint8_t appPort = 1;
uint8_t confirmedNbTrials = 4;

// Objetos globales
TinyGPSPlus gps;
HardwareSerial gpsSerial(1);

// Variables de telemetría a transmitir
int32_t  telemetry_lat = -324500;   // lat * 1e6
int32_t  telemetry_lng = -78452000; // lng * 1e6
int16_t  telemetry_pitch = 0;       // pitch * 10
int16_t  telemetry_roll = 0;        // roll * 10
uint8_t  telemetry_motion = 0;      // motion * 100
uint8_t  telemetry_battery = 0;     // voltage * 50

// -----------------------------------------------------------------------------------
// 3. LECTURA DEL ACELERÓMETRO (ADXL345 DE PLEXYLAB O MPU-6050)
// -----------------------------------------------------------------------------------
void initAccelerometer() {
  Wire.begin(I2C_SDA_PIN, I2C_SCL_PIN);

#if USE_ADXL345
  // Inicialización del ADXL345 (GY-291)
  Wire.beginTransmission(ADXL345_ADDR);
  Wire.write(ADXL345_POWER_CTL);
  Wire.write(0x08); // Modo medición activo (Measure bit = 1)
  Wire.endTransmission(true);

  Wire.beginTransmission(ADXL345_ADDR);
  Wire.write(ADXL345_DATA_FORMAT);
  Wire.write(0x08); // Rango +/- 2g con resolución completa (Full Res)
  Wire.endTransmission(true);
#else
  // Inicialización alternativa para MPU-6050
  Wire.beginTransmission(MPU6050_ADDR);
  Wire.write(0x6B); // Registro PWR_MGMT_1
  Wire.write(0x00); // Despertar sensor
  Wire.endTransmission(true);
#endif
}

void readAccelerometer(float &pitch, float &roll, float &motionIndex) {
#if USE_ADXL345
  Wire.beginTransmission(ADXL345_ADDR);
  Wire.write(ADXL345_DATAX0);
  Wire.endTransmission(false);
  Wire.requestFrom((uint8_t)ADXL345_ADDR, (uint8_t)6, (uint8_t)true);

  if (Wire.available() >= 6) {
    // ADXL345 entrega los bytes en formato Little-Endian (LSB primero)
    int16_t rawX = Wire.read() | (Wire.read() << 8);
    int16_t rawY = Wire.read() | (Wire.read() << 8);
    int16_t rawZ = Wire.read() | (Wire.read() << 8);

    // Factor de escala: 256 LSB/g en escala +/- 2g
    float ax = rawX / 256.0;
    float ay = rawY / 256.0;
    float az = rawZ / 256.0;

    pitch = atan2(ay, sqrt(ax * ax + az * az)) * 180.0 / PI;
    roll  = atan2(-ax, az) * 180.0 / PI;
    motionIndex = fabs(sqrt(ax * ax + ay * ay + az * az) - 1.0);
  } else {
    // Modo prototipo sin acelerómetro conectado: envía postura neutral de pastoreo
    Serial.println("[IMU] ADXL345 no detectado aun -> enviando postura de prueba (Pastando)");
    pitch = -30.0;
    roll = 0.0;
    motionIndex = 0.2;
  }
#else
  Wire.beginTransmission(MPU6050_ADDR);
  Wire.write(0x3B); // Registro inicial ACCEL_XOUT_H
  Wire.endTransmission(false);
  Wire.requestFrom(MPU6050_ADDR, 6, true);

  if (Wire.available() >= 6) {
    int16_t rawX = (Wire.read() << 8) | Wire.read();
    int16_t rawY = (Wire.read() << 8) | Wire.read();
    int16_t rawZ = (Wire.read() << 8) | Wire.read();

    float ax = rawX / 16384.0;
    float ay = rawY / 16384.0;
    float az = rawZ / 16384.0;

    pitch = atan2(ay, sqrt(ax * ax + az * az)) * 180.0 / PI;
    roll  = atan2(-ax, az) * 180.0 / PI;
    motionIndex = fabs(sqrt(ax * ax + ay * ay + az * az) - 1.0);
  } else {
    // Modo prototipo sin acelerómetro conectado: envía postura neutral de pastoreo
    Serial.println("[IMU] ADXL345 no detectado aun -> enviando postura de prueba (Pastando)");
    pitch = -30.0;
    roll = 0.0;
    motionIndex = 0.2;
  }
#endif
}

// -----------------------------------------------------------------------------------
// 4. LECTURA DEL MÓDULO GNSS L76K
// -----------------------------------------------------------------------------------
void readGPS(double &lat, double &lng) {
  unsigned long start = millis();
  bool fixFound = false;

  // Leer tramas NMEA frescas hasta por 3 segundos
  while (millis() - start < 3000) {
    while (gpsSerial.available() > 0) {
      if (gps.encode(gpsSerial.read())) {
        if (gps.location.isValid() && gps.location.age() < 5000) {
          lat = gps.location.lat();
          lng = gps.location.lng();
          fixFound = true;
          break;
        }
      }
    }
    if (fixFound) break;
  }

  // Si está bajo techo o aún buscando satélites, usa coordenadas de prueba para no bloquear LoRaWAN
  if (!fixFound) {
    Serial.println("[GPS] Sin fix satelital aun (lleva la antena cerca de una ventana) -> usando coordenadas base");
    lat = -0.324500;
    lng = -78.452000;
  } else {
    Serial.printf("[GPS] Fix OK -> Lat: %.6f, Lng: %.6f (Sats: %d)\n", lat, lng, gps.satellites.value());
  }
}

// -----------------------------------------------------------------------------------
// 5. LECTURA DE VOLTAJE DE BATERÍA (1S 3.7V)
// -----------------------------------------------------------------------------------
float readBatteryVoltage() {
  pinMode(ADC_CTRL_PIN, OUTPUT);
  digitalWrite(ADC_CTRL_PIN, HIGH);
  delay(10);

  pinMode(BATTERY_PIN, INPUT);
  analogReadResolution(12);
  
  float total = 0;
  for (int i = 0; i < 10; i++) {
    total += analogRead(BATTERY_PIN);
    delay(5);
  }
  digitalWrite(ADC_CTRL_PIN, LOW);

  float raw = total / 10.0;
  // Factor de escala aproximado del divisor interno Heltec V3/V4
  float voltage = (raw / 4095.0) * 3.3 * 4.9;
  if (voltage < 2.5 || voltage > 4.5) voltage = 3.95; // Valor seguro si está solo por USB
  return voltage;
}

// -----------------------------------------------------------------------------------
// 6. PREPARAR EL PAQUETE LORAWAN COMPACTO (14 BYTES)
// -----------------------------------------------------------------------------------
static void prepareTxFrame(uint8_t port) {
  float pitch, roll, motion;
  double lat, lng;
  
  readAccelerometer(pitch, roll, motion);
  readGPS(lat, lng);
  float battV = readBatteryVoltage();

  telemetry_lat = (int32_t)(lat * 1000000.0);
  telemetry_lng = (int32_t)(lng * 1000000.0);
  telemetry_pitch = (int16_t)(pitch * 10.0);
  telemetry_roll = (int16_t)(roll * 10.0);
  telemetry_motion = (uint8_t)min(255, (int)(motion * 100.0));
  telemetry_battery = (uint8_t)(battV * 50.0);

  // Empaquetar bytes para transmitir a TTN
  appDataSize = 14;
  
  // Bytes 0-3: Latitud
  appData[0] = (uint8_t)(telemetry_lat & 0xFF);
  appData[1] = (uint8_t)((telemetry_lat >> 8) & 0xFF);
  appData[2] = (uint8_t)((telemetry_lat >> 16) & 0xFF);
  appData[3] = (uint8_t)((telemetry_lat >> 24) & 0xFF);

  // Bytes 4-7: Longitud
  appData[4] = (uint8_t)(telemetry_lng & 0xFF);
  appData[5] = (uint8_t)((telemetry_lng >> 8) & 0xFF);
  appData[6] = (uint8_t)((telemetry_lng >> 16) & 0xFF);
  appData[7] = (uint8_t)((telemetry_lng >> 24) & 0xFF);

  // Bytes 8-9: Pitch
  appData[8] = (uint8_t)((telemetry_pitch >> 8) & 0xFF);
  appData[9] = (uint8_t)(telemetry_pitch & 0xFF);

  // Bytes 10-11: Roll
  appData[10] = (uint8_t)((telemetry_roll >> 8) & 0xFF);
  appData[11] = (uint8_t)(telemetry_roll & 0xFF);

  // Byte 12: Índice de movimiento
  appData[12] = telemetry_motion;

  // Byte 13: Voltaje de batería
  appData[13] = telemetry_battery;
}

// -----------------------------------------------------------------------------------
// 7. SETUP Y LOOP PRINCIPAL
// -----------------------------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("\n=== INICIANDO PROTOTIPO COWLAR (HELTEC V4 + L76K) ===");

  // Encender riel de 3.3V para GNSS L76K y pantalla OLED
  pinMode(VGNSS_CTRL_PIN, OUTPUT);
  digitalWrite(VGNSS_CTRL_PIN, LOW); // LOW activa 3.3V en Heltec V4
  #ifdef Vext
    pinMode(Vext, OUTPUT);
    digitalWrite(Vext, LOW);
  #endif
  delay(150);

  // Iniciar UART del módulo GPS L76K
  gpsSerial.begin(GPS_BAUDRATE, SERIAL_8N1, GPS_RX_PIN, GPS_TX_PIN);

  initAccelerometer();

  // Inicializar radio LoRaWAN Heltec
  Mcu.begin(HELTEC_BOARD, SLOW_CLK_TPYE);
  deviceState = DEVICE_STATE_INIT;
}

void loop() {
  switch (deviceState) {
    case DEVICE_STATE_INIT: {
      LoRaWAN.init(loraWanClass, loraWanRegion);
      deviceState = DEVICE_STATE_JOIN;
      break;
    }
    case DEVICE_STATE_JOIN: {
      LoRaWAN.join();
      break;
    }
    case DEVICE_STATE_SEND: {
      prepareTxFrame(appPort);
      LoRaWAN.send();
      deviceState = DEVICE_STATE_CYCLE;
      break;
    }
    case DEVICE_STATE_CYCLE: {
      // Programar siguiente ciclo o entrar en Deep Sleep
      txDutyCycleTime = appTxDutyCycle + randr(-APP_TX_DUTYCYCLE_RND, APP_TX_DUTYCYCLE_RND);
      LoRaWAN.cycle(txDutyCycleTime);
      deviceState = DEVICE_STATE_SLEEP;
      break;
    }
    case DEVICE_STATE_SLEEP: {
      LoRaWAN.sleep(loraWanClass);
      break;
    }
    default: {
      deviceState = DEVICE_STATE_INIT;
      break;
    }
  }
}
