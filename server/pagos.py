"""Pagos con Stripe para Eros.

Reglas de la casa:
- La clave secreta (sk_live_...) vive SOLO en el servidor: en el .env local y en las
  variables de entorno de Render. Nunca viaja al navegador, nunca se escribe en logs,
  nunca se guarda en el repositorio.
- La tarjeta la escribe el alumno en la pagina de Stripe (Checkout hospedado). Eros
  nunca ve ni toca el numero de tarjeta.
- El pedido se crea con idempotencia: dos clics seguidos no generan dos cobros.
- El credito se anota UNA sola vez por sesion de pago (idempotencia por cs_...).
- Si el disco efimero de Render se borra, el saldo se reconstruye desde Stripe
  (reconciliacion): una sesion pagada se acredita de nuevo aunque ya no este el archivo.

Todo lo que puede fallar se levanta como ErrorPago con un mensaje que el alumno puede leer.
"""
import hashlib
import hmac
import json
import os
import pathlib
import re
import threading
import time

import httpx

RAIZ = pathlib.Path(__file__).resolve().parent.parent


def _leer_env_local() -> None:
    """Carga las claves de pago del .env local (en Render ya vienen por entorno)."""
    archivo = RAIZ / ".env"
    if not archivo.exists():
        return
    try:
        for linea in archivo.read_text(encoding="utf-8-sig").splitlines():
            linea = linea.strip()
            if not linea or linea.startswith("#") or "=" not in linea:
                continue
            k, v = linea.split("=", 1)
            k = k.strip()
            if k.startswith("STRIPE_") or k in ("COSTO_MENSAJE_USD", "DATOS_DIR"):
                os.environ.setdefault(k, v.strip().strip('"').strip("'"))
    except Exception:
        pass


_leer_env_local()

DATOS = pathlib.Path(os.environ.get("DATOS_DIR") or (RAIZ / "datos")).resolve()
ARCHIVO_COMPRAS = DATOS / "compras.json"
ARCHIVO_SALDOS = DATOS / "saldos.json"

API = (os.environ.get("STRIPE_API") or "https://api.stripe.com/v1").rstrip("/")
VERSION_API = "2024-06-20"
MONEDA = "usd"

# ------------------------------------------------------------------ planes
# Se vende MENSAJES, no tokens crudos: un mensaje es una respuesta completa y el tope lo pone
# MAX_TOKENS del servidor. Vendiendo tokens, una sola respuesta larga (hasta 20k tokens) se
# comeria el saldo de golpe y el alumno no podria calcular cuanto le queda. El mensaje es
# predecible para el y para el costo: ~US$ 0,006 cada uno, incluyendo reintentos.
# El precio por mensaje baja al subir de plan: engancha a comprar el paquete grande.
# Matematica (costo estimado US$ 0,006 por mensaje, comision Stripe 2,9% + US$ 0,30):
#   Inicio    10 -> 400  msg | modelo 2,40 | Stripe 0,59 | neto 7,01 (70%)
#   Curso     25 -> 1200 msg | modelo 7,20 | Stripe 1,03 | neto 16,77 (67%)
#   Semestre  50 -> 2800 msg | modelo 16,80| Stripe 1,75 | neto 31,45 (63%)
#   Pro      100 -> 6500 msg | modelo 39,00| Stripe 3,20 | neto 57,80 (58%)
# Si el costo real medido es 0,003 (el normal), el margen sube ~10 puntos en cada plan.
PRECIOS = [
    {"id": "inicio", "nombre": "Inicio", "usd": 10, "mensajes": 400,
     "nota": "para probar sin compromiso", "destacado": False},
    {"id": "curso", "nombre": "Curso", "usd": 25, "mensajes": 1200,
     "nota": "el más elegido por los alumnos", "destacado": True},
    {"id": "semestre", "nombre": "Semestre", "usd": 50, "mensajes": 2800,
     "nota": "aguanta todo el semestre", "destacado": False},
    {"id": "pro", "nombre": "Pro", "usd": 100, "mensajes": 6500,
     "nota": "mejor precio por mensaje", "destacado": False},
]

CANDADO = threading.RLock()
_RECONCILIACION = {"hilo": None, "ultima": 0.0}
_RE_SESION = re.compile(r"^cs_[A-Za-z0-9_]{8,120}$")


class ErrorPago(Exception):
    """Falla de pago con un mensaje apto para mostrarle al alumno."""

    def __init__(self, mensaje: str):
        super().__init__(mensaje)
        self.mensaje = mensaje


# ------------------------------------------------------------------ claves
def _env(nombre: str) -> str:
    v = (os.environ.get(nombre) or "").strip()
    return v.strip('"').strip("'").strip()


def clave_secreta() -> str:
    """sk_live_... Lee del entorno en cada llamada (Render la inyecta al arrancar)."""
    return _env("STRIPE_SECRET_KEY")


def clave_publica() -> str:
    return _env("STRIPE_PUBLISHABLE_KEY")


def webhook_secreto() -> str:
    return _env("STRIPE_WEBHOOK_SECRET")


def activo() -> bool:
    """True si hay clave secreta cargada. Sin clave, la tienda se muestra apagada."""
    return bool(clave_secreta())


def plan_por_id(plan_id: str):
    buscado = (plan_id or "").strip().lower()
    for p in PRECIOS:
        if p["id"] == buscado:
            return p
    return None


def publicos() -> list:
    """Lo que ve el navegador: precios y mensajes. Nada de ids internos de Stripe."""
    return [{"id": p["id"], "nombre": p["nombre"], "usd": p["usd"], "mensajes": p["mensajes"],
             "nota": p["nota"], "destacado": p["destacado"],
             "por_dolar": round(p["mensajes"] / p["usd"])} for p in PRECIOS]


# ------------------------------------------------------------------ archivos
def _leer(archivo: pathlib.Path, por_defecto):
    for _ in range(3):
        try:
            if not archivo.exists():
                return por_defecto()
            return json.loads(archivo.read_text(encoding="utf-8"))
        except Exception:
            time.sleep(0.05)
    return por_defecto()


def _guardar(archivo: pathlib.Path, datos) -> None:
    archivo.parent.mkdir(parents=True, exist_ok=True)
    tmp = archivo.with_suffix(".tmp")
    tmp.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(archivo)


def compras() -> dict:
    d = _leer(ARCHIVO_COMPRAS, dict)
    if not isinstance(d, dict):
        d = {}
    d.setdefault("sesiones", {})
    return d


def saldos() -> dict:
    d = _leer(ARCHIVO_SALDOS, dict)
    return d if isinstance(d, dict) else {}


def saldo(alias: str) -> int:
    """Mensajes comprados que le quedan al alumno."""
    if not alias:
        return 0
    reg = saldos().get(alias) or {}
    return max(0, int(reg.get("extra") or 0))


def comprados(alias: str) -> int:
    if not alias:
        return 0
    return int((saldos().get(alias) or {}).get("comprado") or 0)


def gastar(alias: str) -> bool:
    """Descuenta un mensaje comprado. False si no habia saldo."""
    if not alias:
        return False
    with CANDADO:
        d = saldos()
        reg = d.get(alias)
        if not reg or int(reg.get("extra") or 0) <= 0:
            return False
        reg["extra"] = int(reg["extra"]) - 1
        reg["gastado"] = int(reg.get("gastado") or 0) + 1
        _guardar(ARCHIVO_SALDOS, d)
        return True


def devolver(alias: str) -> None:
    """Si el mensaje fallo antes de escribir, el credito comprado vuelve."""
    if not alias:
        return
    with CANDADO:
        d = saldos()
        reg = d.get(alias)
        if not reg:
            return
        reg["extra"] = int(reg.get("extra") or 0) + 1
        reg["gastado"] = max(0, int(reg.get("gastado") or 0) - 1)
        _guardar(ARCHIVO_SALDOS, d)


# ------------------------------------------------------------------ Stripe
def _cabeceras() -> dict:
    sk = clave_secreta()
    return {"Authorization": "Bearer " + sk, "Stripe-Version": VERSION_API}


def _pedir(metodo: str, ruta: str, datos=None, params=None, idem: str = "") -> dict:
    if not activo():
        raise ErrorPago("Los pagos no están habilitados todavía. Avisale al profe.")
    cab = _cabeceras()
    if idem:
        cab["Idempotency-Key"] = idem
    try:
        with httpx.Client(timeout=25.0) as cliente:
            r = cliente.request(metodo, API + ruta, data=datos, params=params, headers=cab)
    except httpx.HTTPError:
        raise ErrorPago("No pude hablar con Stripe. Probá de nuevo en unos segundos.")
    if r.status_code >= 400:
        mensaje = "Stripe rechazó el pedido (" + str(r.status_code) + ")."
        try:
            detalle = (r.json().get("error") or {}).get("message")
            if detalle:
                mensaje = str(detalle)[:220]
        except Exception:
            pass
        raise ErrorPago(mensaje)
    try:
        return r.json()
    except Exception:
        raise ErrorPago("Respuesta ilegible de Stripe.")


def _base(base_url: str) -> str:
    """URL publica del sitio, sin barra final y forzando https cuando corresponde."""
    base = (base_url or "").strip().rstrip("/")
    if not base.startswith("http"):
        base = "https://" + base.lstrip("/")
    if base.startswith("http://") and "127.0.0.1" not in base and "localhost" not in base:
        base = "https://" + base[len("http://"):]
    return base


def crear_checkout(alias: str, plan_id: str, base_url: str) -> dict:
    """Crea (o reusa) la pagina de pago de Stripe para ese alumno y ese plan."""
    plan = plan_por_id(plan_id)
    if not plan:
        raise ErrorPago("Ese plan no existe.")
    alias = (alias or "").strip()[:80]
    if not alias:
        raise ErrorPago("Entrá con tu alias antes de comprar.")
    base = _base(base_url)
    franja = int(time.time() // 600)                     # 10 minutos: el mismo clic reusa la sesion
    idem = "eros-" + hashlib.sha256((alias + "|" + plan["id"] + "|" + str(franja)).encode()).hexdigest()[:40]
    producto = "Eros · " + str(plan["mensajes"]) + " mensajes"
    datos = {
        "mode": "payment",
        "locale": "es",
        "client_reference_id": alias,
        "success_url": base + "/pago?sesion={CHECKOUT_SESSION_ID}",
        "cancel_url": base + "/?pago=cancelado",
        "expires_at": int(time.time()) + 30 * 60,
        "line_items[0][quantity]": 1,
        "line_items[0][price_data][currency]": MONEDA,
        "line_items[0][price_data][unit_amount]": plan["usd"] * 100,
        "line_items[0][price_data][product_data][name]": producto,
        "line_items[0][price_data][product_data][description]": str(plan["mensajes"]) +
        " respuestas de Eros (plan " + plan["nombre"] + ")",
        "metadata[alias]": alias,
        "metadata[plan]": plan["id"],
        "metadata[mensajes]": str(plan["mensajes"]),
        "payment_intent_data[metadata][alias]": alias,
        "payment_intent_data[metadata][plan]": plan["id"],
        "payment_intent_data[metadata][mensajes]": str(plan["mensajes"]),
        "payment_intent_data[description]": "Eros · " + plan["nombre"],
    }
    j = _pedir("POST", "/checkout/sessions", datos=datos, idem=idem)
    sesion = {"id": j.get("id"), "url": j.get("url"), "estado": j.get("status") or "open",
              "alias": alias, "plan": plan["id"], "mensajes": plan["mensajes"],
              "usd": plan["usd"], "monto": (j.get("amount_total") or plan["usd"] * 100) / 100,
              "creada": time.time()}
    if not sesion["id"] or not sesion["url"]:
        raise ErrorPago("Stripe no devolvió el enlace de pago. Probá otra vez.")
    with CANDADO:
        d = compras()
        previo = d["sesiones"].get(sesion["id"]) or {}
        previo.update({"alias": alias, "plan": plan["id"], "mensajes": plan["mensajes"],
                       "usd": plan["usd"], "estado": previo.get("estado") or "abierta",
                       "creada": previo.get("creada") or sesion["creada"]})
        d["sesiones"][sesion["id"]] = previo
        _guardar(ARCHIVO_COMPRAS, d)
    return sesion


def estado_sesion(sesion_id: str) -> dict:
    """Consulta a Stripe (nunca al navegador) si esa sesion ya se pago."""
    sid = (sesion_id or "").strip()
    if not _RE_SESION.match(sid):
        raise ErrorPago("Código de pago inválido.")
    j = _pedir("GET", "/checkout/sessions/" + sid)
    meta = j.get("metadata") or {}
    return {"id": j.get("id"), "estado": j.get("payment_status") or j.get("status") or "?",
            "pagado": (j.get("payment_status") == "paid"),
            "alias": meta.get("alias") or j.get("client_reference_id") or "",
            "plan": meta.get("plan") or "",
            "mensajes": int(meta.get("mensajes") or 0),
            "monto": (j.get("amount_total") or 0) / 100}


# ------------------------------------------------------------------ acreditar
def acreditar(sesion_id: str, alias: str, plan: str, mensajes: int, monto: float, origen: str = "") -> dict:
    """Suma los mensajes al alumno. Idempotente: una sesion paga se acredita una vez."""
    plan_real = plan_por_id(plan)
    if not mensajes:
        mensajes = int(plan_real["mensajes"]) if plan_real else 0
    if not alias or not mensajes or not sesion_id:
        raise ErrorPago("Datos de pago incompletos.")
    with CANDADO:
        d = compras()
        previo = d["sesiones"].get(sesion_id) or {}
        if previo.get("acreditado"):
            return {"nuevo": False, "mensajes": 0, "alias": alias,
                    "saldo": int((saldos().get(alias) or {}).get("extra") or 0)}
        d["sesiones"][sesion_id] = {**previo, "alias": alias, "plan": plan,
                                    "mensajes": int(mensajes), "usd": float(monto),
                                    "estado": "pagada", "acreditado": True,
                                    "acreditada": time.time(), "origen": origen[:40]}
        _guardar(ARCHIVO_COMPRAS, d)
        s = saldos()
        reg = s.setdefault(alias, {"extra": 0, "comprado": 0, "gastado": 0, "usd": 0.0, "compras": 0})
        reg["extra"] = int(reg.get("extra") or 0) + int(mensajes)
        reg["comprado"] = int(reg.get("comprado") or 0) + int(mensajes)
        reg["usd"] = round(float(reg.get("usd") or 0) + float(monto), 2)
        reg["compras"] = int(reg.get("compras") or 0) + 1
        reg["ultima"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _guardar(ARCHIVO_SALDOS, s)
        return {"nuevo": True, "mensajes": int(mensajes), "alias": alias,
                "saldo": int(reg["extra"])}


def firma_ok(cuerpo: bytes, cabecera: str, tolerancia: int = 300) -> bool:
    """Verifica la firma del webhook (Stripe-Signature: t=...,v1=...)."""
    secreto = webhook_secreto()
    if not secreto or not cabecera:
        return False
    partes = {}
    for trozo in cabecera.split(","):
        if "=" in trozo:
            k, v = trozo.split("=", 1)
            partes.setdefault(k.strip(), []).append(v.strip())
    try:
        sello = int((partes.get("t") or ["0"])[0])
    except Exception:
        return False
    if abs(time.time() - sello) > tolerancia:
        return False
    esperado = hmac.new(secreto.encode(), str(sello).encode() + b"." + cuerpo,
                        hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(esperado, v) for v in (partes.get("v1") or []))


# ------------------------------------------------------------------ reconciliacion
def reconciliar(maximo: int = 100) -> int:
    """Vuelve a acreditar lo pagado que falte (el disco de Render es efimero)."""
    if not activo():
        return 0
    try:
        j = _pedir("GET", "/checkout/sessions",
                   params={"limit": maximo, "status": "complete"})
    except ErrorPago:
        return 0
    nuevos = 0
    conocidas = compras()["sesiones"]
    for s in (j.get("data") or []):
        if s.get("payment_status") != "paid":
            continue
        meta = s.get("metadata") or {}
        alias, plan = meta.get("alias"), meta.get("plan")
        if not alias or not plan:
            continue
        if (conocidas.get(s.get("id")) or {}).get("acreditado"):
            continue
        try:
            r = acreditar(s["id"], alias, plan, int(meta.get("mensajes") or 0),
                          (s.get("amount_total") or 0) / 100, "reconciliacion")
            if r["nuevo"]:
                nuevos += 1
        except ErrorPago:
            continue
    _RECONCILIACION["ultima"] = time.time()
    return nuevos


def _bucle_reconciliacion() -> None:
    time.sleep(45)
    while True:
        try:
            reconciliar()
        except Exception:
            pass
        time.sleep(600)


def iniciar_reconciliacion() -> None:
    """Un hilo de fondo que repara los saldos cada 10 minutos. Nunca rompe el arranque."""
    if _RECONCILIACION["hilo"] or not activo():
        return
    hilo = threading.Thread(target=_bucle_reconciliacion, name="eros-pagos", daemon=True)
    _RECONCILIACION["hilo"] = hilo
    hilo.start()


# ------------------------------------------------------------------ informe
def resumen(costo_estimado: float = 0.006) -> dict:
    """Numeros para el panel: recaudado, vendido, costo del modelo y margen."""
    d = compras()
    sesiones = d["sesiones"]
    pagadas = [s for s in sesiones.values() if s.get("acreditado")]
    abiertas = [s for s in sesiones.values() if s.get("estado") == "abierta" and not s.get("acreditado")]
    recaudado = round(sum(float(s.get("usd") or 0) for s in pagadas), 2)
    mensajes = sum(int(s.get("mensajes") or 0) for s in pagadas)
    costo_modelo = round(mensajes * float(costo_estimado), 2)
    comision = round(sum(float(s.get("usd") or 0) * 0.029 + 0.30 for s in pagadas), 2)
    neto = round(recaudado - comision - costo_modelo, 2)
    por_plan = {}
    for s in pagadas:
        reg = por_plan.setdefault(s.get("plan") or "?", {"ventas": 0, "usd": 0.0, "mensajes": 0})
        reg["ventas"] += 1
        reg["usd"] = round(reg["usd"] + float(s.get("usd") or 0), 2)
        reg["mensajes"] += int(s.get("mensajes") or 0)
    cola = sorted(((s.get("creada") or 0, sid, s) for sid, s in sesiones.items()), reverse=True)[:40]
    return {
        "activo": activo(),
        "recaudado": recaudado,
        "ventas": len(pagadas),
        "mensajes_vendidos": mensajes,
        "pendientes": len(abiertas),
        "comision_stripe": comision,
        "costo_modelo": costo_modelo,
        "costo_por_mensaje": float(costo_estimado),
        "neto": neto,
        "margen_pct": round(100 * neto / recaudado, 1) if recaudado else 0.0,
        "por_plan": por_plan,
        "ultimas": [{"sesion": sid, "alias": s.get("alias"), "plan": s.get("plan"),
                     "usd": s.get("usd"), "mensajes": s.get("mensajes"),
                     "estado": "pagada" if s.get("acreditado") else s.get("estado"),
                     "fecha": time.strftime("%Y-%m-%d %H:%M", time.localtime(s.get("creada") or 0))}
                    for _, sid, s in cola],
    }
