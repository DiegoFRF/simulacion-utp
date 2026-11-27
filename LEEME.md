# Simulación Cloud UTP – AWS (Proyecto final de Servicios Cloud)

## Cómo ejecutarla
1. Instala Python 3.8+ (marca "Add python.exe to PATH"). No requiere instalar librerías.
2. Doble clic en `iniciar_simulacion.bat` (o `python app.py`). Se abre http://localhost:8765.

## Guion de demostración (5–6 min)
1. **Día normal** – explicar VPC, 2 zonas, ALB, ECS, RDS Multi-AZ, S3, WAF (Cap. V–VII).
2. **Pico de matrícula 10×** – ver Auto Scaling de 2 a 10 instancias. Repetir con el *protocolo de matrícula* activado (mín. 4 instancias, umbral 50 %): sin protocolo hay errores 5xx (~33 % en el pico); con protocolo, 0 %. Con la política literal del informe (una instancia por evento, 5 min de ventana) llegar a 10 instancias toma ~40 min en la simulación.
3. **Falla de zona A** – el ALB reenruta, RDS hace failover (60–120 s), Auto Scaling repone.
4. **Ataque web** – WAF bloquea ~99 % del tráfico malicioso.
5. **Desastre regional** – Pilot Light São Paulo → N. Virginia: 4 pasos, RPO ≈ 2 min (meta ≤ 15), RTO ≈ 48 min (meta < 2 h).
6. Mostrar el panel de **costos** (ahorro del 46.9 % a 3 años) y la pestaña **Trazabilidad JSONB**.

## Archivos
- `simulacion.py` motor (parámetros tomados del informe) · `app.py` servidor · `web/index.html` panel.

## Modo HUD (versión 2)
- **Grafo de conocimiento** (pestaña superior del panel): 25 nodos estilo Obsidian (servicios AWS + notas del informe por integrante). Arrastra nodos, haz clic para ver capítulo y autor; los nodos cambian de color y pulsan según el estado real de la simulación.
- **ATLAS (IA en tiempo real):** comenta la simulación, proyecta tendencias (p. ej. cuándo la CPU cruzará 70 %) y responde preguntas sobre el proyecto. Voz opcional en español.
- Por defecto ATLAS funciona 100 % local. Opcional: si defines la variable de entorno `ANTHROPIC_API_KEY` (en Windows: `set ANTHROPIC_API_KEY=tu_clave` antes de ejecutar el .bat), las preguntas se envían a Claude con el estado de la simulación como contexto.

## Mapa 3D de sedes y señal (versión 3)
- Pestaña **MAPA 3D · SEDES**: Petit Thouars (★ edificio principal con la sala de equipos), Arequipa, 28 de Julio, Pacífico y Hernán Velarde, con anillos de señal, enlaces internos, torres de ISP 1 (200 Mbps) e ISP 2 (100 Mbps), VPN y salida a AWS (sa-east-1 / us-east-1). Arrastra para girar, rueda para acercar.
- Los 5 edificios también aparecen como nodos en el **grafo de conocimiento**, coloreados por la calidad de su señal.
- Escenarios nuevos: **Falla ISP** (failover < 30 s al ISP 2) y **Corte de fibra** (reenrutamiento por el anillo).
- Supuestos ilustrativos (el informe no los fija): reparto de usuarios por edificio, enlaces internos de 1 Gbps, 0.03 Mbps por usuario + 25 Mbps de tráfico base. Posiciones en el mapa: esquema, no geografía real.
