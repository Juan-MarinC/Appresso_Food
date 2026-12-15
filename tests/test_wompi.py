"""Pagos reales con Wompi: firma de integridad, eventos firmados y confirmación del pago consultando a Wompi."""

import hashlib
import os
from unittest import mock
from urllib.parse import parse_qs, urlparse

from appresso_food import paginas
from appresso_food.nucleo import storage, wompi
from test_gestos import _ConBaseTemporal

LLAVES = {"APPRESSO_WOMPI_PUBLIC_KEY": "pub_test_abc", "APPRESSO_WOMPI_PRIVATE_KEY": "prv_test_def", "APPRESSO_WOMPI_INTEGRITY_SECRET": "test_integrity_xyz",
          "APPRESSO_WOMPI_EVENTS_SECRET": "test_events_123"}


class FirmasTest(_ConBaseTemporal):
    def test_firma_de_integridad_como_en_la_documentacion(self):
        # Ejemplo de docs.wompi.co: SHA-256 de referencia + monto en centavos + moneda + secreto de integridad.
        self.assertEqual(wompi.firma_integridad("sk8-438k4-xmxm392-sn2m2", 490000, "prod_integrity_Z5mMke9x0k8gpErbDqwrJXMqsI6SFli6"),
                         "37c8407747e595535433ef8f6a811d853cd943046624a0ec04662b17bbf33bf5")

    def _evento(self, status="APPROVED", secreto="test_events_123", **transaccion):
        datos = {"transaction": {"id": "1234-1610641025-49201", "status": status, "amount_in_cents": 1600000,
                                 "reference": "APPRESSO-1-0a1b2c3d", "currency": "COP", **transaccion}}
        cadena = "1234-1610641025-49201" + status + "1600000" + "1530291411" + secreto
        return {"event": "transaction.updated", "data": datos, "timestamp": 1530291411, "environment": "test",
                "signature": {"properties": ["transaction.id", "transaction.status", "transaction.amount_in_cents"],
                              "checksum": hashlib.sha256(cadena.encode()).hexdigest().upper()}}

    def test_evento_firmado_y_alterado(self):
        self.assertTrue(wompi.evento_valido(self._evento(), "test_events_123"))
        self.assertFalse(wompi.evento_valido(self._evento(), "otro_secreto"))
        alterado = self._evento()
        alterado["data"]["transaction"]["status"] = "DECLINED"  # cambiar el estado rompe la firma
        self.assertFalse(wompi.evento_valido(alterado, "test_events_123"))
        self.assertFalse(wompi.evento_valido({"data": {}}, "test_events_123"))
        self.assertFalse(wompi.evento_valido(self._evento(secreto=""), ""))  # sin secreto configurado, nada es válido

    def test_referencias(self):
        self.assertEqual(wompi.pedido_de(wompi.referencia(42, "0a1b2c3d")), 42)
        for mala in ("APPRESSO-42", "OTRA-42-0a1b2c3d", "APPRESSO-42-0a1b2c3d-x", None):
            self.assertIsNone(wompi.pedido_de(mala))


class PagoWompiTest(_ConBaseTemporal):
    def setUp(self):
        super().setUp()
        entorno = mock.patch.dict(os.environ, LLAVES)
        entorno.start()
        self.addCleanup(entorno.stop)
        producto = storage.get_products()[0]
        self.client.post("/pedidos", data={"client": "Ana", "channel": "local", "product_id": [str(producto.id)], "quantity": ["2"]})
        self.pedido = storage.get_all_orders()[-1]
        self.centavos = wompi.centavos(self.pedido.total)

    def _transaccion(self, status="APPROVED", **cambios):
        return {"id": "15113-1700000000-12345", "status": status, "reference": f"APPRESSO-{self.pedido.order_id}-0a1b2c3d",
                "amount_in_cents": self.centavos, "currency": "COP", "payment_method_type": "NEQUI", **cambios}

    def _volver(self, transaccion):
        with mock.patch.object(wompi, "consultar", return_value=transaccion):
            return self.client.get(f"/pagar/{self.pedido.order_id}/resultado?clave={self.pedido.pay_key}&id=15113-1700000000-12345")

    def test_lleva_a_wompi_con_firma_y_regreso(self):
        pagina = self.client.get(f"/pagar/{self.pedido.order_id}?clave={self.pedido.pay_key}").text
        self.assertIn("con Wompi", pagina)
        self.assertNotIn('name="cedula"', pagina)  # con Wompi, el pago simulado ni aparece
        r = self.client.post(f"/pagar/{self.pedido.order_id}/wompi", data={"clave": self.pedido.pay_key}, follow_redirects=False)
        destino = urlparse(r.headers["location"])
        self.assertEqual((r.status_code, f"{destino.scheme}://{destino.netloc}{destino.path}"), (303, wompi.CHECKOUT))
        p = {k: v[0] for k, v in parse_qs(destino.query).items()}
        self.assertEqual((p["public-key"], p["currency"], p["amount-in-cents"]), ("pub_test_abc", "COP", str(self.centavos)))
        self.assertEqual(wompi.pedido_de(p["reference"]), self.pedido.order_id)
        self.assertEqual(p["signature:integrity"], wompi.firma_integridad(p["reference"], self.centavos, "test_integrity_xyz"))
        self.assertIn(f"/pagar/{self.pedido.order_id}/resultado?clave={self.pedido.pay_key}", p["redirect-url"])
        otro = self.client.post(f"/pagar/{self.pedido.order_id}/wompi", data={"clave": self.pedido.pay_key}, follow_redirects=False)
        self.assertNotEqual(parse_qs(urlparse(otro.headers["location"]).query)["reference"][0], p["reference"])  # una por intento

    def test_aprobado_marca_el_pedido_y_registra_el_pago(self):
        self.assertEqual(storage.get_order(self.pedido.order_id).status, "Pendiente de pago")
        self.assertIn("¡Pago aprobado!", self._volver(self._transaccion()).text)
        pagado = storage.get_order(self.pedido.order_id)
        self.assertEqual((pagado.paid_txn, pagado.status), ("15113-1700000000-12345", "Solicitado"))  # y entra a la cola
        self.assertEqual(storage.get_payments()[-1]["method"], "NEQUI")

    def test_lo_que_no_cuadra_no_paga(self):
        casos = {
            "no fue aprobado": self._transaccion("DECLINED"),
            "no coincide": self._transaccion(amount_in_cents=self.centavos - 100),
            "otro pedido": self._transaccion(reference="APPRESSO-999-0a1b2c3d"),
            "Confirmando tu pago": None,  # Wompi no respondió: se reintenta, no se ofrece pagar otra vez
        }
        for mensaje, transaccion in casos.items():
            self.assertIn(mensaje, self._volver(transaccion).text, mensaje)
        self.assertIsNone(storage.get_order(self.pedido.order_id).paid_txn)
        self.assertIn("Confirmando tu pago", self._volver(self._transaccion("PENDING")).text)
        self.assertIsNone(storage.get_order(self.pedido.order_id).paid_txn)

    def test_el_evento_firmado_confirma_aunque_el_cliente_no_vuelva(self):
        transaccion = self._transaccion()
        cadena = f"{transaccion['id']}APPROVED{self.centavos}1700000000test_events_123"
        evento = {"event": "transaction.updated", "data": {"transaction": transaccion}, "timestamp": 1700000000,
                  "signature": {"properties": ["transaction.id", "transaction.status", "transaction.amount_in_cents"],
                                "checksum": hashlib.sha256(cadena.encode()).hexdigest()}}
        falso = {**evento, "signature": {**evento["signature"], "checksum": "0" * 64}}
        self.assertEqual(self.client.post("/api/pagos/wompi/eventos", json=falso).status_code, 401)
        self.assertIsNone(storage.get_order(self.pedido.order_id).paid_txn)
        with mock.patch.object(wompi, "consultar", return_value=None):  # Wompi no responde: 503 para que reintente
            self.assertEqual(self.client.post("/api/pagos/wompi/eventos", json=evento).status_code, 503)
        with mock.patch.object(wompi, "consultar", return_value=transaccion):
            self.assertEqual(self.client.post("/api/pagos/wompi/eventos", json=evento).status_code, 200)
            self.assertEqual(storage.get_order(self.pedido.order_id).paid_txn, transaccion["id"])
            self.assertEqual(self.client.post("/api/pagos/wompi/eventos", json=evento).status_code, 200)  # repetido: sin doble pago
        self.assertEqual(len([p for p in storage.get_payments() if p["order_id"] == self.pedido.order_id]), 1)

    def test_un_evento_copiado_y_editado_no_paga_otro_pedido(self):
        # La firma cubre id, estado y monto, no la referencia: alguien que vio un evento válido le cambia la referencia.
        producto = storage.get_products()[0]
        self.client.post("/pedidos", data={"client": "Otro", "channel": "local", "product_id": [str(producto.id)], "quantity": ["2"]})
        victima = storage.get_all_orders()[-1]
        real = self._transaccion()  # lo que Wompi dice de esa transacción: es del primer pedido
        cadena = f"{real['id']}APPROVED{self.centavos}1700000000test_events_123"
        editado = {"event": "transaction.updated", "timestamp": 1700000000,
                   "data": {"transaction": {**real, "reference": f"APPRESSO-{victima.order_id}-0a1b2c3d"}},
                   "signature": {"properties": ["transaction.id", "transaction.status", "transaction.amount_in_cents"],
                                 "checksum": hashlib.sha256(cadena.encode()).hexdigest()}}
        with mock.patch.object(wompi, "consultar", return_value=real):
            self.assertEqual(self.client.post("/api/pagos/wompi/eventos", json=editado).status_code, 200)
        self.assertIsNone(storage.get_order(victima.order_id).paid_txn)
        sin_id = {**editado, "signature": {**editado["signature"], "properties": ["transaction.status"]}}
        self.assertFalse(wompi.evento_valido(sin_id, "test_events_123"))  # el id tiene que ir firmado

    def test_la_consulta_usa_la_llave_privada(self):
        # Wompi responde 404 si se consulta con la pública: el cliente pagaría y el pedido nunca quedaría pagado.
        respuesta = mock.MagicMock()
        respuesta.__enter__.return_value.read.return_value = b'{"data": {"id": "1-2-3", "status": "APPROVED"}}'
        with mock.patch("urllib.request.urlopen", return_value=respuesta) as abrir:
            self.assertEqual(wompi.consultar("1-2-3")["status"], "APPROVED")
        pedido = abrir.call_args.args[0]
        self.assertEqual(pedido.full_url, "https://sandbox.wompi.co/v1/transactions/1-2-3")
        self.assertEqual(pedido.get_header("Authorization"), "Bearer prv_test_def")
        with mock.patch.dict(os.environ, {"APPRESSO_WOMPI_PRIVATE_KEY": ""}):
            self.assertFalse(wompi.configurado())  # sin ella no se puede confirmar, así que no se cobra
        pagina = self.client.get(f"/pagar/{self.pedido.order_id}?clave={self.pedido.pay_key}").text
        self.assertNotIn("prv_test_def", pagina)

    def test_con_wompi_el_pago_simulado_queda_cerrado(self):
        datos = {"clave": self.pedido.pay_key, "nombre": "Ana", "email": "ana@correo.com", "cedula": "1012345678", "metodo": "Nequi"}
        self.assertEqual(self.client.post(f"/pagar/{self.pedido.order_id}", data=datos).status_code, 409)
        api = self.client.post(f"/api/pedidos/{self.pedido.order_id}/pago", json={"idTxn": "t1", "clave": self.pedido.pay_key})
        self.assertEqual(api.status_code, 409)
        self.assertIsNone(storage.get_order(self.pedido.order_id).paid_txn)
