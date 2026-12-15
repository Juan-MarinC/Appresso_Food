"""Modelos de dominio: productos, ingredientes, pedidos y barrios."""

import secrets
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

CHANNEL_LOCAL = "local"
CHANNEL_DOMICILIO = "domicilio"

STATUS_PENDIENTE_PAGO = "Pendiente de pago"  # pedido del cliente: entra a la cola cuando se paga
STATUS_SOLICITADO = "Solicitado"
STATUS_ENTREGADO = "Entregado"
STATUS_CANCELADO = "Cancelado"  # pedido que nunca se pagó: no se borra, por si llega un pago tardío


@dataclass
class Product:
    id: int
    name: str
    category: str
    price: float
    publico: bool = False  # creado sin sesión por la API pública: se puede editar sin sesión, pero no se vende


@dataclass
class Ingredient:
    id: int
    name: str
    stock_qty: float
    unit: str


@dataclass
class Neighborhood:
    id: int
    name: str


@dataclass
class OrderItem:
    product_id: int
    product_name: str
    quantity: int
    unit_price: float

    @property
    def subtotal(self) -> float:
        return self.quantity * self.unit_price


@dataclass
class Order:
    order_id: int
    client: str
    channel: str
    items: List[OrderItem] = field(default_factory=list)
    status: str = STATUS_SOLICITADO
    neighborhood: Optional[str] = None
    served_by: Optional[str] = None
    distance_km: Optional[float] = None
    eta_minutes: Optional[float] = None
    route: Optional[List[str]] = None
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    para_llevar: bool = False  # kiosko: comer aquí o para llevar (solo canal local)
    notas: Optional[str] = None  # kiosko: indicaciones para cocina ("Sin queso, Sin salsa")
    # Clave que solo recibe quien ve la confirmación: sin ella nadie puede marcar el pedido como pagado.
    pay_key: Optional[str] = field(default_factory=lambda: secrets.token_urlsafe(16))
    paid_txn: Optional[str] = None  # idTxn de la pasarela con que se pagó
    # Domicilio marcado en el mapa: sede que lo atiende, punto exacto y dirección escrita por el cliente.
    sede: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None
    direccion: Optional[str] = None
    recoger_a: Optional[str] = None  # recoger en sede: hora en que el cliente pasa (ISO, "2026-12-10T13:45")

    def clave_valida(self, clave: str) -> bool:
        """¿Es la clave de la confirmación? Comparación en tiempo constante (no revela cuántos caracteres acertó)."""
        return bool(self.pay_key) and secrets.compare_digest(str(clave or "").encode(), self.pay_key.encode())

    @property
    def total(self) -> float:
        return sum(item.subtotal for item in self.items)

    @property
    def total_quantity(self) -> int:
        return sum(item.quantity for item in self.items)
