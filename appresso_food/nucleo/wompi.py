"""Pagos reales con Wompi (Bancolombia): Nequi, tarjetas, PSE y más, en la página de pago de Wompi.

[EXPOSICIÓN] CÓMO SE CONFIRMA UN PAGO REAL
1. El servidor arma la referencia y la firma de integridad (SHA-256 de referencia + monto + moneda + secreto) y manda
   al cliente al Web Checkout de Wompi. Los datos de Nequi o de la tarjeta se escriben allá: Appresso nunca los ve.
2. Al volver, Wompi agrega ?id=<transacción>. Ese regreso es solo informativo: el servidor consulta la transacción a
   Wompi y revisa estado, referencia, monto y moneda antes de marcar el pedido como pagado.
3. Además Wompi avisa por un evento (webhook) firmado con el secreto de eventos, por si el cliente cierra la página.

Llaves (variables de entorno, en .env; nunca en el repositorio):
    APPRESSO_WOMPI_PUBLIC_KEY        pub_test_... (sandbox) o pub_prod_... (producción)
    APPRESSO_WOMPI_PRIVATE_KEY       prv_test_... o prv_prod_... (consultar pagos; nunca sale del servidor)
    APPRESSO_WOMPI_INTEGRITY_SECRET  test_integrity_... o prod_integrity_...
    APPRESSO_WOMPI_EVENTS_SECRET     test_events_... o prod_events_...
"""

import hashlib
import hmac
import json
import os
import re
import urllib.error
import urllib.request
from typing import Optional
from urllib.parse import urlencode

CHECKOUT = "https://checkout.wompi.co/p/"
API = {"sandbox": "https://sandbox.wompi.co/v1", "produccion": "https://production.wompi.co/v1"}
MONEDA = "COP"
_REFERENCIA = re.compile(r"^APPRESSO-(\d+)-[0-9a-f]{8}$")


def _llave(nombre: str) -> str:
    return os.getenv(nombre, "").strip()


def configurado() -> bool:
    """Las tres llaves sin las que no se puede cobrar y confirmar: con una sola menos, el cliente pagaría sin que el
    pedido quedara pagado."""
    return all(_llave(f"APPRESSO_WOMPI_{n}") for n in ("PUBLIC_KEY", "PRIVATE_KEY", "INTEGRITY_SECRET"))


def entorno() -> str:
    """El entorno sale del prefijo de la llave pública: cada entorno usa sus llaves con su URL."""
    return "produccion" if _llave("APPRESSO_WOMPI_PUBLIC_KEY").startswith("pub_prod_") else "sandbox"


def referencia(order_id: int, azar: str) -> str:
    """Una referencia por intento de pago (Wompi no acepta repetirlas): APPRESSO-<pedido>-<8 hex>."""
    return f"APPRESSO-{order_id}-{azar}"


def pedido_de(ref: str) -> Optional[int]:
    coincide = _REFERENCIA.match(ref or "")
    return int(coincide.group(1)) if coincide else None


def centavos(pesos: float) -> int:
    return int(round(pesos * 100))


def firma_integridad(ref: str, monto_centavos: int, secreto: Optional[str] = None) -> str:
    cadena = f"{ref}{monto_centavos}{MONEDA}{secreto if secreto is not None else _llave('APPRESSO_WOMPI_INTEGRITY_SECRET')}"
    return hashlib.sha256(cadena.encode()).hexdigest()


def url_checkout(ref: str, monto_centavos: int, redirect_url: str, nombre: str = "") -> str:
    params = {
        "public-key": _llave("APPRESSO_WOMPI_PUBLIC_KEY"),
        "currency": MONEDA,
        "amount-in-cents": monto_centavos,
        "reference": ref,
        "signature:integrity": firma_integridad(ref, monto_centavos),
        "redirect-url": redirect_url,
    }
    if nombre:
        params["customer-data:full-name"] = nombre
    return f"{CHECKOUT}?{urlencode(params)}"


def consultar(transaccion_id: str) -> Optional[dict]:
    """La transacción según Wompi ({id, status, reference, amount_in_cents, currency, payment_method_type, ...}), o None.
    Wompi solo responde a la llave privada: con la pública devuelve 404 (docs: Seguimiento de transacciones)."""
    if not re.fullmatch(r"[\w-]{1,80}", transaccion_id or ""):
        return None
    pedido = urllib.request.Request(f"{API[entorno()]}/transactions/{transaccion_id}",
                                    headers={"Authorization": f"Bearer {_llave('APPRESSO_WOMPI_PRIVATE_KEY')}",
                                             "Accept": "application/json", "User-Agent": "appresso-food"})
    try:
        with urllib.request.urlopen(pedido, timeout=10) as respuesta:
            return json.loads(respuesta.read().decode("utf-8")).get("data")
    except (urllib.error.URLError, TimeoutError, ValueError):
        return None


def evento_valido(evento: dict, secreto: Optional[str] = None) -> bool:
    """Checksum del evento: SHA-256 de los valores de signature.properties (en su orden), el timestamp y el secreto de
    eventos. Las propiedades se leen de cada evento: Wompi puede cambiar la lista."""
    secreto = secreto if secreto is not None else _llave("APPRESSO_WOMPI_EVENTS_SECRET")
    try:
        firma, datos = evento["signature"], evento["data"]
        if "transaction.id" not in firma["properties"]:  # el id es lo único que se usa del evento: debe ir firmado
            return False
        valores = []
        for ruta in firma["properties"]:
            valor = datos
            for parte in ruta.split("."):
                valor = valor[parte]
            valores.append(str(valor))
        cadena = "".join(valores) + str(int(evento["timestamp"])) + secreto
    except (KeyError, TypeError, ValueError):
        return False
    calculado = hashlib.sha256(cadena.encode()).hexdigest()
    return bool(secreto) and hmac.compare_digest(calculado.lower(), str(firma.get("checksum", "")).lower())


def problema(transaccion: Optional[dict], order_id: int, a_pagar: float) -> Optional[str]:
    """None si la transacción paga exactamente este pedido; si no, por qué no cuenta."""
    if not transaccion:
        return "No pudimos consultar el pago en Wompi."
    if pedido_de(transaccion.get("reference")) != order_id:
        return "Ese pago es de otro pedido."
    if transaccion.get("currency") != MONEDA or transaccion.get("amount_in_cents") != centavos(a_pagar):
        return "El valor pagado no coincide con el del pedido."
    return None
