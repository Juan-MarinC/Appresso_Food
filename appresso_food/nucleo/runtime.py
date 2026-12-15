"""Estado operativo en memoria: el grafo de barrios, la cola de pedidos
pendientes (FIFO), el heap de despacho de domicilios y la pila de deshacer
(LIFO). Se reconstruye a partir de la base de datos cada vez que arranca la
aplicación, para que el negocio (SQLite) siga siendo la fuente de verdad.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Optional

from appresso_food.nucleo import facturacion, storage
from appresso_food.nucleo.dispatch import DispatchEntry, DispatchHeap
from appresso_food.nucleo.graph import RESTAURANT_NODE, DeliveryGraph, build_graph
from appresso_food.nucleo.models import (
    CHANNEL_DOMICILIO,
    CHANNEL_LOCAL,
    STATUS_CANCELADO,
    STATUS_ENTREGADO,
    STATUS_PENDIENTE_PAGO,
    STATUS_SOLICITADO,
    Order,
    OrderItem,
)
from appresso_food.nucleo.queue_stack import PendingOrdersQueue, UndoAction, UndoStack

graph = DeliveryGraph()
pending_queue = PendingOrdersQueue()
dispatch_heap = DispatchHeap()
undo_stack = UndoStack()


@dataclass
class OrderResult:
    order: Order
    warnings: List[str]
    factura: Optional[dict] = None


class CoverageError(Exception):
    """El barrio solicitado no existe en el grafo de domicilios."""


class StockError(Exception):
    """El inventario no alcanza para preparar el pedido."""


def init_runtime() -> None:
    global graph
    neighborhoods = storage.get_neighborhood_names(include_restaurant=True)
    edges = storage.get_graph_edges()
    graph = build_graph(neighborhoods, edges)

    pending_queue._queue.clear()
    dispatch_heap._heap.clear()
    dispatch_heap._entries.clear()

    for order in storage.get_pending_orders():
        pending_queue.enqueue(order.order_id)
        if order.channel == CHANNEL_DOMICILIO and order.neighborhood and order.distance_km is not None:
            dispatch_heap.push(
                order.order_id, order.client, order.neighborhood, order.distance_km, order.eta_minutes or 0.0
            )


def place_order(client: str, channel: str, neighborhood: Optional[str], items: List[OrderItem], served_by: Optional[str],
                para_llevar: bool = False, notas: Optional[str] = None, descuento_pct: float = 0,
                entrega: Optional[dict] = None, recogida: Optional[dict] = None, pago_pendiente: bool = False) -> OrderResult:
    """`entrega` es el domicilio marcado en el mapa (mapa.cotizar + lat, lng y dirección): trae ya la sede, el barrio y
    la ruta de Dijkstra. Sin él, el domicilio sale del restaurante hacia `neighborhood` (como antes del mapa).
    `recogida` ({sede, recoger_a}) es un pedido para recoger en una sede a cierta hora.
    Con `pago_pendiente` (pedido de un cliente) no entra a la cola ni al despacho hasta confirmar_pago."""
    facturacion.calcular(items, descuento_pct)  # valida el descuento antes de crear nada (FacturaError)
    route = None
    distance_km = None
    eta_minutes = None

    if channel == CHANNEL_DOMICILIO and entrega:
        neighborhood, route, distance_km = entrega["barrio"], entrega["ruta"], entrega["distancia_km"]
        eta_minutes = graph.eta_minutes(distance_km)
    elif channel == CHANNEL_DOMICILIO:
        if not neighborhood or not graph.has_node(neighborhood):
            raise CoverageError(f"'{neighborhood}' está fuera de la zona de cobertura del domicilio.")
        result = graph.shortest_path(RESTAURANT_NODE, neighborhood)
        if result is None:
            raise CoverageError(f"No hay ruta registrada hacia '{neighborhood}'.")
        route, distance_km = result
        eta_minutes = graph.eta_minutes(distance_km)

    missing = storage.missing_ingredients(items)
    if missing:
        raise StockError(f"No alcanza el inventario de {', '.join(missing)} para este pedido.")

    order = Order(
        order_id=0,
        client=client,
        channel=channel,
        items=items,
        status=STATUS_PENDIENTE_PAGO if pago_pendiente else STATUS_SOLICITADO,
        neighborhood=neighborhood,
        served_by=served_by,
        distance_km=distance_km,
        eta_minutes=eta_minutes,
        route=route,
        para_llevar=para_llevar and channel == CHANNEL_LOCAL,
        notas=notas,
        **({k: entrega[k] for k in ("sede", "lat", "lng", "direccion")} if channel == CHANNEL_DOMICILIO and entrega else {}),
        **(recogida if channel == CHANNEL_LOCAL and recogida else {}),
    )
    order.order_id = storage.create_order(order)
    factura = facturacion.emitir_factura(order.order_id, items, descuento_pct, served_by)

    warnings = storage.deduct_ingredients_for_items(items)

    if not pago_pendiente:
        _a_la_cola(order)

    undo_stack.push(UndoAction(kind="crear_pedido", order_id=order.order_id, payload=order))

    return OrderResult(order=order, warnings=warnings, factura=factura)


def _a_la_cola(order: Order) -> None:
    pending_queue.enqueue(order.order_id)
    if order.channel == CHANNEL_DOMICILIO and order.neighborhood and order.distance_km is not None:
        dispatch_heap.push(order.order_id, order.client, order.neighborhood, order.distance_km, order.eta_minutes or 0.0)


def confirmar_pago(order_id: int) -> bool:
    """El pedido que esperaba el pago entra a la cola de cocina (y al despacho si es domicilio). Solo una vez."""
    order = storage.get_order(order_id)
    if order is None or order.status != STATUS_PENDIENTE_PAGO:
        return False
    storage.update_order_status(order_id, STATUS_SOLICITADO)
    _a_la_cola(order)
    return True


MINUTOS_PARA_PAGAR = 180  # un pedido sin pagar se cancela solo a las 3 horas


def cancelar_sin_pagar(order_id: int, motivo: str) -> bool:
    """Cancela un pedido que nunca se pagó: devuelve el inventario y anula la factura con una nota crédito (queda en
    la cadena). El pedido no se borra, queda "Cancelado": si llega un pago tardío, sigue habiendo a qué unirlo."""
    order = storage.get_order(order_id)
    if order is None or order.status != STATUS_PENDIENTE_PAGO or order.paid_txn:
        return False
    storage.update_order_status(order_id, STATUS_CANCELADO)  # primero: confirmar_pago ya no lo manda a la cola
    storage.restore_ingredients_for_items(order.items)
    factura = facturacion.factura_de(order_id)
    if factura:
        facturacion.anular_factura(factura["number"], motivo)
    return True


def vencer_sin_pagar(ahora: Optional[datetime] = None) -> int:
    """Cancela los pedidos que llevan más de MINUTOS_PARA_PAGAR sin pagarse. Devuelve cuántos."""
    limite = (ahora or datetime.now()) - timedelta(minutes=MINUTOS_PARA_PAGAR)
    vencidos = [o for o in storage.get_orders_awaiting_payment() if datetime.fromisoformat(o.created_at) < limite]
    return sum(cancelar_sin_pagar(o.order_id, "Sin pagar después de 3 horas") for o in vencidos)


def advance_pending() -> Optional[Order]:
    """Atiende el siguiente pedido en la cola FIFO (mostrador/local)."""
    order_id = pending_queue.dequeue()
    if order_id is None:
        return None
    storage.update_order_status(order_id, STATUS_ENTREGADO)
    dispatch_heap.remove(order_id)
    undo_stack.push(UndoAction(kind="avanzar_pedido", order_id=order_id))
    return storage.get_order(order_id)


def dispatch_next_delivery() -> Optional[DispatchEntry]:
    """Despacha el domicilio de mayor prioridad (menor distancia) del heap."""
    entry = dispatch_heap.pop_next()
    if entry is None:
        return None
    storage.update_order_status(entry.order_id, STATUS_ENTREGADO)
    pending_queue.remove(entry.order_id)
    undo_stack.push(UndoAction(kind="despachar_domicilio", order_id=entry.order_id, payload=entry))
    return entry


def undo_last() -> Optional[str]:
    """Deshace la última acción registrada. Devuelve una descripción o None."""
    action = undo_stack.pop()
    if action is None:
        return None

    if action.kind == "crear_pedido":
        order: Order = action.payload
        actual = storage.get_order(order.order_id)
        if actual and actual.paid_txn:  # el pago no se borra: su transacción no debe poder pagar otro pedido
            return f"El pedido #{order.order_id} ya está pagado: no se puede deshacer."
        storage.restore_ingredients_for_items(order.items)
        factura = facturacion.factura_de(order.order_id)
        if factura:  # la factura no se borra: se anula con una nota crédito, que queda en la cadena
            facturacion.anular_factura(factura["number"], "Pedido deshecho en cocina")
        storage.delete_order(order.order_id)
        pending_queue.remove(order.order_id)
        dispatch_heap.remove(order.order_id)
        return f"Se deshizo la creación del pedido #{order.order_id} de {order.client}."

    if action.kind == "avanzar_pedido":
        storage.update_order_status(action.order_id, STATUS_SOLICITADO)
        pending_queue.restore(action.order_id)
        order = storage.get_order(action.order_id)
        if order and order.channel == CHANNEL_DOMICILIO and order.distance_km is not None:
            dispatch_heap.push(order.order_id, order.client, order.neighborhood, order.distance_km, order.eta_minutes or 0.0)
        return f"Se regresó el pedido #{action.order_id} a la cola de pendientes."

    if action.kind == "despachar_domicilio":
        entry: DispatchEntry = action.payload
        storage.update_order_status(entry.order_id, STATUS_SOLICITADO)
        pending_queue.restore(entry.order_id)
        dispatch_heap.push(entry.order_id, entry.client, entry.neighborhood, entry.distance_km, entry.eta_minutes)
        return f"Se regresó el domicilio #{entry.order_id} al heap de despacho."

    return None
