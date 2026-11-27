"""
Simulación interactiva de la infraestructura cloud en AWS propuesta para la UTP.
Ejecuta:  python app.py   (solo usa la biblioteca estándar de Python 3.8+)
Abre el panel en http://localhost:8765
"""
import json
import os
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from simulacion import Simulacion, ESCENARIOS
import ia

PUERTO = 8765
RAIZ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
sim = Simulacion()
lock = threading.Lock()
narr = ia.Narrador()
ctl = {"velocidad": 3, "pausa": False}


def bucle():
    while True:
        time.sleep(0.1)
        if ctl["pausa"]:
            continue
        with lock:
            for _ in range(ctl["velocidad"]):
                sim.step()
            narr.procesar(sim, sim.snapshot())


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/api/state"):
            with lock:
                estado = sim.snapshot()
            estado.update(velocidad=ctl["velocidad"], pausa=ctl["pausa"], ia=list(narr.msgs)[-12:])
            return self._json(estado)
        archivo = "index.html" if self.path in ("/", "/index.html") else self.path.lstrip("/")
        ruta = os.path.normpath(os.path.join(RAIZ, archivo))
        if not ruta.startswith(RAIZ) or not os.path.isfile(ruta):
            self.send_error(404)
            return
        tipo = "text/html; charset=utf-8" if ruta.endswith(".html") else "application/octet-stream"
        with open(ruta, "rb") as f:
            cuerpo = f.read()
        self.send_response(200)
        self.send_header("Content-Type", tipo)
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_POST(self):
        largo = int(self.headers.get("Content-Length", 0))
        datos = json.loads(self.rfile.read(largo) or b"{}")
        if self.path == "/api/ask":
            with lock:
                snap = sim.snapshot()
            return self._json({"respuesta": ia.responder(str(datos.get("q", ""))[:400], snap)})
        with lock:
            if self.path == "/api/scenario" and datos.get("id") in ESCENARIOS:
                sim.set_scenario(datos["id"], datos.get("protocolo"))
            elif self.path == "/api/reset":
                sim.reset()
            elif self.path == "/api/speed":
                ctl["velocidad"] = max(1, min(12, int(datos.get("velocidad", 3))))
            elif self.path == "/api/pause":
                ctl["pausa"] = bool(datos.get("pausa"))
            elif self.path == "/api/protocolo":
                sim.protocolo = bool(datos.get("protocolo"))
        self._json({"ok": True})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    threading.Thread(target=bucle, daemon=True).start()
    servidor = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", PUERTO))), Handler)
    url = "http://localhost:%d" % PUERTO
    print("Simulación UTP Cloud en %s  (Ctrl+C para salir)" % url)
    if os.environ.get("SIM_NO_BROWSER") != "1":
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nSimulación finalizada.")
