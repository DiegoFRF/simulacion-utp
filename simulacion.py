"""
Motor de simulación de la infraestructura cloud propuesta para la UTP – sede Lima Centro.

Modela, tick a tick (1 tick = 10 segundos simulados), los componentes del informe:
  - Capítulo VII.1  Auto Scaling horizontal (política de CPU, mínimo 2, máximo 10, enfriamiento)
  - Capítulo VII.2  Alta disponibilidad Multi-AZ (ALB, ECS/EC2, RDS Multi-AZ con failover)
  - Capítulo VII.3  Recuperación ante desastres Pilot Light (sa-east-1 -> us-east-1, RPO/RTO)
  - Capítulo VII.4  Continuidad operativa (protocolo de matrícula)
  - Capítulo V      Seguridad (AWS WAF, VPN con MFA)
  - Capítulo VI     Monitoreo (alarmas CloudWatch -> SNS) y KPI; Cap. IV 4.3 auditoría JSONB
  - Capítulo IX     Costos (cloud vs. on-premise)
Todos los parámetros salen del informe; las cargas de usuarios son ilustrativas.
"""
import random
from collections import deque

TICK_S = 10                      # segundos simulados por tick
CAP_POR_INSTANCIA = 500          # usuarios concurrentes que soporta una instancia al 100 % de CPU
USUARIOS_BASE = 400              # carga normal (2 instancias -> 40 % de CPU)
MIN_INST, MAX_INST = 2, 10       # Auto Scaling Group (informe 7.1.2)
UMBRAL_SUBIDA, UMBRAL_BAJADA = 70, 30
VENTANA_SUBIDA = 30              # 5 min sostenidos (30 ticks)
VENTANA_BAJADA = 90              # 15 min sostenidos
ENFRIAMIENTO = 30                # 300 s
APROVISIONAMIENTO = 24           # 3-5 min de aprovisionamiento (informe 7.1.2)
WAL_CADA = 30                    # WAL archiving de RDS cada 5 min -> RPO
COSTO_INSTANCIA_H = 73.00 / (2 * 730)            # USD/h por t3.medium (tabla 9.1)
COSTO_CLOUD_BASE_H = 68554 / 8760                # TCO anual cloud (9.6) prorrateado por hora
COSTO_ONPREM_H = (191568 + 2 * 97968) / 3 / 8760  # TCO on-premise a 3 años (9.6) prorrateado: USD 387 504 / 3 años

# ---- Red del campus Lima Centro (Cap. VIII.1; reparto de usuarios y enlaces internos ilustrativos)
SEDES = [  # id, nombre, % de usuarios
    ("pt", "UTP Petit Thouars", 0.30), ("ar", "UTP Arequipa", 0.20), ("jul", "UTP 28 de Julio", 0.20),
    ("pac", "UTP Pacífico", 0.15), ("hv", "UTP Hernán Velarde", 0.15)]
ENLACES = [("pt", "ar"), ("pt", "jul"), ("pt", "pac"), ("pt", "hv"), ("ar", "jul"), ("pac", "hv")]
ALTERNA = {"ar": "jul", "jul": "ar", "pac": "hv", "hv": "pac"}   # ruta de respaldo hacia el edificio principal
CAP_ENLACE = 1000          # Mbps (enlace interno ilustrativo)
CAP_ISP = {"1": 200, "2": 100}   # Mbps simétricos (informe 8.1.3)
MBPS_USUARIO = 0.03        # Mbps medios por usuario concurrente (supuesto)
MBPS_BASE = 25             # tráfico administrativo y de aulas virtuales (supuesto)
FAILOVER_ISP = 2           # ticks (20 s) < 30 s (informe 8.1.3)

ESCENARIOS = {
    "normal":    {"nombre": "Día normal", "dur": 0,
                  "desc": "Carga habitual: 2 instancias (una por zona) con CPU cercana al 40 %."},
    "matricula": {"nombre": "Pico de matrícula (10×)", "dur": 540,
                  "desc": "El tráfico se multiplica por 10. Auto Scaling debe crecer de 2 a 10 instancias sin degradar el servicio."},
    "az":        {"nombre": "Falla de la zona A", "dur": 180,
                  "desc": "Cae la zona de disponibilidad A completa. El ALB reenruta y RDS Multi-AZ hace failover (60–120 s)."},
    "ataque":    {"nombre": "Ataque web (WAF)", "dur": 120,
                  "desc": "Ráfaga de tráfico malicioso (inyección SQL y bots). AWS WAF lo filtra antes del balanceador."},
    "isp": {"nombre": "Falla del ISP principal", "dur": 150,
            "desc": "Se corta la fibra del ISP 1 (200 Mbps). El router de borde conmuta al ISP 2 (100 Mbps) en menos de 30 s; el campus queda al límite de capacidad."},
    "fibra": {"nombre": "Corte de fibra entre edificios", "dur": 150,
              "desc": "Se corta el enlace Petit Thouars–Arequipa. El tráfico se reenruta por el anillo vía 28 de Julio con unos milisegundos más de latencia."},
    "dr":        {"nombre": "Desastre regional (Pilot Light)", "dur": 0,
                  "desc": "Cae toda la región São Paulo. Se activa el plan de DR hacia N. Virginia en 4 pasos."},
}


class Simulacion:
    def __init__(self, seed=None):
        self.rnd = random.Random(seed)
        self.protocolo = False
        self.reset()

    # ------------------------------------------------------------------ estado
    def reset(self):
        self.t = 0
        self.sc = "normal"
        self.sc_t = 0
        self.n_id = 0
        self.min_inst, self.umbral_subida = MIN_INST, UMBRAL_SUBIDA
        self.az = {"A": "ok", "B": "ok"}
        self.region_principal_ok = True
        self.region_servicio = "main"
        self.db = {"primaria": "A", "estado": "ok", "left": 0}
        self.inst = []
        for az in ("A", "B"):
            self._nueva_instancia("main", az, listo=True)
        self.dr = {"fase": "idle", "pasos": [], "paso": 0, "t_paso": 0, "falla_t": None,
                   "rpo_s": None, "rto_s": None, "detect_left": 0}
        self.hist_cpu = deque(maxlen=VENTANA_BAJADA)
        self.cooldown = 0
        self.last_wal = 0
        self.users = USUARIOS_BASE
        self.m = dict(cpu=0, served=0, dropped=0, lat=180, err=0, ok_ticks=0, tot_ticks=0,
                      waf_ok=0, waf_block=0, attack=0, leaked=0)
        self.costo_cloud = 0.0
        self.costo_onprem = 0.0
        self.tx_total = 0
        self.audit = deque(maxlen=14)
        self.eventos = deque(maxlen=40)
        self.ev_n = getattr(self, "ev_n", 0)
        self.serie = deque(maxlen=160)
        self.isp = {"1": "ok", "2": "ok", "activo": "1", "fo": 0}
        self.fibra = {"pt-ar": "ok"}
        self.red = None
        self.net_extra = 0
        self.rnd_net = random.Random(7)
        self.alarm_cpu = False
        self.alarm_err = False
        self.evento("info", "Infraestructura inicializada: 2 instancias (zonas A y B), RDS Multi-AZ.")

    def evento(self, nivel, texto):
        seg = self.t * TICK_S
        self.ev_n = getattr(self, "ev_n", 0) + 1
        self.eventos.appendleft({"id": self.ev_n, "hora": "%02d:%02d:%02d" % (8 + seg // 3600, (seg // 60) % 60, seg % 60),
                                 "nivel": nivel, "texto": texto})

    def _nueva_instancia(self, region, az, listo=False):
        self.n_id += 1
        self.inst.append({"id": "i-%03d" % self.n_id, "az": az, "region": region,
                          "estado": "running" if listo else "pending",
                          "listo_en": 0 if listo else APROVISIONAMIENTO})

    # --------------------------------------------------------------- escenarios
    def set_scenario(self, nombre, protocolo=None):
        if protocolo is not None:
            self.protocolo = bool(protocolo)
        self._restaurar_infra()
        self.sc, self.sc_t = nombre, 0
        self.min_inst, self.umbral_subida = MIN_INST, UMBRAL_SUBIDA
        if nombre == "matricula" and self.protocolo:
            self.min_inst, self.umbral_subida = 4, 50
            activas = [i for i in self.inst if i["region"] == "main" and i["estado"] != "down"]
            while len(activas) < 4:
                self._nueva_instancia("main", "AB"[len(activas) % 2], listo=True)
                activas.append(self.inst[-1])
            self.evento("ok", "Protocolo de matrícula (7.4.1): mínimo de 4 instancias y umbral de escalado al 50 % de CPU.")
        self.evento("info", "Escenario: %s." % ESCENARIOS[nombre]["nombre"])

    def _restaurar_infra(self):
        self.az = {"A": "ok", "B": "ok"}
        self.region_principal_ok = True
        self.region_servicio = "main"
        self.db = {"primaria": "A", "estado": "ok", "left": 0}
        self.inst = [i for i in self.inst if i["region"] == "main" and i["estado"] != "down"]
        for az in ("A", "B"):
            if not any(i["az"] == az for i in self.inst):
                self._nueva_instancia("main", az, listo=True)
        self.dr = {"fase": "idle", "pasos": [], "paso": 0, "t_paso": 0, "falla_t": None,
                   "rpo_s": None, "rto_s": None, "detect_left": 0}
        self.alarm_cpu = self.alarm_err = False
        self.isp = {"1": "ok", "2": "ok", "activo": "1", "fo": 0}
        self.fibra = {"pt-ar": "ok"}
        self.net_extra = 0

    def _carga(self):
        r = self.rnd
        s, t = self.sc, self.sc_t
        base = USUARIOS_BASE * (1 + r.uniform(-0.05, 0.05))
        attack = 0
        if s == "matricula":
            if t < 240: u = USUARIOS_BASE + (4000 - USUARIOS_BASE) * t / 240
            elif t < 420: u = 4000 * (1 + r.uniform(-0.04, 0.04))
            elif t < 540: u = 4000 - (4000 - USUARIOS_BASE) * (t - 420) / 120
            else: u = base
        elif s == "az": u = 450 * (1 + r.uniform(-0.05, 0.05))
        elif s == "ataque":
            u = base
            attack = 4000 * (1 + r.uniform(-0.1, 0.1)) if 10 <= t < 100 else 0
        elif s in ("isp", "fibra"): u = 600 * (1 + r.uniform(-0.05, 0.05))
        elif s == "dr": u = 800 * (1 + r.uniform(-0.05, 0.05))
        else: u = base
        return u, attack

    # -------------------------------------------------------------------- tick
    def step(self):
        self.t += 1
        self.sc_t += 1
        r = self.rnd
        # --- guiones de los escenarios
        if self.sc == "az" and self.sc_t == 6:
            self._fallar_az("A")
        if self.sc == "az" and self.sc_t == 120:
            self._recuperar_az("A")
        if self.sc == "isp":
            if self.sc_t == 6:
                self.isp["1"] = "down"
                self.isp["fo"] = FAILOVER_ISP
                self.net_extra = 45
                self.evento("crit", "ISP 1 caído: el router de borde pierde el enlace primario (200 Mbps). Failover automático hacia el ISP 2 en curso.")
            if self.sc_t == 100:
                self.isp["1"] = "ok"
                self.isp["activo"] = "1"
                self.net_extra = 0
                self.evento("ok", "ISP 1 restablecido: el tráfico del campus vuelve al enlace primario.")
        if self.sc == "fibra":
            if self.sc_t == 6:
                self.fibra["pt-ar"] = "down"
                self.evento("warn", "Corte de fibra entre Petit Thouars y Arequipa: el tráfico se reenruta por 28 de Julio.")
            if self.sc_t == 100:
                self.fibra["pt-ar"] = "ok"
                self.evento("ok", "Enlace Petit Thouars–Arequipa restablecido.")
        if self.sc == "dr" and self.sc_t == 12 and self.region_principal_ok:
            self._caer_region()
        if self.sc in ("matricula", "az", "ataque", "isp", "fibra") and self.sc_t == ESCENARIOS[self.sc]["dur"]:
            self.evento("info", "Fin del escenario: %s. Vuelve la carga normal." % ESCENARIOS[self.sc]["nombre"])
        if self.sc != "normal" and ESCENARIOS[self.sc]["dur"] and self.sc_t > ESCENARIOS[self.sc]["dur"]:
            self.sc = "normal"

        # --- tráfico
        users, attack = self._carga()
        bloqueado = attack * 0.99
        filtrado_pasa = attack - bloqueado
        users_eff = users + filtrado_pasa
        self.m["attack"], self.m["leaked"] = attack, filtrado_pasa
        self.m["waf_block"] += bloqueado

        # --- RDS Multi-AZ
        if self.db["estado"] == "failover":
            self.db["left"] -= 1
            if self.db["left"] <= 0:
                self.db["primaria"] = "B" if self.db["primaria"] == "A" else "A"
                self.db["estado"] = "ok"
                self.evento("ok", "RDS: failover completado. Nueva instancia primaria en la zona %s." % self.db["primaria"])
        if self.t % WAL_CADA == 0 and self.region_principal_ok:
            self.last_wal = self.t

        # --- DR
        self._avanzar_dr()

        # --- instancias
        for i in self.inst:
            if i["estado"] == "pending":
                i["listo_en"] -= 1
                if i["listo_en"] <= 0:
                    i["estado"] = "running"
        serv = self.region_servicio if (self.region_servicio == "dr" or self.region_principal_ok) else None
        activas = [i for i in self.inst if i["region"] == serv and i["estado"] == "running"] if serv else []
        n_run = len(activas)

        # --- capacidad, CPU, latencia, errores
        cap = n_run * CAP_POR_INSTANCIA
        db_ok = self.db["estado"] == "ok"
        servidos = min(users_eff, cap) if (cap and db_ok) else 0
        cpu = min(100.0, users_eff / cap * 100) if cap else (100.0 if users_eff else 0.0)
        err = 100.0 if (not cap or not db_ok) else max(0.0, (users_eff - cap) / users_eff * 100)
        lat = 180 + max(0.0, cpu - 70) ** 2 * 6 if (cap and db_ok) else 0
        ok = (servidos >= 0.99 * users_eff) and db_ok and cap > 0
        self.m.update(cpu=cpu, served=servidos, dropped=users_eff - servidos, lat=min(lat, 6000), err=err)
        self.m["tot_ticks"] += 1
        self.m["ok_ticks"] += 1 if ok else 0
        self.m["waf_ok"] += servidos
        self.users = users_eff

        self._modelo_red(users)

        # --- auto scaling
        self._autoscaling(cpu, serv)

        # --- alarmas CloudWatch -> SNS
        if cpu > 70 and not self.alarm_cpu and cap:
            self.alarm_cpu = True
            self.evento("warn", "CloudWatch: CPU promedio %.0f %% (> 70 %%). Notificación SNS enviada al equipo de TI." % cpu)
        if cpu < 60 and self.alarm_cpu:
            self.alarm_cpu = False
            self.evento("ok", "CloudWatch: CPU normalizada (%.0f %%)." % cpu)
        if err >= 1 and not self.alarm_err:
            self.alarm_err = True
            self.evento("crit", "CloudWatch: tasa de errores 5xx = %.0f %% (meta < 1 %%). Se avisa a la guardia 24/7." % err)
        if err < 1 and self.alarm_err:
            self.alarm_err = False
            self.evento("ok", "CloudWatch: errores 5xx bajo la meta. Servicio estable.")

        # --- costos y trazabilidad
        extra = max(0, n_run - 2)
        dt_h = TICK_S / 3600
        self.costo_cloud += (COSTO_CLOUD_BASE_H + extra * COSTO_INSTANCIA_H) * dt_h
        self.costo_onprem += COSTO_ONPREM_H * dt_h
        self._auditar(servidos)
        if self.t % 3 == 0:
            self.serie.append({"u": round(users_eff), "cap": cap, "cpu": round(cpu, 1), "n": n_run})

    # ------------------------------------------------------------- red del campus
    def _modelo_red(self, users):
        r = self.rnd_net
        # conmutación de ISP
        if self.isp["1"] == "down" and self.isp["activo"] == "1":
            self.isp["fo"] -= 1
            if self.isp["fo"] <= 0:
                self.isp["activo"] = "2"
                self.evento("ok", "Failover completado: el tráfico del campus sale por el ISP 2 (100 Mbps).")
        total = users * MBPS_USUARIO + MBPS_BASE + self.net_extra
        sin_wan = self.isp["1"] == "down" and self.isp["activo"] == "1"
        cap_wan = 0 if sin_wan else CAP_ISP[self.isp["activo"]]
        util_wan = total / cap_wan if cap_wan else 1.0
        if util_wan > 0.85 and cap_wan and not getattr(self, "_wan_alarm", False):
            self._wan_alarm = True
            self.evento("warn", "Enlace WAN al %.0f %% de su capacidad (%d Mbps de %d). Señal degradada en las sedes." % (util_wan * 100, total, cap_wan))
        if util_wan < 0.7:
            self._wan_alarm = False
        cloud_rtt = 130 if self.region_servicio == "dr" else 50
        if not self.region_principal_ok and self.region_servicio != "dr":
            cloud_rtt = None
        mbps = {sid: total * share for sid, _, share in SEDES}
        enl = {tuple(sorted(e)): 0.0 for e in ENLACES}
        reruta = {}
        caido = lambda a, b: self.fibra.get("-".join((a, b)), "ok") == "down" or self.fibra.get("-".join((b, a)), "ok") == "down"
        for sid, _, _ in SEDES:
            if sid == "pt":
                continue
            if not caido("pt", sid):
                enl[tuple(sorted(("pt", sid)))] += mbps[sid]
            else:
                p = ALTERNA[sid]
                reruta[sid] = p
                enl[tuple(sorted((sid, p)))] += mbps[sid]
                enl[tuple(sorted(("pt", p)))] += mbps[sid]
        sedes = []
        for sid, nombre, share in SEDES:
            extra = 2.5 if sid in reruta else 0
            congest = max(0, util_wan - 0.8) * 120
            calidad = 0 if sin_wan else max(5, min(100, 97 + r.uniform(-2, 2) - congest - (6 if sid in reruta else 0)))
            rtt = None if (sin_wan or cloud_rtt is None) else round(cloud_rtt + 6 + extra + r.uniform(-3, 3) + congest * 1.6, 1)
            estado = "down" if sin_wan else ("deg" if calidad < 80 else "ok")
            sedes.append({"id": sid, "nombre": nombre, "usuarios": round(users * share), "mbps": 0 if sin_wan else round(mbps[sid], 1),
                          "rtt": rtt, "calidad": round(calidad), "estado": estado, "reruta": reruta.get(sid)})
        enlaces = []
        for a, b in ENLACES:
            k = tuple(sorted((a, b)))
            down = caido(a, b)
            u = enl[k] / CAP_ENLACE
            enlaces.append({"a": a, "b": b, "mbps": round(enl[k], 1), "cap": CAP_ENLACE, "estado": "down" if down else "ok",
                            "calidad": 0 if down else round(max(60, 99 - u * 30 + r.uniform(-1, 1))), "lat": round(1.2 + u * 3 + r.uniform(0, .6), 1)})
        self.red = {"sedes": sedes, "enlaces": enlaces,
                    "wan": {"total": round(total, 1), "cap": cap_wan, "util": round(min(util_wan, 1.5) * 100),
                            "activo": self.isp["activo"] if not sin_wan else None,
                            "isp1": self.isp["1"], "isp2": self.isp["2"], "isp1_cap": CAP_ISP["1"], "isp2_cap": CAP_ISP["2"]},
                    "cloud_rtt": cloud_rtt, "vpn": "down" if sin_wan else "ok"}

    # ------------------------------------------------------------- componentes
    def _autoscaling(self, cpu, serv):
        if not serv:
            return
        if self.cooldown > 0:
            self.cooldown -= 1
        self.hist_cpu.append(cpu)
        activas = [i for i in self.inst if i["region"] == serv and i["estado"] in ("running", "pending")]
        n = len(activas)
        h = list(self.hist_cpu)
        if (len(h) >= VENTANA_SUBIDA and min(h[-VENTANA_SUBIDA:]) > self.umbral_subida
                and self.cooldown == 0 and n < MAX_INST):
            paso = 1                       # el informe añade UNA instancia por evento de escalado
            for _ in range(min(paso, MAX_INST - n)):
                az = self._az_menos_cargada(serv)
                self._nueva_instancia(serv, az)
            self.cooldown = ENFRIAMIENTO
            self.evento("info", "Auto Scaling: CPU > %d %% durante 5 min. Se lanzan %d instancia(s) → %d en total." % (
                self.umbral_subida, paso, min(n + paso, MAX_INST)))
        elif (len(h) >= VENTANA_BAJADA and max(h[-VENTANA_BAJADA:]) < UMBRAL_BAJADA
              and self.cooldown == 0 and n > self.min_inst):
            victima = max((i for i in activas if i["estado"] == "running"), key=lambda i: i["id"], default=None)
            if victima:
                self.inst.remove(victima)
                self.cooldown = ENFRIAMIENTO
                self.hist_cpu.clear()
                self.evento("info", "Auto Scaling: CPU < 30 %% durante 15 min. Se elimina una instancia → %d." % (n - 1))
        # reponer si bajó del mínimo (por falla de zona)
        activas = [i for i in self.inst if i["region"] == serv and i["estado"] in ("running", "pending")]
        while len(activas) < self.min_inst:
            self._nueva_instancia(serv, self._az_menos_cargada(serv))
            activas.append(self.inst[-1])
            self.evento("info", "Auto Scaling: se repone una instancia para mantener el mínimo de %d." % self.min_inst)

    def _az_menos_cargada(self, region):
        cnt = {"A": 0, "B": 0}
        for i in self.inst:
            if i["region"] == region and i["estado"] in ("running", "pending"):
                cnt[i["az"]] += 1
        libres = [a for a in "AB" if not (region == "main" and self.az[a] != "ok")]
        return min(libres or ["B"], key=lambda a: cnt[a])

    def _fallar_az(self, az):
        self.az[az] = "down"
        for i in self.inst:
            if i["region"] == "main" and i["az"] == az:
                i["estado"] = "down"
        self.evento("crit", "Falla de la zona %s: sus instancias dejan de responder. El ALB redirige todo el tráfico a la zona %s." % (az, "B" if az == "A" else "A"))
        if self.db["primaria"] == az and self.db["estado"] == "ok":
            self.db["estado"] = "failover"
            self.db["left"] = self.rnd.randint(6, 12)
            self.evento("warn", "RDS Multi-AZ: la primaria estaba en la zona %s. Failover automático en curso (60–120 s)." % az)

    def _recuperar_az(self, az):
        self.az[az] = "ok"
        self.inst = [i for i in self.inst if i["estado"] != "down"]
        self.evento("ok", "La zona %s se recupera. La réplica de RDS se resincroniza y se relanzan instancias." % az)

    def _caer_region(self):
        self.region_principal_ok = False
        for i in self.inst:
            if i["region"] == "main":
                i["estado"] = "down"
        self.dr["falla_t"] = self.t
        self.dr["rpo_s"] = (self.t - self.last_wal) * TICK_S
        self.dr["fase"] = "detect"
        self.dr["detect_left"] = 30
        self.evento("crit", "Caída total de la región sa-east-1. Route 53 y CloudWatch detectan que el servicio no responde.")

    def _avanzar_dr(self):
        d = self.dr
        if d["fase"] == "detect":
            d["detect_left"] -= 1
            if d["detect_left"] <= 0:
                d["fase"] = "activando"
                d["pasos"] = [
                    {"n": "Promover réplica de RDS en us-east-1", "dur": self.rnd.randint(90, 150), "hecho": 0},
                    {"n": "Activar red y cómputo (mín. 2 instancias)", "dur": self.rnd.randint(60, 90), "hecho": 0},
                    {"n": "Verificar S3 y Secrets Manager", "dur": 30, "hecho": 0},
                    {"n": "Redirigir tráfico con Route 53 (TTL 60 s)", "dur": 30, "hecho": 0}]
                d["paso"] = 0
                self.evento("warn", "Desastre declarado. Se activa la estrategia Pilot Light hacia us-east-1.")
        elif d["fase"] == "activando":
            p = d["pasos"][d["paso"]]
            p["hecho"] += 1
            if p["hecho"] >= p["dur"]:
                self.evento("ok", "DR paso %d completado: %s." % (d["paso"] + 1, p["n"]))
                d["paso"] += 1
                if d["paso"] == 2:
                    for az in ("A", "B"):
                        self._nueva_instancia("dr", az, listo=True)
                if d["paso"] >= 4:
                    d["fase"] = "listo"
                    self.region_servicio = "dr"
                    d["rto_s"] = (self.t - d["falla_t"]) * TICK_S
                    self.hist_cpu.clear()
                    self.evento("ok", "Servicio restablecido en us-east-1. RTO real: %.0f min (meta < 120). RPO real: %.1f min (meta ≤ 15)." % (
                        d["rto_s"] / 60, d["rpo_s"] / 60))

    def _auditar(self, servidos):
        if servidos <= 0:
            return
        k = min(3, int(servidos / 900) + (1 if self.rnd.random() < 0.5 else 0))
        r = self.rnd
        for _ in range(k):
            tipo = r.choice(["matricula", "nota", "constancia"])
            seg = self.t * TICK_S
            reg = {"ts": "2026-03-09T%02d:%02d:%02d-05:00" % (8 + seg // 3600, (seg // 60) % 60, seg % 60),
                   "usuario": "u%07d" % r.randint(1000000, 9999999),
                   "ip": "190.%d.%d.%d" % (r.randint(1, 250), r.randint(1, 250), r.randint(1, 250)),
                   "app_subnet": "10.20.2.0/24"}
            if tipo == "matricula":
                reg.update(accion="INSERT", tabla="matriculas", antes=None,
                           despues={"curso": r.choice(["SIS101", "SIS230", "MAT110", "SER301"]), "estado": "confirmada"})
            elif tipo == "nota":
                a = r.randint(8, 16)
                reg.update(accion="UPDATE", tabla="calificaciones", antes={"nota": a}, despues={"nota": a + r.randint(1, 3)})
            else:
                reg.update(accion="INSERT", tabla="documentos", antes=None,
                           despues={"s3": "s3://utp-academico/constancias/%d.pdf" % r.randint(10000, 99999)})
            self.audit.appendleft(reg)
            self.tx_total += 1

    # ---------------------------------------------------------------- snapshot
    def snapshot(self):
        m = self.m
        tot = max(1, m["tot_ticks"])
        serv = self.region_servicio if (self.region_servicio == "dr" or self.region_principal_ok) else None
        run = [i for i in self.inst if i["region"] == serv and i["estado"] == "running"] if serv else []
        seg = self.t * TICK_S
        sc = ESCENARIOS[self.sc]
        d = self.dr
        return {
            "reloj": "Día 1 · %02d:%02d:%02d" % (8 + seg // 3600, (seg // 60) % 60, seg % 60),
            "escenario": {"id": self.sc, "nombre": sc["nombre"], "desc": sc["desc"],
                          "progreso": (min(1.0, self.sc_t / sc["dur"]) if sc["dur"] else None)},
            "protocolo": self.protocolo,
            "usuarios": round(self.users), "capacidad": len(run) * CAP_POR_INSTANCIA,
            "cpu": round(m["cpu"], 1), "latencia": round(m["lat"]), "errores": round(m["err"], 1),
            "disponibilidad": round(m["ok_ticks"] / tot * 100, 3),
            "n_inst": len(run), "min_inst": self.min_inst, "umbral": self.umbral_subida,
            "instancias": [{"id": i["id"], "az": i["az"], "region": i["region"], "estado": i["estado"]} for i in self.inst],
            "az": self.az, "db": {"primaria": self.db["primaria"], "estado": self.db["estado"]},
            "region_principal_ok": self.region_principal_ok, "region_servicio": self.region_servicio,
            "dr": {"fase": d["fase"], "paso": d["paso"], "rpo_s": d["rpo_s"], "rto_s": d["rto_s"],
                   "detect_left": d["detect_left"],
                   "pasos": [{"n": p["n"], "pct": round(p["hecho"] / p["dur"] * 100)} for p in d["pasos"]]},
            "waf": {"permitidas": round(m["waf_ok"]), "bloqueadas": round(m["waf_block"]),
                    "ataque": round(m["attack"])},
            "costos": {"cloud": round(self.costo_cloud, 2), "onprem": round(self.costo_onprem, 2)},
            "tx_total": self.tx_total, "audit": list(self.audit), "eventos": list(self.eventos),
            "serie": list(self.serie),
            "red": self.red,
        }
