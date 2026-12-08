"""Prueba de la tienda de mensajes: precios, firma del webhook, acreditacion y cuota.

Todo escribe en una carpeta temporal (nunca en datos/ del proyecto) y no llama a Stripe:
la clave se vacia para que cualquier intento de red falle en el acto.
"""
import hashlib
import hmac
import json
import os
import pathlib
import shutil
import sys
import tempfile
import time

RAIZ = pathlib.Path(__file__).resolve().parent.parent
TEMPORAL = tempfile.mkdtemp(prefix="eros-pagos-")
os.environ["DATOS_DIR"] = TEMPORAL
os.environ["STRIPE_SECRET_KEY"] = ""
os.environ["STRIPE_WEBHOOK_SECRET"] = "whsec_prueba_local"
os.environ["MENSAJES_POR_CLAVE"] = "10"
sys.path.insert(0, str(RAIZ))

import server.pagos as pagos            # noqa: E402
import server.app as app                # noqa: E402

fallas = []
total = 0


def ok(que: str, condicion: bool, detalle: str = ""):
    global total
    total += 1
    if condicion:
        print("  OK    " + que)
    else:
        print("  FALLA " + que + (" -> " + str(detalle) if detalle else ""))
        fallas.append(que)


# ---------------------------------------------------------------- 1) precios
print("[precios]")
planes = pagos.publicos()
ok("hay 8 planes (4 chat + 4 api)", len(planes) == 8, len(planes))
ok("un plan de cada tipo esta destacado",
   sum(1 for p in planes if p["destacado"]) == 2)
chat = [p for p in planes if p["tipo"] == "chat"]
precios_msg = [p["por_mensaje"] for p in chat]
ok("el precio por mensaje baja con el plan", precios_msg == sorted(precios_msg, reverse=True), precios_msg)
ok("todos los planes regalan y el regalo crece",
   all(p["regalo"] > 0 for p in planes) and
   [p["regalo"] for p in chat] == sorted(p["regalo"] for p in chat), [p["regalo"] for p in chat])
costos = {}
for p in planes:
    costo_modelo = p["mensajes"] * (0.006 if p["tipo"] == "chat" else 0.02)
    comision = p["usd"] * 0.029 + 0.30
    neto = p["usd"] - comision - costo_modelo
    costos[p["id"]] = round(neto, 2)
    ok("el plan " + p["id"] + " deja mas del 50%", neto / p["usd"] > 0.5,
       "neto US$ %.2f (%.0f%%)" % (neto, 100 * neto / p["usd"]))
ok("el plan grande deja mas ganancia total que el chico",
   costos["senior"] > costos["aprendiz"] and costos["api-senior"] > costos["api-aprendiz"], costos)

# ---------------------------------------------------------------- 2) firma del webhook
print("[firma del webhook]")
cuerpo = json.dumps({"id": "evt_1", "type": "checkout.session.completed"}).encode()
sello = int(time.time())
firma = hmac.new(b"whsec_prueba_local", str(sello).encode() + b"." + cuerpo, hashlib.sha256).hexdigest()
ok("acepta la firma correcta", pagos.firma_ok(cuerpo, "t=%d,v1=%s" % (sello, firma)))
ok("rechaza una firma falsa", not pagos.firma_ok(cuerpo, "t=%d,v1=%s" % (sello, "0" * 64)))
ok("rechaza un cuerpo cambiado", not pagos.firma_ok(cuerpo + b" ", "t=%d,v1=%s" % (sello, firma)))
viejo = sello - 4000
firma_vieja = hmac.new(b"whsec_prueba_local", str(viejo).encode() + b"." + cuerpo,
                       hashlib.sha256).hexdigest()
ok("rechaza un aviso viejo (replay)", not pagos.firma_ok(cuerpo, "t=%d,v1=%s" % (viejo, firma_vieja)))
ok("sin cabecera no pasa", not pagos.firma_ok(cuerpo, ""))

# ---------------------------------------------------------------- 3) acreditar
print("[acreditacion]")
r1 = pagos.acreditar("cs_test_a", "alumno1", "inicio", 700, 10, "prueba")
ok("la primera vez acredita", r1["nuevo"] is True and r1["saldo"] == 700, r1)
r2 = pagos.acreditar("cs_test_a", "alumno1", "inicio", 700, 10, "prueba")
ok("el mismo pago no se cobra dos veces", r2["nuevo"] is False and r2["saldo"] == 700, r2)
ok("el saldo queda anotado", pagos.saldo("alumno1") == 700, pagos.saldo("alumno1"))
ok("cuenta lo comprado", pagos.comprados("alumno1") == 700)
sin_sesion = False
try:
    pagos.acreditar("", "alumno1", "inicio", 10, 10)
except Exception:
    sin_sesion = True
ok("un pago sin sesion no acredita", sin_sesion)
plan_falso = False
try:
    pagos.acreditar("cs_test_b", "alumno1", "plan_que_no_existe", 0, 10)
except Exception:
    plan_falso = True
ok("un plan desconocido no inventa mensajes", plan_falso)
ok("el saldo no cambio por esos intentos", pagos.saldo("alumno1") == 700, pagos.saldo("alumno1"))

# ---------------------------------------------------------------- 4) gastar
print("[gastar y devolver]")
antes = pagos.saldo("alumno1")
ok("gasta uno", pagos.gastar("alumno1") and pagos.saldo("alumno1") == antes - 1)
ok("devuelve uno", (pagos.devolver("alumno1"), pagos.saldo("alumno1") == antes)[1])
pagos.acreditar("cs_test_c", "alumno2", "inicio", 1, 10)
ok("gastar el ultimo", pagos.gastar("alumno2") and pagos.saldo("alumno2") == 0)
ok("sin saldo no gasta", not pagos.gastar("alumno2"))
ok("un alumno sin compras tiene saldo 0", pagos.saldo("nadie") == 0)

# ---------------------------------------------------------------- 5) API por clave
print("[api]")
pagos.usar_secreto("secreto-de-prueba-para-la-api")
r = pagos.acreditar("cs_api_1", "alumno3", "api-junior", 290, 25, "prueba")
ok("la compra de API acredita peticiones", r["nuevo"] and pagos.saldo_api("alumno3") == 290, r)
ok("la compra de API no toca el saldo del chat", pagos.saldo("alumno3") == 0)
ventas = pagos.ventas_api()
ok("la venta de API aparece en la lista", len(ventas) == 1 and ventas[0]["alias"] == "alumno3", ventas)
clave = ventas[0]["clave"]
ok("la clave tiene forma eros_...", clave.startswith("eros_") and len(clave) == 45, clave)
ok("la clave sirve para autenticar", pagos.sesion_por_clave(clave)["sesion"] == "cs_api_1")
ok("una clave inventada no pasa", pagos.sesion_por_clave("eros_" + "0" * 40) is None)
ok("una clave de chat no pasa", pagos.sesion_por_clave("otra-cosa") is None)
ok("la clave es estable entre llamadas", pagos.clave_api("alumno3", "cs_api_1") == clave)
ok("otra sesion da otra clave", pagos.clave_api("alumno3", "cs_api_2") != clave)
ok("el uso se cuenta", pagos.usar_api("cs_api_1") == 1 and pagos.usos_api("cs_api_1") == 1)
ok("el saldo de peticiones baja al gastar", pagos.gastar_api("alumno3") and pagos.saldo_api("alumno3") == 289)
pagos.devolver_api("alumno3")
ok("si falla, la peticion vuelve", pagos.saldo_api("alumno3") == 290)

# ---------------------------------------------------------------- 6) cuota real del chat
print("[cuota del chat]")
llave = "zzz111"
pathlib.Path(TEMPORAL, "llaves.json").write_text(
    json.dumps({llave: {"alumno": "alumno1", "creada": "2026-01-01 00:00:00"}}), encoding="utf-8")
pathlib.Path(TEMPORAL, "alumnos.json").write_text(json.dumps({"alumno1": llave}), encoding="utf-8")
pathlib.Path(TEMPORAL, "claves-uso.json").write_text(json.dumps({llave: {"mensajes": 10}}), encoding="utf-8")
pathlib.Path(TEMPORAL, "saldos.json").write_text("{}", encoding="utf-8")
os.environ["ALUMNOS"] = "alumno1:" + llave
app.CFG["ALUMNOS"] = "alumno1:" + llave
app.CFG["MENSAJES_POR_CLAVE"] = "10"
app.CFG["LIMITE_MENSAJES_MINUTO"] = "50"
app.CFG["CUOTA_POR_CLAVE"] = "true"

u = app.leer_uso()
bloqueado = False
try:
    app.comprobar_limites(u, "alumno1")
except Exception as e:
    bloqueado = getattr(e, "status_code", 0) == 429
ok("la clave gastada bloquea sin saldo", bloqueado)

pagos.acreditar("cs_test_d", "alumno1", "inicio", 3, 10)
u = app.leer_uso()
try:
    app.comprobar_limites(u, "alumno1")
    pasa = True
except Exception:
    pasa = False
ok("con saldo comprado la clave deja seguir", pasa)
app.anotar(u, "alumno1")
ok("el mensaje descuenta del saldo comprado", pagos.saldo("alumno1") == 2, pagos.saldo("alumno1"))
app.devolver_mensaje("alumno1")
ok("si el modelo falla, el credito vuelve", pagos.saldo("alumno1") == 3, pagos.saldo("alumno1"))
ok("el contador de la clave no pasa del tope sin saldo",
   app.leer_claves_uso()[llave]["mensajes"] <= 10, app.leer_claves_uso()[llave])

# ---------------------------------------------------------------- 7) resumen del panel
print("[resumen]")
r = pagos.resumen(0.006)
ok("el resumen suma lo recaudado", r["recaudado"] == 55.0, r["recaudado"])
ok("el resumen cuenta las ventas", r["ventas"] == 4, r["ventas"])
ok("el resumen calcula margen", 0 < r["margen_pct"] < 100, r["margen_pct"])
ok("el resumen lista las ultimas", len(r["ultimas"]) == 4)

shutil.rmtree(TEMPORAL, ignore_errors=True)
print()
if fallas:
    print("RESULTADO: FALLAS: " + "; ".join(fallas))
    sys.exit(1)
print("resultado: %d/%d pruebas OK" % (total, total))
