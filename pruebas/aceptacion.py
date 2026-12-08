"""Pruebas de aceptacion de Eros. Correr con la web arriba:
    python pruebas/aceptacion.py
No imprime la API_KEY en ningun momento.
"""
import hashlib
import hmac
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("EROS_URL") or "http://127.0.0.1:8090"
ALIAS = os.environ.get("EROS_ALIAS") or "profe"
CLAVE = os.environ.get("EROS_CLAVE") or "eros2026"
RAIZ = pathlib.Path(__file__).resolve().parent.parent


class Cookie:
    def __init__(self):
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())

    def pedir(self, ruta, datos=None, cabeceras=None):
        url = BASE + ruta
        cuerpo = urllib.parse.urlencode(datos).encode() if datos else None
        cab = {"Content-Type": "application/x-www-form-urlencoded"} if datos else {}
        cab.update(cabeceras or {})
        req = urllib.request.Request(url, data=cuerpo, headers=cab)
        try:
            r = self.opener.open(req, timeout=180)
            return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)


def limite_env(clave, por_defecto):
    for linea in (RAIZ / ".env").read_text(encoding="utf-8").splitlines():
        if linea.startswith(clave + "="):
            return int(linea.split("=", 1)[1])
    return por_defecto


def ok(nombre, condicion, detalle=""):
    print(("  OK   " if condicion else "  FALLA") + "  " + nombre + (("  -> " + str(detalle)) if detalle else ""))
    return condicion


def main():
    c = Cookie()
    exitos = []

    print("1) sin sesion, la raiz redirige al login")
    status, cuerpo, _ = c.pedir("/")
    exitos.append(ok("redireccion a /login", status in (200, 303, 307) and b"nombre" in cuerpo.lower(), status))

    print("2) login con usuario de prueba")
    status, cuerpo, _ = c.pedir("/login", {"nombre": ALIAS, "codigo": CLAVE})
    exitos.append(ok("login aceptado", status == 200 and b"nueva conversaci" in cuerpo.lower(), status))

    print("3) /api/estado con sesion")
    status, cuerpo, _ = c.pedir("/api/estado")
    est = json.loads(cuerpo)
    exitos.append(ok("sesion reconocida", est.get("sesion") is True and est.get("nombre") == ALIAS))
    exitos.append(ok("modelo visible correcto", est.get("modelo_visible") == "Eros AI/Sin sensura", est.get("modelo_visible")))
    exitos.append(ok("limites configurados", est.get("limite_dia") == limite_env("LIMITE_MENSAJES_DIA", 10) and est.get("limite_minuto") == limite_env("LIMITE_MENSAJES_MINUTO", 5),
                     (est.get("limite_dia"), est.get("limite_minuto"))))

    print("4) peticion real 'hola' en streaming")
    status, cuerpo, _ = c.pedir("/api/chat", None, {"Content-Type": "application/json"})
    # /api/chat espera JSON: se llama aparte
    pedido = json.dumps({"mensajes": [{"role": "user", "content": "hola"}], "max_tokens": 120}).encode()
    req = urllib.request.Request(BASE + "/api/chat", data=pedido,
                                headers={"Content-Type": "application/json"})
    try:
        r = c.opener.open(req, timeout=240)
        cuerpo_chat = r.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        cuerpo_chat = ""
        print("        limite o error:", e.code, e.read().decode("utf-8", "ignore")[:80])
    texto, eventos, backend = "", [], ""
    for linea in cuerpo_chat.split("\n\n"):
        if not linea.startswith("data: "):
            continue
        j = json.loads(linea[6:])
        eventos.append(j)
        if j.get("t"):
            texto += j["t"]
        if j.get("backend"):
            backend = j["backend"]
        if j.get("modelo") and not backend:
            backend = j.get("backend", "")
    aviso = next((e["aviso"] for e in eventos if e.get("aviso")), "")
    error = next((e.get("error") for e in eventos if e.get("error")), "")
    exitos.append(ok("llego texto en streaming", len(texto.strip()) > 3, repr(texto[:70])))
    exitos.append(ok("evento fin presente", any(e.get("fin") for e in eventos)))
    print("        backend usado:", backend or "(no informado)", "| aviso:", aviso or "-", "| error:", error or "-")

    print("5) limites: /api/estado refleja consumo")
    status, cuerpo, _ = c.pedir("/api/estado")
    est2 = json.loads(cuerpo)
    exitos.append(ok("se contó el mensaje", est2.get("usados_hoy", 0) >= 1, est2.get("usados_hoy")))
    exitos.append(ok("quedan menos mensajes", est2.get("restantes_hoy", 99) < 100, est2.get("restantes_hoy")))

    print("6) uso registrado y panel (con sesion de admin)")
    admin = Cookie()
    clave_admin = ""
    for linea in (RAIZ / ".env").read_text(encoding="utf-8").splitlines():
        if linea.startswith("ADMIN_CLAVE="):
            clave_admin = linea.split("=", 1)[1].strip()
    usuario_admin = ""
    for linea in (RAIZ / ".env").read_text(encoding="utf-8").splitlines():
        if linea.startswith("ADMIN_USER="):
            usuario_admin = linea.split("=", 1)[1].strip()
    secreto = ""
    for linea in (RAIZ / ".env").read_text(encoding="utf-8").splitlines():
        if linea.startswith("SESSION_SECRET="):
            secreto = linea.split("=", 1)[1].strip()
    ruta_admin = "/" + hmac.new((secreto or "eros-secreto").encode(),
                                b"eros-panel-militar", hashlib.sha256).hexdigest()[:12]
    admin.pedir(ruta_admin + "/entrar", {"usuario": usuario_admin, "clave": clave_admin})
    status, cuerpo, _ = admin.pedir("/api/uso")
    uso = json.loads(cuerpo)
    exitos.append(ok("uso por alumno registrado", any(a["nombre"] == ALIAS for a in uso.get("alumnos", []))))
    exitos.append(ok("tokens contados", uso.get("total_tokens", 0) > 0, uso.get("total_tokens")))
    status, cuerpo, _ = admin.pedir(ruta_admin + "/panel")
    exitos.append(ok("panel secreto responde", status == 200 and "Panel secreto".encode() in cuerpo))
    status, cuerpo, _ = c.pedir("/api/uso")
    exitos.append(ok("alumno no entra a /api/uso", status == 401, status))

    print("7) la key no aparece en lo que sirve el servidor")
    for ruta in ("/", "/login"):
        r = c.pedir(ruta)
        html = r[1].decode("utf-8", "ignore")
        exitos.append(ok("sin 'sk-or-' en " + ruta, "sk-or-" not in html))
    r = c.pedir("/api/estado")
    exitos.append(ok("sin 'sk-or-' en /api/estado", "sk-or-" not in r[1].decode("utf-8", "ignore")))

    print("8) logout")
    status, cuerpo, _ = c.pedir("/logout")
    exitos.append(ok("logout vuelve al login", status == 200 and b"nombre" in cuerpo.lower(), status))

    print("\nresultado: " + str(sum(1 for e in exitos if e)) + "/" + str(len(exitos)) + " pruebas OK")
    return 0 if all(exitos) else 1


if __name__ == "__main__":
    sys.exit(main())
