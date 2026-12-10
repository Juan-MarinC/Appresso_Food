"""Páginas HTML de la app de comidas: pedir, cocina, dashboard, cliente y laboratorio."""

import itertools
import secrets
import time
from collections import OrderedDict
from datetime import date, datetime
from typing import List, Optional

from fastapi import APIRouter, Body, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from appresso_food.antifraude import fraud_routes
from appresso_food.antifraude.fraud_service import STATUS_VALID
from appresso_food.api import gestos_api
from appresso_food.api.api_helpers import error_response, json_body, read_json_object
from appresso_food.nucleo import analitica, facturacion, mapa, ranking, runtime, storage
from appresso_food.nucleo.limpieza import duplicados, duplicados_ingenuo, nombre_propio, normalizar_texto, reporte_calidad
from appresso_food.nucleo.algorithms import (
    count_orders_per_client, count_orders_per_client_naive, find_order_linear, insertion_sort_by_total, merge_sort_by_date,
    recursive_total_sales, top_items, total_sales,
)
from appresso_food.nucleo.counter import OperationCounter
from appresso_food.nucleo.demo_data import generate_demo_orders
from appresso_food.nucleo.graph import RESTAURANT_NODE
from appresso_food.nucleo.growth import arithmetic_progression, infer_weekly_increase, weeks_to_reach
from appresso_food.nucleo.models import CHANNEL_DOMICILIO, CHANNEL_LOCAL, STATUS_ENTREGADO, OrderItem
from appresso_food.nucleo.regression import predict_sales_numpy
from appresso_food.nucleo.runtime import CoverageError, StockError
from appresso_food.web import templates

router = APIRouter()

SERVED_BY_COOKIE = "appresso_served_by"

# Fotos en static/img/menu (créditos en CREDITOS.md); un producto sin foto muestra el emoji de su categoría.
FOTOS_MENU = {
    "Papas Fritas": "papas-fritas", "Papas con Queso": "papas-con-queso", "Gaseosa": "gaseosa",
    "Malteada": "malteada", "Hamburguesa Clásica": "hamburguesa-clasica", "Hamburguesa Doble": "hamburguesa-doble",
    "Perro Caliente": "perro-caliente", "Pizza Personal": "pizza-personal", "Alitas BBQ x6": "alitas-bbq",
    "Ensalada César": "ensalada-cesar",
}

# Combos que se piden con gestos (1 a 4 dedos). Se muestran solo los que tienen todos sus productos en el menú.
# Kiosko: lo único que se le puede pedir a cocina (lista cerrada: no entra texto libre) y qué se ofrece de más.
# shortcut: las notas valen para todo el pedido y no descuentan menos inventario; pasar a notas por producto si hace falta.
NOTAS_COCINA = ["Sin lechuga", "Sin tomate", "Sin queso", "Sin salsa"]
EXTRAS_KIOSKO = ["Malteada", "Papas con Queso", "Gaseosa"]

COMBOS_GESTOS = [
    ("Combo clásico", [("Hamburguesa Clásica", 1), ("Papas Fritas", 1), ("Gaseosa", 1)]),
    ("Combo doble", [("Hamburguesa Doble", 1), ("Papas con Queso", 1), ("Malteada", 1)]),
    ("Combo perro", [("Perro Caliente", 1), ("Papas Fritas", 1), ("Gaseosa", 1)]),
    ("Combo pizza", [("Pizza Personal", 1), ("Gaseosa", 1)]),
]


def _combos(products) -> list:
    por_nombre = {p.name: p for p in products}
    combos = []
    for nombre, items in COMBOS_GESTOS:
        if all(producto in por_nombre for producto, _ in items):
            lineas = [(por_nombre[producto], cantidad) for producto, cantidad in items]
            combos.append({
                "numero": len(combos) + 1,
                "nombre": nombre,
                "lineas": lineas,
                "total": sum(p.price * cantidad for p, cantidad in lineas),
                "foto": FOTOS_MENU.get(items[0][0]),
            })
    return combos


def _common_context(request: Request) -> dict:
    top = ranking.most_ordered(5)
    return {
        "request": request,
        "products": storage.get_products(),
        "fotos": FOTOS_MENU,
        "neighborhoods": storage.get_neighborhood_names(),
        "top_products": top,
        "popular_product_names": {name for name, _ in top},
        "served_by": request.cookies.get(SERVED_BY_COOKIE, ""),
        "pedido_token": secrets.token_urlsafe(16),  # cada formulario nuevo trae el suyo
        "sedes_recogida": mapa.sedes_recogida(),
        "token_equipo": gestos_api.token_para(request) or "",  # solo el equipo del local puede dar descuentos
    }


@router.get("/")
async def home(request: Request):
    return templates.TemplateResponse("index.html", _common_context(request))


@router.get("/gestos")
async def gesture_order(request: Request):
    """Pedido de combos con gestos de la mano (ml5.js en el navegador); envía el mismo formulario a /pedidos."""
    context = _common_context(request)
    context["combos"] = _combos(context["products"])
    context["notas_cocina"] = NOTAS_COCINA
    por_nombre = {p.name: p for p in context["products"]}
    context["extras"] = [{"id": p.id, "nombre": p.name, "precio": p.price}
                         for p in map(por_nombre.get, EXTRAS_KIOSKO) if p]
    return templates.TemplateResponse("gestos.html", context)


# --- Entrenamiento de la red de gestos (ml5.neuralNetwork) ---
# Las claves son las de static/js/gestos-reglas.js (CLASES); aquí solo se les pone nombre para la página.
CLASES_GESTOS = [
    ("combo1", "1 dedo"), ("combo2", "2 dedos"), ("combo3", "3 dedos"), ("combo4", "4 dedos"),
    ("confirmar", "Pulgar arriba"), ("cancelar", "Puño"), ("ayuda", "Palma abierta"), ("nada", "Mano relajada u otra forma"),
]
MINIMO_EJEMPLOS = 30


@router.get("/entrenar")
async def train_page(request: Request):
    return templates.TemplateResponse("entrenar.html", {"request": request, "clases": CLASES_GESTOS, "minimo": MINIMO_EJEMPLOS,
                                                      "token": gestos_api.token_para(request) or ""})


# Red de /entrenar: 42 números de entrada, una capa oculta de 16 neuronas (la que ml5.neuralNetwork crea por defecto
# para clasificar) y una salida por gesto. Cada capa tiene un peso por conexión más un sesgo por neurona.
ENTRADAS_RED, OCULTAS_RED = 42, 16


@router.get("/privacidad")
async def privacy_page(request: Request):
    """Qué se hace con la cámara y con los datos (Ley 1581 de 2012)."""
    return templates.TemplateResponse("privacidad.html", {"request": request})


@router.get("/gestos/ml5")
async def ml5_page(request: Request):
    """Submódulo de exposición: cómo usa el kiosko ml5.js, sus límites, privacidad y la ley, con un laboratorio en vivo."""
    clases = len(CLASES_GESTOS)
    parametros = ENTRADAS_RED * OCULTAS_RED + OCULTAS_RED + OCULTAS_RED * clases + clases
    return templates.TemplateResponse("ml5.html", {
        "request": request, "clases": CLASES_GESTOS, "minimo": MINIMO_EJEMPLOS, "entradas": ENTRADAS_RED,
        "ocultas": OCULTAS_RED, "parametros": parametros, "pesos_kb": round(parametros * 4 / 1024, 1),
    })


@router.get("/proyecto")
async def project_page(request: Request):
    """Presentación del proyecto final: qué hace la web, cómo y para qué, bugs encontrados y cómo se resolvieron."""
    return templates.TemplateResponse("proyecto.html", {"request": request})


# --- Pantalla de turnos: lo que se prepara y lo que ya se puede recoger en el mostrador ---
LISTOS_EN_PANTALLA = 6


def _turno(order) -> dict:
    return {"numero": order.order_id, "cliente": (order.client or "").split(" ")[0]}  # solo el primer nombre en pantalla


@router.get("/turnos")
async def turns_page(request: Request):
    return templates.TemplateResponse("turnos.html", {"request": request})


@router.get("/api/turnos")
async def turns():
    """Pedidos del local: los que esperan en cocina y los últimos de hoy que cocina ya marcó como entregados."""
    return {
        "preparando": [_turno(o) for o in storage.get_pending_orders() if o.channel == CHANNEL_LOCAL],
        "listos": [_turno(o) for o in storage.get_orders_by_status(
            STATUS_ENTREGADO, CHANNEL_LOCAL, date.today().isoformat(), LISTOS_EN_PANTALLA)],  # solo los de hoy
    }


# ======================================================================
# [EXPOSICIÓN] VALIDACIÓN DEL PAGO DE UN PEDIDO
# Exige la pay_key del pedido (solo está en su página de confirmación) y una
# transacción VALID por el total exacto.
# ======================================================================
@router.post("/api/pedidos/{order_id}/pago")
def pay_order(order_id: int, idTxn: str = Body(..., min_length=1, max_length=64), clave: str = Body("", max_length=64)):
    """Une el pedido con su transacción de la pasarela: solo con la clave de la confirmación, y si la transacción
    quedó VALID por el total exacto del pedido."""
    order = storage.get_order(order_id)
    if order is None:
        raise HTTPException(404, f"No existe el pedido #{order_id}.")
    if not order.clave_valida(clave):
        raise HTTPException(403, "Este pedido solo se puede pagar desde su página de confirmación.")
    if order.paid_txn == idTxn:
        return {"ok": True, "pedido": order_id, "idTxn": idTxn}  # reintento del mismo pago
    txn = fraud_routes.get_service().repo.get_transaction(idTxn)
    if txn is None:
        raise HTTPException(404, f"No existe la transacción '{idTxn}'.")
    if txn.get("estado") != STATUS_VALID:
        raise HTTPException(409, f"La transacción quedó {txn.get('estado')}: no cuenta como pago.")
    factura = facturacion.factura_de(order_id)
    a_pagar = factura["total"] if factura else order.total  # con descuento, se paga el total de la factura
    if txn.get("valor") != a_pagar:
        raise HTTPException(409, f"Se pagaron {txn.get('valor')} y el pedido #{order_id} vale {a_pagar:g}.")
    if not storage.mark_order_paid(order_id, idTxn):
        raise HTTPException(409, "El pedido ya estaba pagado o esa transacción ya pagó otro pedido.")
    facturacion.registrar_pago(order_id, idTxn, txn.get("metodo_pago"), a_pagar)
    return {"ok": True, "pedido": order_id, "idTxn": idTxn}


# --- Avisos de ayuda desde el kiosko de gestos hacia cocina ---
# shortcut: viven en memoria, se pierden al reiniciar y no se comparten entre procesos; pasar a una tabla si se usan varios workers.
_avisos_ayuda: List[dict] = []
_ids_aviso = itertools.count(1)
AYUDA_SIN_REPETIR_S = 30  # un mismo gesto sostenido no debe llenar cocina de avisos


def _aviso_publico(aviso: dict, ahora: float) -> dict:
    return {"id": aviso["id"], "creado": aviso["creado"], "hace_segundos": int(ahora - aviso["ts"])}


@router.post("/api/ayuda", status_code=201)
async def ask_for_help():
    """Un cliente pide ayuda desde /gestos (palma abierta o botón)."""
    ahora = time.time()
    reciente = next((a for a in _avisos_ayuda if ahora - a["ts"] < AYUDA_SIN_REPETIR_S), None)
    if reciente:
        return JSONResponse(_aviso_publico(reciente, ahora), status_code=200)
    aviso = {"id": next(_ids_aviso), "creado": datetime.now().isoformat(timespec="seconds"), "ts": ahora}
    _avisos_ayuda.append(aviso)
    return _aviso_publico(aviso, ahora)


@router.get("/api/ayuda")
async def pending_help():
    ahora = time.time()
    return [_aviso_publico(a, ahora) for a in _avisos_ayuda]


@router.post("/api/ayuda/{aviso_id}/atender")
async def attend_help(aviso_id: int):
    aviso = next((a for a in _avisos_ayuda if a["id"] == aviso_id), None)
    if aviso is None:
        raise HTTPException(status_code=404, detail=f"No hay un aviso de ayuda pendiente con id {aviso_id}.")
    _avisos_ayuda.remove(aviso)
    return {"ok": True, "id": aviso_id}


# --- Pedidos ---
MAX_CANTIDAD = 50  # por producto; más que eso en un kiosko es un error de dedo
MAX_NOMBRE = 60
MAX_DIRECCION = 160
# Un doble clic o recargar la confirmación reenvía el mismo formulario: con su token se devuelve el pedido ya hecho.
# shortcut: en memoria y solo los últimos 200; pasar a una columna en orders si se usan varios workers.
_pedidos_por_token: "OrderedDict[str, runtime.OrderResult]" = OrderedDict()
PEDIDOS_RECORDADOS = 200


def _confirmacion(request: Request, result: runtime.OrderResult):
    return templates.TemplateResponse(
        "confirmacion.html",
        {
            "request": request,
            "order": result.order,
            "warnings": result.warnings,
            "factura": result.factura or facturacion.factura_de(result.order.order_id),
            "top_products": ranking.most_ordered(5),
            "preparacion_min": mapa.PREPARACION_MIN,
            "sede_info": mapa._sede(result.order.sede) if result.order.sede else None,
        },
    )


@router.get("/pedidos/{order_id}")
async def order_page(request: Request, order_id: int, clave: str = ""):
    """La confirmación otra vez (después de pagar, para ver la factura y adjuntar el comprobante): solo con la clave
    del pedido, la misma que lleva el enlace de pago."""
    order = storage.get_order(order_id)
    if order is None or not order.clave_valida(clave):
        raise HTTPException(404, f"No encontramos el pedido #{order_id}.")  # 404 también sin clave: no confirma que existe
    return _confirmacion(request, runtime.OrderResult(order=order, warnings=[]))


@router.post("/pedidos")
async def create_order(
    request: Request,
    client: str = Form(...),
    channel: str = Form(...),
    neighborhood: Optional[str] = Form(None),
    served_by: str = Form(""),
):
    form = await request.form()
    # ======================================================================
    # [EXPOSICIÓN] TOKEN DEL FORMULARIO
    # Evita crear el pedido dos veces por doble clic o recarga.
    # ======================================================================
    token = str(form.get("pedido_token") or "")[:64]
    if token in _pedidos_por_token:
        return _confirmacion(request, _pedidos_por_token[token])

    context = _common_context(request)

    def rechazar(mensaje: str):
        context["error"] = mensaje
        return templates.TemplateResponse("index.html", context, status_code=400)

    # Limpieza en la frontera: "ana  LÓPEZ" y "Ana López" quedan como el mismo cliente.
    client, served_by = nombre_propio(client), normalizar_texto(served_by)
    try:
        descuento = float(str(form.get("descuento") or "0").replace(",", "."))
    except ValueError:
        return rechazar("El descuento debe ser un número.")
    if descuento:
        # Un descuento lo da el cajero desde el equipo del local, no cualquiera que abra la URL pública.
        if not gestos_api.token_valido(request, form.get("token_equipo")):
            return rechazar("Los descuentos solo se aplican desde la caja del local.")
    if channel not in (CHANNEL_LOCAL, CHANNEL_DOMICILIO):
        return rechazar("Elige si el pedido es para el local o a domicilio.")
    if len(client) > MAX_NOMBRE or len(served_by) > MAX_NOMBRE:
        return rechazar(f"Los nombres pueden tener máximo {MAX_NOMBRE} caracteres.")

    product_ids = form.getlist("product_id")
    quantities = form.getlist("quantity")
    items = []
    for product_id_raw, quantity_raw in zip(product_ids, quantities):
        try:
            product_id, quantity = int(product_id_raw), int(quantity_raw or 0)
        except ValueError:
            return rechazar("Las cantidades y los productos deben ser números enteros.")
        if quantity <= 0:
            continue
        if quantity > MAX_CANTIDAD:
            return rechazar(f"Máximo {MAX_CANTIDAD} unidades por producto.")
        product = storage.get_product(product_id)
        if product:
            items.append(OrderItem(product_id=product.id, product_name=product.name, quantity=quantity, unit_price=product.price))

    if not items:
        return rechazar("Selecciona al menos un producto con cantidad mayor a cero.")

    # ======================================================================
    # [EXPOSICIÓN] DOMICILIO MARCADO EN EL MAPA
    # El navegador manda el punto (lat, lng) y la dirección; la sede, la ruta y el tiempo los recalcula el servidor.
    # ======================================================================
    entrega = None
    if channel == CHANNEL_DOMICILIO and (form.get("lat") or form.get("lng")):
        try:
            lat, lng = float(str(form.get("lat"))), float(str(form.get("lng")))
        except ValueError:
            return rechazar("La ubicación marcada en el mapa no es válida. Márcala de nuevo.")
        direccion = normalizar_texto(form.get("direccion") or "")
        if not direccion:
            return rechazar("Escribe la dirección de entrega (calle, número y apartamento o casa).")
        if len(direccion) > MAX_DIRECCION:
            return rechazar(f"La dirección puede tener máximo {MAX_DIRECCION} caracteres.")
        cotizacion = mapa.cotizar(lat, lng)
        if not cotizacion["ok"]:
            return rechazar(cotizacion["mensaje"])
        entrega = {**cotizacion, "lat": round(lat, 6), "lng": round(lng, 6), "direccion": direccion}
    elif channel == CHANNEL_DOMICILIO and not neighborhood:
        return rechazar("Marca en el mapa dónde te llevamos el pedido.")

    # Recoger en una sede: la hora la valida el servidor contra el horario de la sede (el kiosko no manda sede).
    recogida = None
    if channel == CHANNEL_LOCAL and form.get("recoger") and not form.get("sede"):
        return rechazar("Elige la sede donde recoges tu pedido.")
    if channel == CHANNEL_LOCAL and form.get("sede"):
        sede = str(form.get("sede"))
        hora, error = mapa.validar_recogida(sede, str(form.get("recoger_a") or ""))
        if error:
            return rechazar(error)
        recogida = {"sede": sede, "recoger_a": hora.isoformat(timespec="minutes")}

    try:
        result = runtime.place_order(
            client=client or "Cliente",
            channel=channel,
            neighborhood=neighborhood if channel == CHANNEL_DOMICILIO else None,
            items=items,
            served_by=served_by or None,
            para_llevar=form.get("para_llevar") == "1",
            notas=", ".join(n for n in NOTAS_COCINA if n in form.getlist("nota")) or None,
            descuento_pct=descuento,
            entrega=entrega,
            recogida=recogida,
        )
    except (CoverageError, StockError, facturacion.FacturaError) as exc:
        return rechazar(str(exc))

    if token:
        _pedidos_por_token[token] = result
        if len(_pedidos_por_token) > PEDIDOS_RECORDADOS:
            _pedidos_por_token.popitem(last=False)
    response = _confirmacion(request, result)
    if served_by:
        response.set_cookie(SERVED_BY_COOKIE, served_by, max_age=60 * 60 * 24 * 30)
    return response


@router.get("/api/domicilios/mapa")
async def delivery_map():
    """Sedes (con cobertura y si están abiertas) y grafo de barrios con coordenadas, para dibujar el mapa."""
    return mapa.datos_mapa()


@router.post("/api/domicilios/cotizar", openapi_extra=json_body({"lat": 6.2088, "lng": -75.5674}, "Punto exacto de entrega"))
async def delivery_quote(request: Request):
    """Qué sede atiende un punto del mapa y en cuánto llega. POST para que la ubicación no quede en la URL."""
    datos, error = await read_json_object(request)
    if error:
        return error
    try:
        lat, lng = float(datos.get("lat")), float(datos.get("lng"))
    except (TypeError, ValueError):
        return error_response(422, "UBICACION_INVALIDA", "Envíe lat y lng como números.")
    cotizacion = mapa.cotizar(lat, lng)
    return JSONResponse(cotizacion, status_code=200 if cotizacion["ok"] else 422)


@router.get("/cocina")
async def kitchen(request: Request):
    pending_orders = [storage.get_order(order_id) for order_id in runtime.pending_queue.as_list()]
    dispatch_list = runtime.dispatch_heap.as_priority_list()
    undo_preview = runtime.undo_stack.peek()
    return templates.TemplateResponse(
        "cocina.html",
        {
            "request": request,
            "pending_orders": [o for o in pending_orders if o],
            "dispatch_list": dispatch_list,
            "domicilios": {e.order_id: storage.get_order(e.order_id) for e in dispatch_list},  # sede y dirección
            "undo_preview": undo_preview,
            "token": gestos_api.token_para(request) or "",
        },
    )


# ======================================================================
# [EXPOSICIÓN] VALIDACIÓN DE SESIÓN PARA COCINA
# Solo el equipo del local (con su token) puede avanzar o despachar pedidos.
# ======================================================================
def _exigir_equipo(request: Request, token: str) -> None:
    """Cocina cambia pedidos: solo con el token que la página entrega a quien la abre en el equipo del local
    (o con APPRESSO_ENTRENAMIENTO=1). Así tampoco sirve un formulario armado desde otro sitio."""
    if not gestos_api.token_valido(request, token):
        raise HTTPException(403, "Cocina solo se opera desde el equipo del local.")


@router.post("/cocina/atender")
async def kitchen_advance(request: Request, token: str = Form("")):
    _exigir_equipo(request, token)
    runtime.advance_pending()
    return RedirectResponse("/cocina", status_code=303)


@router.post("/cocina/despachar")
async def kitchen_dispatch(request: Request, token: str = Form("")):
    _exigir_equipo(request, token)
    runtime.dispatch_next_delivery()
    return RedirectResponse("/cocina", status_code=303)


@router.post("/cocina/deshacer")
async def kitchen_undo(request: Request, token: str = Form("")):
    _exigir_equipo(request, token)
    runtime.undo_last()
    return RedirectResponse("/cocina", status_code=303)


@router.get("/dashboard")
async def dashboard(request: Request):
    channel_totals = ranking.channel_comparison()
    local_daily = storage.daily_totals(CHANNEL_LOCAL)
    domicilio_daily = storage.daily_totals(CHANNEL_DOMICILIO)

    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "top_products": ranking.most_ordered(8),
            "top_by_neighborhood": ranking.most_ordered_by_neighborhood(),
            "channel_totals": channel_totals,
            "graph_edges": storage.get_graph_edges(),
            "restaurant_node": RESTAURANT_NODE,
            "forecast_local": predict_sales_numpy(local_daily, days_ahead=7) if local_daily else None,
            "forecast_domicilio": predict_sales_numpy(domicilio_daily, days_ahead=7) if domicilio_daily else None,
        },
    )


@router.get("/clientes/{client}")
async def client_history(request: Request, client: str):
    history = storage.get_client_history(nombre_propio(client)) or storage.get_client_history(client)
    weekly_quantities = [order.total_quantity for order in history]
    difference = infer_weekly_increase(weekly_quantities)  # 0 con menos de dos pedidos: todavía no hay tendencia
    progression = arithmetic_progression(weekly_quantities[0], difference, terms=5) if len(weekly_quantities) >= 2 else []
    # Con diferencia 0 o negativa el cliente no va subiendo: no hay número de pedidos que mostrar (None).
    growth_weeks = {
        target: weeks_to_reach(target, start=weekly_quantities[-1], difference=difference) if weekly_quantities and difference > 0 else None
        for target in [42, 72, 120]
    }

    return templates.TemplateResponse(
        "cliente.html",
        {
            "request": request,
            "client": client,
            "history": history,
            "progression": progression,
            "growth_weeks": growth_weeks,
            "difference": difference,
        },
    )


@router.get("/laboratorio")
async def lab_home(request: Request):
    return templates.TemplateResponse("laboratorio.html", {"request": request, "result": None})


# --- Laboratorio de complejidad: los mismos algoritmos con n cada vez mayor, para ver cómo crecen las operaciones ---
LAB_SIZES = [10, 100, 1000, 10000, 25000]


def _medir_laboratorio(size: int) -> List[dict]:
    """Una fila por tamaño hasta `size`. Solo acepta los tamaños de la lista: la entrada no puede pedir un n enorme."""
    if size not in LAB_SIZES:
        raise HTTPException(400, f"El tamaño debe ser uno de {LAB_SIZES}.")
    orders = generate_demo_orders(size, storage.get_products(), storage.get_neighborhood_names())
    filas = []
    for n in (s for s in LAB_SIZES if s <= size):
        muestra = orders[:n]
        busca, suma, recursivo = OperationCounter(), OperationCounter(), OperationCounter()
        inicio = time.perf_counter()
        find_order_linear(muestra, muestra[-1].order_id, busca)  # peor caso: el pedido buscado es el último
        total_sales(muestra, suma)
        recursive_total_sales(muestra, recursivo)
        filas.append({
            "n": n, "comparaciones": busca.comparisons, "sumas": suma.additions, "llamadas": recursivo.calls,
            "profundidad": recursivo.max_depth, "ms": (time.perf_counter() - inicio) * 1000,
        })
    return filas


LIMITE_CUADRATICO = 1000  # los O(n²) se miden hasta aquí; más arriba se estiman (con 25.000 tardarían minutos)


def _pedidos_desordenados(size: int):
    """Pedidos de prueba con fechas al azar en 90 días y nombres de cliente escritos de varias formas,
    para que ordenar por fecha, contar por cliente y buscar duplicados tengan trabajo de verdad."""
    import random
    from datetime import timedelta

    rng = random.Random(7)
    orders = generate_demo_orders(size, storage.get_products(), storage.get_neighborhood_names())
    inicio = datetime(2026, 8, 1)
    variantes = (lambda c: c, lambda c: c.lower(), lambda c: c.upper(), lambda c: f"  {c} ")
    for order in orders:
        order.created_at = (inicio + timedelta(seconds=rng.randrange(90 * 24 * 3600))).isoformat(timespec="seconds")
        order.client = rng.choice(variantes)(order.client)
    return orders


def _medir(funcion, *args):
    contador = OperationCounter()
    inicio = time.perf_counter()
    resultado = funcion(*args, contador)
    return {"ops": contador.comparisons + contador.additions, "ms": (time.perf_counter() - inicio) * 1000, "resultado": resultado}


def _comparar_algoritmos(size: int) -> List[dict]:
    """Una fila por n con las versiones ingenuas (O(n²)) y optimizadas (O(n), O(n log n)) de cada problema."""
    if size not in LAB_SIZES:
        raise HTTPException(400, f"El tamaño debe ser uno de {LAB_SIZES}.")
    orders = _pedidos_desordenados(size)
    filas, base = [], {}
    for n in (s for s in LAB_SIZES if s <= size):
        muestra = orders[:n]
        nombres = [o.client for o in muestra]
        fila = {"n": n, "estimado": n > LIMITE_CUADRATICO}
        rapidos = {
            "conteo_rapido": _medir(count_orders_per_client, muestra),
            "merge": _medir(merge_sort_by_date, muestra),
            "dup_rapido": _medir(duplicados, nombres),
            "ranking": _medir(top_items, muestra),
        }
        inicio = time.perf_counter()
        sorted(muestra, key=lambda o: o.created_at)
        rapidos["timsort"] = {"ops": None, "ms": (time.perf_counter() - inicio) * 1000}
        inicio = time.perf_counter()
        [nombre_propio(c) for c in nombres]
        rapidos["normalizar"] = {"ops": n, "ms": (time.perf_counter() - inicio) * 1000}
        if not fila["estimado"]:
            lentos = {
                "conteo_ingenuo": _medir(count_orders_per_client_naive, muestra),
                "insercion": _medir(insertion_sort_by_total, muestra),
                "dup_ingenuo": _medir(duplicados_ingenuo, nombres),
            }
            base = {"n": n, **lentos}
        else:  # O(n²): al multiplicar n por k, el trabajo se multiplica por k²
            factor = (n / base["n"]) ** 2
            lentos = {k: {"ops": round(v["ops"] * factor), "ms": v["ms"] * factor} for k, v in base.items() if k != "n"}
        for clave_alg, medida in {**rapidos, **lentos}.items():
            fila[clave_alg] = {"ops": medida["ops"], "ms": medida["ms"]}
        fila["mejora_conteo"] = lentos["conteo_ingenuo"]["ms"] / max(rapidos["conteo_rapido"]["ms"], 1e-3)
        fila["mejora_orden"] = lentos["insercion"]["ms"] / max(rapidos["merge"]["ms"], 1e-3)
        fila["mejora_dup"] = lentos["dup_ingenuo"]["ms"] / max(rapidos["dup_rapido"]["ms"], 1e-3)
        fila["top"] = rapidos["ranking"]["resultado"][:3]
        fila["clientes_distintos"] = len(set(nombres))
        fila["clientes_reales"] = len({c.strip().lower() for c in nombres})
        filas.append(fila)
    return filas


@router.post("/laboratorio")
async def lab_run(request: Request, size: int = Form(100)):
    return templates.TemplateResponse("laboratorio.html", {
        "request": request, "limite": LIMITE_CUADRATICO,
        "result": {"size": size, "filas": _medir_laboratorio(size), "comparacion": _comparar_algoritmos(size)},
    })


_benchmark_panel: dict = {}  # la comparación con n = 1000 tarda ~1 s: se calcula una vez por arranque


@router.get("/panel")
async def panel_page(request: Request):
    """Todo en un lugar: ventas, patrones, empleados, calidad de datos, integridad y benchmark."""
    if not _benchmark_panel:
        _benchmark_panel.update(next(f for f in _comparar_algoritmos(1000) if f["n"] == 1000))
    pedidos, facturas = storage.get_all_orders(), storage.get_invoices()
    return templates.TemplateResponse("panel.html", {
        "request": request,
        "patrones": analitica.patrones(pedidos, facturas),
        "empleados": analitica.empleados(facturas),
        "calidad": reporte_calidad(storage.get_products(), pedidos, storage.get_ingredients()),
        "integridad": facturacion.integridad(),
        "benchmark": _benchmark_panel,
        "top_products": ranking.most_ordered(5),
    })


@router.get("/facturas")
async def invoices_page(request: Request):
    return templates.TemplateResponse("facturas.html", {
        "request": request,
        "facturas": list(reversed(facturacion.con_estado(storage.get_invoices()))),
        "pagos": list(reversed(storage.get_payments())),
        "integridad": facturacion.integridad(),
        "token": gestos_api.token_para(request) or "",
    })


@router.get("/ia")
async def ai_page(request: Request):
    """Clasificador de operaciones (TensorFlow.js) y anomalías y demanda (Simple Statistics), entrenados en el navegador."""
    return templates.TemplateResponse("ia.html", {"request": request})


@router.get("/administracion")
async def admin_page(request: Request):
    return templates.TemplateResponse("administracion.html", {"request": request})


@router.get("/laboratorio/comparacion.csv")
async def lab_comparison_csv(size: int = 1000):
    """Las mediciones de la comparación, para el informe (las filas con n > 1000 traen los O(n²) estimados)."""
    claves = ("conteo_ingenuo", "conteo_rapido", "insercion", "merge", "timsort", "dup_ingenuo", "dup_rapido", "ranking", "normalizar")
    lineas = ["n,estimado," + ",".join(f"{k}_ops,{k}_ms" for k in claves)]
    for f in _comparar_algoritmos(size):
        valores = []
        for k in claves:
            ops = f[k]["ops"]
            valores += ["" if ops is None else str(ops), f"{f[k]['ms']:.3f}"]
        lineas.append(f"{f['n']},{'si' if f['estimado'] else 'no'}," + ",".join(valores))
    return Response("\n".join(lineas) + "\n", media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="comparacion_algoritmos.csv"'})


@router.get("/laboratorio/operation_counts.csv")
async def lab_csv(size: int = 100):
    """El CSV se arma al pedirlo (los pedidos de prueba son siempre los mismos): no se escribe ni se sirve ningún archivo del disco."""
    lineas = ["n,comparaciones_busqueda,sumas,llamadas_recursivas,profundidad_recursion"]
    lineas += [f"{f['n']},{f['comparaciones']},{f['sumas']},{f['llamadas']},{f['profundidad']}" for f in _medir_laboratorio(size)]
    return Response("\n".join(lineas) + "\n", media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="operation_counts.csv"'})
