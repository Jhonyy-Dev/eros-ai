"""Guarda la memoria de Dark Mythos en Postgres (Neon o Supabase).

Si no hay DATABASE_URL, todo sigue funcionando con el archivo local de siempre:
la base es un respaldo durable, nunca un requisito para arrancar.

Formato: una tabla chica con dos documentos JSON (estado y log). Asi el bot no
cambia su forma de trabajar y la base solo evita que se pierda todo en cada deploy.
"""
import json
import os


def url() -> str:
    return (os.environ.get("DATABASE_URL") or "").strip()


def disponible() -> bool:
    return bool(url())


def _conexion():
    import psycopg                      # se importa aca para no romper si falta
    return psycopg.connect(url(), connect_timeout=8, autocommit=True)


def init() -> bool:
    if not disponible():
        return False
    try:
        with _conexion() as c, c.cursor() as cur:
            cur.execute("CREATE TABLE IF NOT EXISTS mythos ("
                        "id text PRIMARY KEY, datos jsonb NOT NULL, "
                        "actualizado timestamptz NOT NULL DEFAULT now())")
        return True
    except Exception:
        return False


def cargar(nombre: str):
    if not disponible():
        return None
    try:
        with _conexion() as c, c.cursor() as cur:
            cur.execute("SELECT datos FROM mythos WHERE id = %s", (nombre,))
            fila = cur.fetchone()
            if not fila:
                return None
            datos = fila[0]
            return json.loads(datos) if isinstance(datos, str) else datos
    except Exception:
        return None


def guardar(nombre: str, datos) -> bool:
    if not disponible():
        return False
    try:
        with _conexion() as c, c.cursor() as cur:
            cur.execute("INSERT INTO mythos (id, datos) VALUES (%s, %s) "
                        "ON CONFLICT (id) DO UPDATE SET datos = EXCLUDED.datos, actualizado = now()",
                        (nombre, json.dumps(datos, ensure_ascii=False)))
        return True
    except Exception:
        return False
