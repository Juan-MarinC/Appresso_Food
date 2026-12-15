"""Acceso del equipo: inicio de sesión con correo y contraseña, y qué secciones ve cada rol.

[EXPOSICIÓN] CÓMO SE PROTEGE LA VERSIÓN ADMINISTRADOR
- La contraseña se guarda cifrada con scrypt (sal al azar por usuario); nunca en texto ni en /logs.
- Al entrar, la cookie lleva un token al azar (HttpOnly, SameSite=Lax) y la base solo guarda su SHA-256.
- Cada página o API del equipo declara su sección con `requiere("cocina")`; el rol decide si la ve.
- Tras 5 intentos fallidos contra un correo desde una misma IP, esa IP no puede probar ese correo en 15 minutos. El
  dueño del correo sí entra desde otra parte: si no, cualquiera que lo conozca podría dejarlo por fuera. Contra un
  ataque repartido entre muchas IP hay un tope por correo, que no aplica a las redes desde donde esa persona ya entró.
"""

import hashlib
import hmac
import ipaddress
import logging
import os
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import quote, urlparse

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from appresso_food.nucleo import storage
from appresso_food.web import templates

router = APIRouter()

COOKIE = "appresso_sesion"
DURACION = timedelta(hours=12)
MIN_CONTRASENA = 10
MAX_INTENTOS, VENTANA_INTENTOS = 5, 15 * 60  # 5 fallos en 15 minutos por IP y correo
MAX_INTENTOS_IP = 20  # por IP entre todos los correos: en el local todos salen por el mismo wifi
MAX_INTENTOS_CORREO = 50  # por correo entre todas las IP desde las que nunca ha entrado
ROLES_EQUIPO = ("admin", "cajero", "cocina", "repartidor")

# Secciones de la versión administrador: (clave, título, ruta, descripción). "herramientas" agrupa lo técnico/académico.
SECCIONES = [
    ("cocina", "Cocina y despacho", "/cocina", "Cola de pedidos, domicilios por despachar y deshacer."),
    ("facturas", "Facturas y pagos", "/facturas", "Facturas, notas crédito, pagos y comprobantes."),
    ("panel", "Panel del negocio", "/panel", "Ventas, patrones, empleados, calidad de datos e integridad."),
    ("dashboard", "Dashboard", "/dashboard", "Más vendidos, pronóstico, sedes y grafo de barrios."),
    ("administracion", "Administración", "/administracion", "Productos, categorías y usuarios del equipo."),
    ("herramientas", "Pasarela de pagos", "/transacciones", "Transacciones recibidas por la API."),
    ("herramientas", "Antifraude", "/antifraude", "Ventana deslizante, reglas y anomalías."),
    ("herramientas", "Registro técnico", "/logs", "Cada petición que llega a la app."),
    ("herramientas", "IA", "/ia", "Clasificador de fraude, anomalías y demanda."),
    ("herramientas", "Laboratorio", "/laboratorio", "Complejidad de los algoritmos (Big O)."),
    ("herramientas", "Red de gestos", "/entrenar", "Entrenar la red del kiosko y ml5.js."),
    ("herramientas", "Proyecto final", "/proyecto", "Qué hace la app, cómo y para qué."),
]
PERMISOS = {
    "admin": {"cocina", "facturas", "clientes", "panel", "dashboard", "administracion", "herramientas"},
    "cajero": {"cocina", "facturas", "clientes"},
    "cocina": {"cocina"},
    "repartidor": {"cocina"},
}
NOMBRE_ROL = {"admin": "Administrador", "cajero": "Caja", "cocina": "Cocina", "repartidor": "Domicilios"}

_fallos = defaultdict(deque)  # (red, correo), (red, None) o (None, correo) -> momentos de los intentos fallidos
# shortcut: en memoria, se pierde al reiniciar; pasar a una tabla si se usan varios workers.
_redes_conocidas = defaultdict(set)  # correo -> redes desde donde ya entró bien
_SIN_BUSCAR = object()  # request.state.usuario puede ser None (sin sesión): esto marca "aún no se buscó"


# --- Contraseñas ---------------------------------------------------------------------------------------------------
def cifrar(contrasena: str) -> str:
    sal = secrets.token_bytes(16)
    clave = hashlib.scrypt(contrasena.encode(), salt=sal, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${sal.hex()}${clave.hex()}"


def verificar(contrasena: str, guardado: Optional[str]) -> bool:
    try:
        _, n, r, p, sal, clave = (guardado or "").split("$")
        calculada = hashlib.scrypt(contrasena.encode(), salt=bytes.fromhex(sal), n=int(n), r=int(r), p=int(p), dklen=len(clave) // 2)
    except ValueError:
        return False
    return hmac.compare_digest(calculada.hex(), clave)


def problema_contrasena(contrasena: str) -> Optional[str]:
    if len(contrasena) < MIN_CONTRASENA:
        return f"La contraseña debe tener al menos {MIN_CONTRASENA} caracteres."
    if contrasena.isdigit() or contrasena.isalpha():
        return "La contraseña debe mezclar letras con números o símbolos."
    return None


# --- Sesión y permisos ---------------------------------------------------------------------------------------------
def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def usuario(request: Request) -> Optional[dict]:
    """El usuario del equipo con sesión abierta en esta petición (o None). Se busca una sola vez por petición."""
    if getattr(request.state, "usuario", _SIN_BUSCAR) is _SIN_BUSCAR:
        token = request.cookies.get(COOKIE)
        fila = storage.session_user(_hash(token)) if token else None
        request.state.usuario = (
            {"id": fila[0], "nombre": fila[1], "email": fila[2], "rol": fila[3], "rol_nombre": NOMBRE_ROL.get(fila[3], fila[3])}
            if fila and fila[3] in ROLES_EQUIPO else None
        )
    return request.state.usuario


def permite(request: Request, seccion: str) -> bool:
    u = usuario(request)
    return bool(u) and seccion in PERMISOS.get(u["rol"], set())


def secciones_de(request: Request) -> list:
    u = usuario(request)
    return [s for s in SECCIONES if u and s[0] in PERMISOS.get(u["rol"], set())]


def exigir(request: Request, seccion: str) -> dict:
    """El usuario con permiso para la sección. Sin sesión: las páginas llevan al inicio de sesión y las APIs dan 401."""
    u = usuario(request)
    if u is None:
        if request.url.path.startswith("/api"):
            raise HTTPException(401, "Inicie sesión con una cuenta del equipo para usar esta ruta.")
        destino = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        raise HTTPException(303, "Inicie sesión", headers={"Location": f"/admin/login?siguiente={quote(destino)}"})
    if seccion not in PERMISOS.get(u["rol"], set()):
        raise HTTPException(403, f"Su rol ({u['rol_nombre']}) no tiene acceso a esta sección.")
    return u


def requiere(seccion: str):
    """Dependencia de FastAPI para proteger una ruta completa: dependencies=[auth.requiere("cocina")]."""
    def verificar_acceso(request: Request) -> dict:  # con anotación: FastAPI le pasa la petición, no un parámetro
        return exigir(request, seccion)
    return Depends(verificar_acceso)


# --- Límite de intentos --------------------------------------------------------------------------------------------
def _red(ip: str) -> str:
    """La IP, o su red /64 si es IPv6: una sola conexión trae 2^64 direcciones y podría usar una por intento."""
    try:
        direccion = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if direccion.version == 4 or direccion.ipv4_mapped:
        return str(getattr(direccion, "ipv4_mapped", None) or direccion)
    return str(ipaddress.ip_network((direccion, 64), strict=False))


def _bloqueado(red: str, email: str) -> bool:
    desde = time.monotonic() - VENTANA_INTENTOS
    recientes = lambda clave: sum(t > desde for t in _fallos.get(clave, ()))
    return (recientes((red, email)) >= MAX_INTENTOS or recientes((red, None)) >= MAX_INTENTOS_IP
            or (recientes((None, email)) >= MAX_INTENTOS_CORREO and red not in _redes_conocidas.get(email, ())))


def _anotar_fallo(red: str, email: str) -> None:
    ahora = time.monotonic()
    if len(_fallos) > 5000:  # no acumular en memoria lo que ya venció
        for clave in [c for c, t in _fallos.items() if ahora - t[-1] > VENTANA_INTENTOS]:
            del _fallos[clave]
    for clave, maximo in (((red, email), MAX_INTENTOS), ((red, None), MAX_INTENTOS_IP), ((None, email), MAX_INTENTOS_CORREO)):
        _fallos[clave].append(ahora)
        while len(_fallos[clave]) > maximo:  # con los últimos alcanza para decidir
            _fallos[clave].popleft()


def _destino_seguro(siguiente: str) -> str:
    """Solo rutas de esta misma app ("/cocina"), nunca otro sitio ("//malo.com", "https://..."). Los navegadores borran
    tabulaciones y saltos de línea y leen "\\" como "/", así que "/\t/malo.com" sería "//malo.com": se rechazan."""
    if any(c < " " or c == "\x7f" for c in siguiente) or "\\" in siguiente:
        return "/admin"
    partes = urlparse(siguiente)
    seguro = siguiente.startswith("/") and not siguiente.startswith("//") and not partes.scheme and not partes.netloc
    return siguiente if seguro else "/admin"


# --- Rutas ---------------------------------------------------------------------------------------------------------
@router.get("/admin/login")
async def pagina_login(request: Request, siguiente: str = "/admin"):
    if usuario(request):
        return RedirectResponse(_destino_seguro(siguiente), status_code=303)
    return templates.TemplateResponse("admin_login.html", {"request": request, "siguiente": _destino_seguro(siguiente)})


@router.post("/admin/login")
async def entrar(request: Request, email: str = Form(""), contrasena: str = Form(""), siguiente: str = Form("/admin")):
    email = email.strip()[:120]
    red = _red(request.client.host if request.client else "?")

    def error(mensaje: str, estado: int):
        return templates.TemplateResponse("admin_login.html", {"request": request, "siguiente": _destino_seguro(siguiente),
                                                               "error": mensaje, "email": email}, status_code=estado)

    if _bloqueado(red, email.lower()):
        return error("Demasiados intentos fallidos. Espere 15 minutos e intente de nuevo.", 429)
    fila = storage.user_for_login(email) if email else None
    # Se verifica aunque el correo no exista (con un hash de relleno) para que el tiempo no delate qué correos existen.
    valida = verificar(contrasena[:200], fila[5] if fila and fila[5] else _RELLENO)
    if not (fila and fila[5] and valida and fila[4] and fila[3] in ROLES_EQUIPO):
        _anotar_fallo(red, email.lower())
        return error("Correo o contraseña incorrectos.", 401)
    _fallos.pop((red, email.lower()), None)
    _redes_conocidas[email.lower()].add(red)
    token = secrets.token_urlsafe(32)
    storage.create_session(_hash(token), fila[0], (datetime.now() + DURACION).isoformat(timespec="seconds"))
    respuesta = RedirectResponse(_destino_seguro(siguiente), status_code=303)
    https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    respuesta.set_cookie(COOKIE, token, max_age=int(DURACION.total_seconds()), httponly=True, samesite="lax", secure=https, path="/")
    return respuesta


@router.post("/admin/salir")
async def salir(request: Request):
    token = request.cookies.get(COOKIE)
    if token:
        storage.delete_session(_hash(token))
    respuesta = RedirectResponse("/admin/login", status_code=303)
    respuesta.delete_cookie(COOKIE, path="/")
    return respuesta


@router.get("/admin")
async def inicio_admin(request: Request, u: dict = requiere("cocina")):
    return templates.TemplateResponse("admin_inicio.html", {"request": request, "secciones": secciones_de(request)})


def crear_admin_inicial() -> None:
    """Primer arranque: con APPRESSO_ADMIN_EMAIL y APPRESSO_ADMIN_PASSWORD crea el administrador si aún no tiene
    contraseña. No la cambia en los arranques siguientes (para eso: python -m appresso_food.equipo contrasena)."""
    email, contrasena = os.getenv("APPRESSO_ADMIN_EMAIL", "").strip(), os.getenv("APPRESSO_ADMIN_PASSWORD", "")
    if not (email and contrasena):
        return
    problema = problema_contrasena(contrasena)
    if problema:
        logging.getLogger("appresso").warning("APPRESSO_ADMIN_PASSWORD no se usó: %s", problema)
        return
    fila = storage.user_for_login(email)
    if fila and fila[5]:
        return
    user_id = fila[0] if fila else storage.create_user("Administrador", email, "admin", True)
    if fila and fila[3] != "admin":
        storage.update_user(user_id, fila[1], fila[2], "admin", True)
    storage.set_password(user_id, cifrar(contrasena))


_RELLENO = cifrar(secrets.token_urlsafe(16))  # hash de una contraseña que nadie conoce
templates.env.globals.update(usuario_equipo=usuario, secciones_equipo=secciones_de)
