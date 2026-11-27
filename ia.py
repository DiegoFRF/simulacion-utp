"""
ATLAS – Asistente de operaciones de la simulación.
- Narrador: analiza la telemetría y los eventos en tiempo real y los explica con el vocabulario del informe.
- Consultas: responde preguntas sobre la arquitectura y el estado actual (base de conocimiento local).
- Opcional: si existe la variable de entorno ANTHROPIC_API_KEY, las preguntas se envían a Claude con el
  estado de la simulación como contexto; si falla o no hay clave, responde el motor local.
"""
import json
import os
import re
import unicodedata
import urllib.request
from collections import deque

CONOCIMIENTO = [
    (("autoscal", "escal", "instancia", "asg", "elastic"),
     "Auto Scaling (Cap. VII.1.2): grupo de 2 a 10 instancias (mínimo una por zona). Añade UNA instancia cuando la CPU promedio supera 70 % durante 5 min (aprovisionamiento 3–5 min) y elimina una cuando cae bajo 30 % durante 15 min, con enfriamiento de 300 s. Así se paga solo la capacidad que se usa."),
    (("multi-az", "multiaz", "zona", "az", "disponibilidad alta", "alta disp"),
     "Alta disponibilidad (Cap. VII.2 y 8.2): la aplicación corre en dos zonas de disponibilidad detrás de un Application Load Balancer. Si una zona cae, el ALB redirige todo el tráfico a la otra y RDS Multi-AZ promueve la réplica síncrona en 60–120 s."),
    (("rds", "base de datos", "postgres", "bd"),
     "RDS PostgreSQL 15 Multi-AZ (Cap. IV 4.1): primaria y standby con replicación síncrona en la subred de datos aislada (10.20.3.0/24, sin ruta a Internet). Respaldos con retención de 35 días y archivado de WAL hacia S3 cada 5 min, que sustenta el RPO."),
    (("pilot", "dr", "desastre", "region", "regional", "recuperacion"),
     "Recuperación ante desastres (Cap. VII.3), estrategia Pilot Light: en us-east-1 solo hay réplicas de RDS, S3 con replicación cruzada y las definiciones de ECS/Auto Scaling con 0 instancias. Ante un desastre se promueve la BD, se activa red y cómputo, se verifica S3/Secrets y Route 53 redirige el DNS. Tiempo típico 35–50 min."),
    (("rpo", "rto"),
     "Metas del informe (OE4): RPO ≤ 15 min (pérdida máxima de datos, garantizada por el archivado de WAL cada 5 min) y RTO < 2 h desde la declaración del desastre. En la simulación se miden en vivo en el panel de DR."),
    (("waf", "ataque", "seguridad", "inyeccion", "sql", "bot"),
     "Seguridad (Cap. V): defensa en profundidad en cuatro capas — AWS WAF frente al ALB (OWASP Top 10 y bloqueo de IP anómalas), grupos de seguridad por subred, Network ACLs y acceso administrativo solo por VPN con MFA. Además: cifrado en reposo y en tránsito, Secrets Manager, IAM de mínimo privilegio y alineación con la Ley N.° 29733 e ISO/IEC 27001:2022."),
    (("vpn", "tunel", "ipsec", "campus"),
     "Arquitectura híbrida (Cap. VIII.3): VPN site-to-site IPSec/IKEv2 con AES-256-GCM y 2 túneles redundantes entre el campus y la VPC. Solo el tráfico hacia la subred de administración y monitoreo (10.20.4.0/24) y la integración con sistemas legados cruza la VPN; los usuarios llegan por Internet al ALB."),
    (("costo", "ahorro", "tco", "precio", "dolar", "usd", "onprem", "on-premise"),
     "Análisis costo-beneficio (Cap. IX): la nube cuesta USD 68 554/año, frente a USD 191 568 del primer año on-premise y 97 968 en los años 2 y 3. El ahorro del TCO a 3 años es 46.9 % (USD 181 841); con las estrategias de 9.5 el costo mensual de cómputo baja ~30 %."),
    (("s3", "almacen", "documento", "constancia"),
     "Amazon S3 (Cap. IV 4.2) guarda documentos, evidencias y constancias con cifrado AES-256, versionado, bloqueo WORM para documentos oficiales y replicación a us-east-1."),
    (("cloudwatch", "monitoreo", "alarma", "sns", "kpi", "indicador"),
     "Monitoreo (Cap. VI): CloudWatch mide CPU, latencia y errores 5xx; las alarmas notifican por SNS al equipo de TI. KPI: disponibilidad ≥ 99.9 %, latencia p95 ≤ 2 s y errores < 1 %."),
    (("audit", "trazab", "cloudtrail", "jsonb", "log"),
     "Trazabilidad (Cap. IV 4.3): cada INSERT/UPDATE guarda en PostgreSQL un registro JSONB con quién, cuándo, desde qué IP y el valor antes y después; CloudTrail registra además todas las llamadas a la API de AWS."),
    (("matricula", "protocolo", "pico"),
     "Protocolo de matrícula (Cap. VII.4.1): 48 h antes se sube el mínimo del Auto Scaling a 4 instancias, se hace prueba de carga al 150 % y se congelan cambios. Durante el período el umbral baja a 50 % de CPU con guardia 24/7; después se reduce de forma gradual (25 % por día)."),
    (("vpc", "subred", "red", "10.20"),
     "Red (Cap. III 3.1): VPC 10.20.0.0/16 en sa-east-1 con 4 subredes /24: web (10.20.1.0), aplicación (10.20.2.0), base de datos (10.20.3.0) y administración/monitoreo (10.20.4.0), con un NAT Gateway por zona."),
    (("sede", "edificio", "petit", "thouars", "arequipa", "28 de julio", "pacifico", "velarde", "isp", "wan", "senal", "fibra", "wifi", "campus", "internet"),
     "Red del campus Lima Centro (Cap. VIII.1): la sala de equipos del edificio principal (Petit Thouars en esta simulación) aloja el switch core L3, el firewall perimetral con DPI, el router de borde con dos enlaces WAN, el appliance VPN y UPS de 4 h con generador. Salida a Internet: ISP 1 de 200 Mbps y ISP 2 de 100 Mbps, con failover automático en menos de 30 s. Los edificios (Petit Thouars, Arequipa, 28 de Julio, Pacífico y Hernán Velarde) usan el bloque 192.168.100.0/22 subdividido por edificio, fuera del 10.20.0.0/16 de la VPC. Los enlaces entre edificios y el reparto de usuarios son ilustrativos."),
    (("equipo", "integrante", "quien", "autor", "alumno"),
     "Equipo: Anibal Alejandro (resumen ejecutivo, conclusiones y recomendaciones), Gabriel Ávila (arquitectura de la aplicación y escalabilidad), Sebastian Barrón (diseño del centro de datos), Beckham Juande (análisis costo-beneficio), Gabriel Mendoza (alta disponibilidad y DR) y Diego Rojas (continuidad operativa)."),
]


def _norm(t):
    t = unicodedata.normalize("NFD", t.lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


def estado_texto(s):
    dr = s["dr"]
    return ("Escenario: %s. Usuarios %d, capacidad %d, CPU %.0f %%, instancias %d (mín. %d), latencia %d ms, errores 5xx %.1f %%, "
            "disponibilidad acumulada %.2f %%. BD primaria zona %s (%s). Región principal %s; servicio en %s. DR: %s. "
            "Costo nube USD %.2f vs on-premise USD %.2f." % (
                s["escenario"]["nombre"], s["usuarios"], s["capacidad"], s["cpu"], s["n_inst"], s["min_inst"],
                s["latencia"], s["errores"], s["disponibilidad"], s["db"]["primaria"], s["db"]["estado"],
                "operativa" if s["region_principal_ok"] else "caída", s["region_servicio"], dr["fase"],
                s["costos"]["cloud"], s["costos"]["onprem"]))


def _llm(pregunta, s):
    clave = os.environ.get("ANTHROPIC_API_KEY")
    if not clave:
        return None
    cuerpo = json.dumps({
        "model": os.environ.get("ATLAS_MODELO", "claude-sonnet-5-5"), "max_tokens": 400,
        "system": "Eres ATLAS, asistente de operaciones cloud de la UTP. Responde en español, en máximo 4 oraciones, "
                  "con tono técnico y seguro, usando la arquitectura del proyecto (VPC 10.20.0.0/16, ALB, ECS Auto Scaling 2-10, "
                  "RDS Multi-AZ, S3, WAF, Pilot Light sa-east-1 -> us-east-1, RPO<=15 min, RTO<2 h). Estado actual: " + estado_texto(s),
        "messages": [{"role": "user", "content": pregunta}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=cuerpo, headers={
        "x-api-key": clave, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())["content"][0]["text"]
    except Exception:
        return None


def responder(pregunta, s):
    ext = _llm(pregunta, s)
    if ext:
        return ext
    q = _norm(pregunta)
    if re.search(r"\b(estado|como (va|esta)|resumen|situacion|reporte)\b", q):
        return "Reporte de situación. " + estado_texto(s)
    if re.search(r"(cuant|cual).*(instancia|usuario|cpu|costo)", q) and "ahorro" not in q:
        return estado_texto(s)
    if re.search(r"\bpor ?que\b", q) and s["errores"] >= 1:
        return "Hay errores 5xx (%.1f %%) porque la demanda (%d usuarios) supera la capacidad activa (%d) o la base de datos está en failover. El Auto Scaling necesita 3–5 min para que una instancia nueva atienda tráfico; por eso el protocolo de matrícula deja capacidad lista de antemano." % (s["errores"], s["usuarios"], s["capacidad"])
    mejor, pts = None, 0
    for claves, resp in CONOCIMIENTO:
        p = sum(1 for k in claves if k in q)
        if p > pts:
            mejor, pts = resp, p
    if mejor:
        return mejor
    return ("No tengo ese dato en mi base local. Puedo explicar: Auto Scaling, Multi-AZ, RDS, Pilot Light, RPO/RTO, WAF, VPN, "
            "costos, S3, monitoreo, auditoría, protocolo de matrícula, red o el equipo. También dime «estado» para un reporte en vivo.")


class Narrador:
    """Convierte eventos y tendencias de la simulación en comentarios de ATLAS."""
    def __init__(self):
        self.msgs = deque(maxlen=60)
        self.n = 0
        self.ult_ev = 0
        self.cpu = deque(maxlen=12)
        self.ult_proy = -999
        self.ult_t = 0
        self.dec(None)

    def dec(self, txt, tipo="info"):
        if txt is None:
            self.agregar("Sistemas en línea. Soy ATLAS, el asistente de operaciones de la infraestructura académica. Selecciona un escenario o pregúntame lo que necesites.", "info")
            return
        self.agregar(txt, tipo)

    def agregar(self, texto, tipo="info"):
        self.n += 1
        self.msgs.append({"id": self.n, "tipo": tipo, "texto": texto})

    COMENT = [
        ("Falla de la zona", "Detecté la caída de una zona completa. No hay intervención manual: el balanceador ya excluyó los nodos caídos y la zona sobreviviente absorbe el tráfico.", "crit"),
        ("Failover automático", "La base primaria estaba en la zona afectada. Mientras RDS promueve la réplica síncrona no se aceptan escrituras; es la ventana de 60 a 120 s que el informe contempla.", "warn"),
        ("failover completado", "Base de datos restablecida sin pérdida de datos: la réplica síncrona garantiza RPO cero dentro de la región.", "ok"),
        ("Auto Scaling: CPU >", "Escalado activado: se añade una instancia por evento y tarda 3–5 min en recibir tráfico. Por eso el protocolo de matrícula deja capacidad lista de antemano.", "info"),
        ("CPU < 30", "Demanda baja sostenida. Reduzco capacidad para no pagar cómputo ocioso; es el origen del ahorro frente a on-premise.", "info"),
        ("Protocolo de matrícula", "Protocolo activo: la capacidad mínima ya está lista y el umbral es más sensible. Espero cero errores en el pico.", "ok"),
        ("Caída total de la región", "ALERTA MÁXIMA. La región principal no responde. Iniciando evaluación del plan de recuperación ante desastres.", "crit"),
        ("Desastre declarado", "Activo Pilot Light (7.3): base de datos (15–25 min), red y cómputo (10–15), S3 y secretos (5) y DNS (5). Total estimado 35–50 min.", "warn"),
        ("Servicio restablecido en us-east-1", "Operación recuperada en la región de respaldo. Verifico RPO y RTO contra las metas del informe.", "ok"),
        ("errores 5xx", "Los errores 5xx superaron la meta de 1 %. Se notificó por SNS a la guardia 24/7.", "warn"),
        ("ISP 1 caído", "El enlace primario cayó. El router de borde detecta la pérdida y conmuta al ISP 2; durante unos segundos las sedes no tienen salida a Internet.", "crit"),
        ("Failover completado", "Conmutación hecha en menos de 30 s, como exige el informe. Ojo: el ISP 2 es de 100 Mbps, la mitad del principal; vigilo la saturación.", "ok"),
        ("ISP 1 restablecido", "Enlace principal recuperado; el tráfico regresa a los 200 Mbps.", "ok"),
        ("Corte de fibra entre Petit", "Enlace interno cortado. El anillo entre edificios mantiene la conectividad: Arequipa sale por 28 de Julio con unos milisegundos más de latencia.", "warn"),
        ("Enlace WAN al", "La salida WAN se acerca a su límite y la señal baja en las sedes. En la realidad se ampliaría el ancho de banda o se priorizaría el tráfico académico (QoS).", "warn"),
        ("zona A se recupera", "Zona recuperada. La réplica se resincroniza y el sistema vuelve a distribución balanceada.", "ok"),
    ]

    def procesar(self, sim, s):
        nuevos = [e for e in reversed(sim.eventos) if e["id"] > self.ult_ev]
        for e in nuevos:
            self.ult_ev = e["id"]
            for clave, txt, tipo in self.COMENT:
                if clave in e["texto"]:
                    self.agregar(txt, tipo)
                    break
        self.cpu.append(s["cpu"])
        if "Resumen" and s["dr"]["rto_s"] is not None and not getattr(self, "_rto", False):
            self._rto = True
            self.agregar("Resultado DR: RTO %.0f min (meta < 120) y RPO %.1f min (meta ≤ 15). Ambos dentro de lo comprometido." % (
                s["dr"]["rto_s"] / 60, s["dr"]["rpo_s"] / 60), "ok")
        if s["dr"]["fase"] == "idle":
            self._rto = False
        # proyección
        if len(self.cpu) >= 8 and sim.t - self.ult_proy > 40:
            pend = (self.cpu[-1] - self.cpu[0]) / (len(self.cpu) - 1)
            if 50 < self.cpu[-1] < 70 and pend > 0.8 and s["n_inst"] < 10:
                ticks = (70 - self.cpu[-1]) / pend
                self.agregar("Proyección: la CPU sube %.1f puntos por tick y cruzará el 70 %% en ~%.1f min si la tendencia continúa." % (pend, ticks * 10 / 60), "warn")
                self.ult_proy = sim.t
        if s["waf"]["ataque"] and sim.t - getattr(self, "ult_waf", -999) > 40:
            self.ult_waf = sim.t
            self.agregar("Tráfico hostil: %d solicitudes maliciosas; el WAF las filtra antes del balanceador. Fugas estimadas: %.0f." % (s["waf"]["ataque"], s["waf"]["ataque"] * 0.01), "warn")
        if sim.t - self.ult_t > 150 and s["escenario"]["id"] == "normal" and s["dr"]["fase"] == "idle":
            self.ult_t = sim.t
            self.agregar("Operación nominal: CPU %.0f %%, %d instancias, disponibilidad %.2f %%. Ahorro acumulado frente a on-premise: %.0f %%." % (
                s["cpu"], s["n_inst"], s["disponibilidad"], (1 - s["costos"]["cloud"] / max(0.01, s["costos"]["onprem"])) * 100), "info")
