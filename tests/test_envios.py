"""Domicilios sobre el mapa: sede que atiende un punto, tiempo de entrega y pedido con la dirección exacta."""

import unittest
from datetime import datetime
from unittest import mock

from appresso_food.api import http_log
from appresso_food.nucleo import mapa, runtime, storage
from test_gestos import _ConBaseTemporal

MEDIODIA = datetime(2026, 12, 10, 12, 0)
PARQUE_LLERAS = (6.2090, -75.5670)
SABANETA = (6.1515, -75.6160)


class _HoraFija(datetime):
    """datetime.now() fijo al mediodía: el resultado no depende de la hora en que corren las pruebas."""

    @classmethod
    def now(cls, tz=None):
        return MEDIODIA


class CotizarTest(_ConBaseTemporal):
    def test_distancia_en_linea_recta(self):
        laureles, poblado = (6.2447, -75.5916), (6.2088, -75.5674)
        self.assertAlmostEqual(mapa.distancia_km(laureles, poblado), 4.8, delta=0.1)
        self.assertEqual(mapa.distancia_km(laureles, laureles), 0)

    def test_atiende_la_sede_que_llega_antes(self):
        r = mapa.cotizar(*PARQUE_LLERAS, ahora=MEDIODIA)
        self.assertTrue(r["ok"])
        self.assertEqual((r["sede"], r["barrio"]), ("Sede El Poblado", "El Poblado"))
        self.assertEqual(r["ruta"][0], "El Poblado")  # Dijkstra arranca en el nodo de la sede
        self.assertEqual(r["minutos_total"], r["preparacion_min"] + r["minutos_camino"])
        estados = {s["nombre"]: s["estado"] for s in r["sedes"]}
        self.assertEqual(estados, {"Sede Laureles": "disponible", "Sede El Poblado": "disponible", "Sede Itagüí": "lejos"})
        self.assertEqual([s.get("elegida", False) for s in r["sedes"]], [False, True, False])

    def test_cada_zona_la_atiende_su_sede(self):
        self.assertEqual(mapa.cotizar(*SABANETA, ahora=MEDIODIA)["sede"], "Sede Itagüí")
        self.assertEqual(mapa.cotizar(6.2775, -75.5985, ahora=MEDIODIA)["sede"], "Sede Laureles")  # Robledo

    def test_si_la_unica_sede_que_cubre_esta_cerrada(self):
        r = mapa.cotizar(*SABANETA, ahora=datetime(2026, 12, 10, 22, 0))  # Itagüí cierra a las 21:00
        self.assertEqual((r["ok"], r["motivo"]), (False, "SEDES_CERRADAS"))

    def test_horario_que_pasa_la_medianoche(self):
        poblado = mapa.SEDES[1]
        self.assertTrue(mapa.abierta(poblado, datetime(2026, 12, 10, 1, 0)))
        self.assertFalse(mapa.abierta(poblado, datetime(2026, 12, 10, 3, 0)))
        self.assertTrue(mapa.abierta(poblado, datetime(2026, 12, 10, 23, 30)))

    def test_fuera_de_la_zona_o_coordenadas_raras(self):
        for lat, lng in ((4.65, -74.08), (float("nan"), -75.5), (float("inf"), 0.0)):
            self.assertEqual(mapa.cotizar(lat, lng, ahora=MEDIODIA)["motivo"], "FUERA_DE_ZONA")

    def test_api_de_cotizacion(self):
        with mock.patch.object(mapa, "datetime", _HoraFija):
            ok = self.client.post("/api/domicilios/cotizar", json={"lat": PARQUE_LLERAS[0], "lng": PARQUE_LLERAS[1]})
            lejos = self.client.post("/api/domicilios/cotizar", json={"lat": 4.65, "lng": -74.08})
        self.assertEqual((ok.status_code, ok.json()["sede"]), (200, "Sede El Poblado"))
        self.assertEqual((lejos.status_code, lejos.json()["motivo"]), (422, "FUERA_DE_ZONA"))
        self.assertEqual(self.client.post("/api/domicilios/cotizar", json={"lat": "x"}).status_code, 422)
        datos = self.client.get("/api/domicilios/mapa").json()
        self.assertEqual(len(datos["sedes"]), 3)
        self.assertIn("Restaurante", datos["nodos"])  # el nodo del grafo de la Sede Laureles tiene coordenadas


class PedidoConMapaTest(_ConBaseTemporal):
    def _pedir(self, **cambios):
        producto = storage.get_products()[0]
        datos = {"client": "Ana", "channel": "domicilio", "product_id": [str(producto.id)], "quantity": ["1"],
                 "lat": str(PARQUE_LLERAS[0]), "lng": str(PARQUE_LLERAS[1]), "direccion": "  Cra. 37   # 8A-20, apto 501 "}
        datos.update(cambios)
        with mock.patch.object(mapa, "datetime", _HoraFija):
            return self.client.post("/pedidos", data=datos)

    def test_el_pedido_guarda_sede_punto_y_direccion(self):
        respuesta = self._pedir()
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("Te atiende <strong>Sede El Poblado</strong>", respuesta.text)
        pedido = storage.get_all_orders()[0]
        self.assertEqual((pedido.sede, pedido.neighborhood, pedido.direccion), ("Sede El Poblado", "El Poblado", "Cra. 37 # 8A-20, apto 501"))
        self.assertEqual((pedido.lat, pedido.lng), PARQUE_LLERAS)
        self.assertTrue(runtime.confirmar_pago(pedido.order_id))  # el domicilio sale a despacho cuando se paga
        self.entrar("repartidor")
        cocina = self.client.get("/cocina").text
        self.assertIn("sale de <strong>Sede El Poblado</strong>", cocina)
        self.assertIn("Cra. 37 # 8A-20, apto 501", cocina)  # el equipo con sesión ve la dirección

    def test_sin_punto_sin_direccion_o_fuera_de_zona_se_rechaza(self):
        casos = {
            "Marca en el mapa": {"lat": "", "lng": ""},
            "Escribe la dirección": {"direccion": "   "},
            "no es válida": {"lat": "abc"},
            "Valle de Aburrá": {"lat": "4.65", "lng": "-74.08"},
        }
        for mensaje, cambios in casos.items():
            respuesta = self._pedir(**cambios)
            self.assertEqual(respuesta.status_code, 400, mensaje)
            self.assertIn(mensaje, respuesta.text)
        self.assertEqual(storage.get_all_orders(), [])

    def test_sigue_funcionando_el_domicilio_por_barrio(self):
        respuesta = self._pedir(lat="", lng="", neighborhood="Robledo")
        self.assertEqual(respuesta.status_code, 200)
        pedido = storage.get_all_orders()[0]
        self.assertEqual((pedido.neighborhood, pedido.sede), ("Robledo", None))


class RecogerEnSedeTest(_ConBaseTemporal):
    LAURELES, POBLADO, ITAGUI = mapa.SEDES

    def _horas(self, sede, ahora):
        return [h.strftime("%H:%M") for h in mapa.horas_recogida(sede, ahora)]

    def test_horas_desde_que_esta_listo_dentro_del_turno_y_del_horizonte(self):
        horas = self._horas(self.LAURELES, datetime(2026, 12, 10, 13, 29, 10))
        self.assertEqual((horas[0], horas[-1]), ("13:45", "19:15"))  # listo 13:44:10 → 13:45; 6 h después → 19:15
        self.assertEqual(self._horas(self.POBLADO, datetime(2026, 12, 10, 7, 0))[0], "10:00")  # aún no abre
        self.assertEqual(self._horas(self.POBLADO, datetime(2026, 12, 11, 1, 0)), ["01:15", "01:30", "01:45"])  # pasa la medianoche
        self.assertEqual(self._horas(self.LAURELES, datetime(2026, 12, 10, 22, 50)), [])  # no alcanza a estar listo

    def test_validar_la_hora_de_recogida(self):
        ahora = datetime(2026, 12, 10, 13, 29, 10)
        self.assertEqual(mapa.validar_recogida("Sede Laureles", "", ahora), (datetime(2026, 12, 10, 13, 44), None))
        self.assertEqual(mapa.validar_recogida("Sede Laureles", "2026-12-10T13:45", ahora), (datetime(2026, 12, 10, 13, 45), None))
        malas = {"2026-12-10T13:40": "horario", "2026-12-10T13:00": "horario", "2026-12-10T23:00": "horario",
                 "2026-12-10T13:45+00:00": "horario", "mañana": "no es válida"}
        for hora, mensaje in malas.items():
            self.assertIn(mensaje, mapa.validar_recogida("Sede Laureles", hora, ahora)[1], hora)
        self.assertIn("Elige una de nuestras sedes", mapa.validar_recogida("Sede Marte", "", ahora)[1])
        self.assertIn("cerrada", mapa.validar_recogida("Sede Itagüí", "", datetime(2026, 12, 10, 21, 30))[1])

    def _pedir(self, **cambios):
        producto = storage.get_products()[0]
        datos = {"client": "Ana", "channel": "local", "product_id": [str(producto.id)], "quantity": ["1"],
                 "recoger": "1", "sede": "Sede Laureles", "recoger_a": "2026-12-10T12:30"}
        datos.update(cambios)
        with mock.patch.object(mapa, "datetime", _HoraFija):
            return self.client.post("/pedidos", data=datos)

    def test_pedido_para_recoger(self):
        respuesta = self._pedir()
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("Recógelo en Sede Laureles", respuesta.text)
        pedido = storage.get_all_orders()[0]
        self.assertEqual((pedido.sede, pedido.recoger_a, pedido.lat), ("Sede Laureles", "2026-12-10T12:30", None))
        self.entrar("cocina")
        self.assertIn("recoge en <strong>Sede Laureles</strong> a las 12:30", self.client.get("/cocina").text)

    def test_recoger_sin_sede_o_con_hora_invalida_se_rechaza(self):
        self.assertIn("Elige la sede", self._pedir(sede="").text)
        self.assertIn("dentro del horario", self._pedir(recoger_a="2026-12-10T07:00").text)
        self.assertEqual(storage.get_all_orders(), [])

    def test_la_portada_trae_los_dos_apartados(self):
        with mock.patch.object(mapa, "datetime", _HoraFija):
            html = self.client.get("/").text
        for texto in ("Recoger en una sede", 'value="Sede Itagüí"', 'id="panel-recoger"', 'id="domicilios"', 'name="recoger_a"'):
            self.assertIn(texto, html)


class UbicacionOcultaEnLogsTest(unittest.TestCase):
    def test_direccion_y_coordenadas_no_quedan_en_el_registro(self):
        cuerpo = "client=Ana&lat=6.2090&lng=-75.5670&direccion=Cra+37+%23+8A-20"
        self.assertEqual(http_log._ocultar(cuerpo), "client=Ana&lat=***&lng=***&direccion=***")
        self.assertEqual(http_log._ocultar('{"lat": 6.209, "lng": -75.567}'), '{"lat": "***", "lng": "***"}')

    def test_tambien_en_cuerpos_cortados_o_multipart(self):
        cortado = '{"client": "Ana", "direccion": "Cra 37 # 8A-20, apto 50'  # el registro corta cuerpos largos
        self.assertNotIn("Cra 37", http_log._ocultar(cortado))
        multipart = 'name="direccion"\r\n\r\nCra 37 # 8A-20\r\nname="lat"\r\n\r\n6.209\r\n'
        self.assertEqual(http_log._ocultar(multipart), 'name="direccion"\r\n\r\n***\r\nname="lat"\r\n\r\n***\r\n')
        self.assertNotIn("6.2", http_log._ocultar("texto libre con lat=6.2090&plato=papas"))


if __name__ == "__main__":
    unittest.main()
