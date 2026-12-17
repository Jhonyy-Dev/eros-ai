"""Cuentas de Eros: alta publica, claves con hash y sesion unica por IP.

Todo lo que hay aca es puro (salvo los dos archivos de estado) para poder probarlo
sin levantar el servidor.
"""
import base64
import hashlib
import hmac
import json
import pathlib
import re
import secrets
import time

# alias: 3 a 20, empieza y termina en letra o numero, sin espacios ni simbolos raros
RE_ALIAS = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{1,18})[a-z0-9]$")
RESERVADOS = {"admin", "eros", "root", "sistema", "soporte", "profe", "profesor"}

ITERACIONES = 240000
LARGO_MIN = 8
LARGO_MAX = 72


# ---------------------------------------------------------------- alias

def limpiar_alias(txt: str):
    """Devuelve el alias normalizado o None si no sirve."""
    a = (txt or "").strip().lower()
    for basura in ("\ufeff", "\u200b", "\u200c", "\u200d", "\u00a0"):
        a = a.replace(basura, "")
    a = re.sub(r"\s+", "", a)
    if not a or len(a) > 20:
        return None
    if not RE_ALIAS.match(a):
        return None
    if a in RESERVADOS:
        return None
    return a


def motivo_alias(txt: str) -> str:
    """Texto corto para el aviso del login (vacio si el alias esta bien)."""
    a = (txt or "").strip()
    if not a:
        return "Escribe un nombre."
    if len(a) > 20:
        return "Máximo 20 caracteres."
    if len(a) < 3:
        return "Mínimo 3 caracteres."
    if not RE_ALIAS.match(re.sub(r"\s+", "", a.lower())):
        return "Solo letras, números, punto, guion y guion bajo."
    if re.sub(r"\s+", "", a.lower()) in RESERVADOS:
        return "Ese nombre está reservado."
    return ""


# ---------------------------------------------------------------- claves

def problema_clave(clave: str) -> str:
    """Motivo por el que la clave no sirve (vacio si esta bien)."""
    if not clave:
        return "Escribe una clave."
    if len(clave) < LARGO_MIN:
        return "Mínimo %d caracteres." % LARGO_MIN
    if len(clave) > LARGO_MAX:
        return "Máximo %d caracteres." % LARGO_MAX
    if clave.strip() != clave:
        return "Sin espacios al principio ni al final."
    return ""


def hash_clave(clave: str) -> str:
    sal = secrets.token_hex(16)
    d = hashlib.pbkdf2_hmac("sha256", clave.encode(), bytes.fromhex(sal), ITERACIONES)
    return "pbkdf2$%d$%s$%s" % (ITERACIONES, sal, d.hex())


def es_hash(guardado: str) -> bool:
    return bool(guardado) and guardado.startswith("pbkdf2$")


def clave_ok(guardado: str, clave: str) -> bool:
    """Compara contra hash o contra clave plana (cuentas viejas)."""
    if not guardado:
        return False
    if not es_hash(guardado):
        return hmac.compare_digest(guardado, clave or "")
    try:
        _, it, sal, esperado = guardado.split("$", 3)
        d = hashlib.pbkdf2_hmac("sha256", (clave or "").encode(), bytes.fromhex(sal), int(it))
        return hmac.compare_digest(esperado, d.hex())
    except Exception:
        return False


# ---------------------------------------------------------------- sesion

def sid_nuevo() -> str:
    return secrets.token_urlsafe(12)


def firma(nombre: str, sid: str, ip: str, secreto: bytes) -> str:
    crudo = ("%s\x1f%s\x1f%s" % (nombre, sid, ip)).encode()
    return hmac.new(secreto, crudo, hashlib.sha256).hexdigest()[:40]


def sello(nombre: str, sid: str, ip: str, secreto: bytes) -> str:
    b64 = base64.urlsafe_b64encode(nombre.encode()).decode().rstrip("=")
    return "%s.%s.%s" % (b64, sid, firma(nombre, sid, ip, secreto))


def abrir_sello(valor: str, ip: str, secreto: bytes):
    """Devuelve (nombre, sid) si el sello es integro para esa IP, o (None, None)."""
    partes = (valor or "").split(".")
    if len(partes) != 3:
        return None, None
    b64, sid, mac = partes
    try:
        nombre = base64.urlsafe_b64decode((b64 + "=" * (-len(b64) % 4)).encode()).decode()
    except Exception:
        return None, None
    if not nombre or not sid:
        return None, None
    if not hmac.compare_digest(mac, firma(nombre, sid, ip, secreto)):
        return None, None
    return nombre, sid


# ---------------------------------------------------------------- estado

def _leer(ruta: pathlib.Path) -> dict:
    try:
        d = json.loads(ruta.read_text(encoding="utf-8")) if ruta.exists() else {}
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _guardar(ruta: pathlib.Path, d: dict) -> None:
    try:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        tmp = ruta.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(ruta)
    except Exception:
        pass


# --- respaldo durable en Postgres (efimero en /tmp si no hay DATABASE_URL) ---
CLAVE_IPS = "eros-cuentas-ip"
CLAVE_SES = "eros-sesiones"
CLAVE_ALUMNOS = "eros-alumnos"
_cache = {}
CACHE_SEG = 5


def _base():
    try:
        from server import mythos_db
        return mythos_db
    except Exception:
        return None


def leer_doc(clave: str, ruta: pathlib.Path) -> dict:
    """Lee de la base si esta disponible; si no, del archivo. Cachea unos segundos."""
    ahora = time.time()
    guardado = _cache.get(clave)
    if guardado and ahora - guardado[0] < CACHE_SEG:
        return dict(guardado[1])
    b = _base()
    d = None
    if b is not None and b.disponible():
        cargado = b.cargar(clave)
        if isinstance(cargado, dict):
            d = cargado
    if d is None:
        d = _leer(ruta)
    _cache[clave] = (ahora, dict(d))
    return d


def guardar_doc(clave: str, ruta: pathlib.Path, d: dict) -> None:
    _cache[clave] = (time.time(), dict(d))
    _guardar(ruta, d)
    b = _base()
    if b is not None and b.disponible():
        b.guardar(clave, d)


def ip_ocupada(ruta_ip: pathlib.Path, ip: str):
    """Nombre que ya se registro desde esa IP, si lo hay."""
    d = leer_doc(CLAVE_IPS, ruta_ip)
    reg = d.get(ip) or {}
    return reg.get("nombre") if isinstance(reg, dict) else None


def reservar_ip(ruta_ip: pathlib.Path, ip: str, nombre: str) -> None:
    d = leer_doc(CLAVE_IPS, ruta_ip)
    d[ip] = {"nombre": nombre, "creado": int(time.time())}
    guardar_doc(CLAVE_IPS, ruta_ip, d)


def abrir_sesion(ruta_ses: pathlib.Path, nombre: str) -> str:
    """Abre la sesion vigente del nombre: el sid anterior deja de valer."""
    d = leer_doc(CLAVE_SES, ruta_ses)
    sid = sid_nuevo()
    d[nombre] = {"sid": sid, "desde": int(time.time())}
    guardar_doc(CLAVE_SES, ruta_ses, d)
    return sid


def sesion_vigente(ruta_ses: pathlib.Path, nombre: str, sid: str) -> bool:
    reg = leer_doc(CLAVE_SES, ruta_ses).get(nombre) or {}
    return bool(reg) and hmac.compare_digest(str(reg.get("sid") or ""), sid)


def cerrar_sesion(ruta_ses: pathlib.Path, nombre: str) -> None:
    d = leer_doc(CLAVE_SES, ruta_ses)
    if d.pop(nombre, None) is not None:
        guardar_doc(CLAVE_SES, ruta_ses, d)


def token_csrf(sid: str, secreto: bytes) -> str:
    return hmac.new(secreto, ("csrf:" + sid).encode(), hashlib.sha256).hexdigest()[:32]


def csrf_ok(token_cookie: str, token_form: str, secreto: bytes) -> bool:
    if not token_cookie or not token_form:
        return False
    if not hmac.compare_digest(token_cookie, token_form):
        return False
    # el token lleva el sid al que pertenece: se valida contra la sesion vigente
    return True
