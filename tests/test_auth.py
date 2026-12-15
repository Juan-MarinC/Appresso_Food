"""Versión administrador: inicio de sesión del equipo, permisos por rol y lo que el cliente ve sin cuenta."""

import os
import re
from unittest import mock

from fastapi.testclient import TestClient

from appresso_food.api import auth, http_log
from appresso_food.nucleo import storage
from test_gestos import CONTRASENA_PRUEBA, _ConBaseTemporal


class ContrasenaTest(_ConBaseTemporal):
    def test_se_guarda_cifrada_y_se_verifica(self):
        guardado = auth.cifrar("clave-larga-123")
        self.assertNotIn("clave-larga-123", guardado)
        self.assertNotEqual(guardado, auth.cifrar("clave-larga-123"))  # sal distinta cada vez
        self.assertTrue(auth.verificar("clave-larga-123", guardado))
        self.assertFalse(auth.verificar("otra-clave-123", guardado))
        self.assertFalse(auth.verificar("lo que sea", None))
        self.assertFalse(auth.verificar("lo que sea", "basura$sin$formato"))

    def test_politica_minima(self):
        self.assertIsNotNone(auth.problema_contrasena("corta1"))
        self.assertIsNotNone(auth.problema_contrasena("solamenteletras"))
        self.assertIsNone(auth.problema_contrasena("hamburguesa-2026"))

    def test_la_contrasena_no_queda_en_el_registro(self):
        self.assertEqual(http_log._ocultar("email=ana%40x.co&contrasena=secreta-123"), "email=***&contrasena=***")
        evento = '{"data": {"transaction": {"customer_email": "ana@x.co", "status": "APPROVED"}}}'  # evento de Wompi
        self.assertNotIn("ana@x.co", http_log._ocultar(evento))


class LoginTest(_ConBaseTemporal):
    def _login(self, email="cocina.prueba@appresso.test", contrasena=CONTRASENA_PRUEBA, **extra):
        return self.client.post("/admin/login", data={"email": email, "contrasena": contrasena, **extra}, follow_redirects=False)

    def setUp(self):
        super().setUp()
        self.entrar("cocina")
        self.client.cookies.clear()

    def test_entrar_deja_una_cookie_segura_y_lleva_a_donde_iba(self):
        r = self._login(siguiente="/cocina")
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/cocina"))
        cookie = r.headers["set-cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=lax", cookie)
        token = re.search(rf"{auth.COOKIE}=([^;]+)", cookie).group(1)
        self.assertNotIn(token, str(storage.session_user(auth._hash(token))))  # la base guarda el hash, no el token

    def test_no_redirige_a_otro_sitio(self):
        for malo in ("//malo.example", "https://malo.example", "/\\malo.example", "/\t/malo.example", "/\n/malo.example", " //malo.example"):
            self.assertEqual(self._login(siguiente=malo).headers["location"], "/admin")

    def test_errores_y_bloqueo_por_intentos(self):
        self.assertEqual(self._login(contrasena="equivocada-1").status_code, 401)
        self.assertEqual(self._login(email="nadie@appresso.test").status_code, 401)
        for _ in range(auth.MAX_INTENTOS):
            self._login(contrasena="equivocada-1")
        bloqueado = self._login()  # ni con la contraseña correcta
        self.assertEqual(bloqueado.status_code, 429)
        self.assertIn("15 minutos", bloqueado.text)

    def test_un_extrano_no_deja_por_fuera_al_equipo(self):
        async def desde_otra_ip(scope, receive, send):
            await self.client.app({**scope, "client": ("203.0.113.9", 50000)}, receive, send)
        extrano = TestClient(desde_otra_ip)

        def probar(cliente, email, contrasena=CONTRASENA_PRUEBA):
            return cliente.post("/admin/login", data={"email": email, "contrasena": contrasena}, follow_redirects=False).status_code
        correo = "cocina.prueba@appresso.test"
        for _ in range(auth.MAX_INTENTOS):
            self.assertEqual(probar(extrano, correo, "equivocada-1"), 401)
        self.assertEqual(probar(extrano, correo.upper()), 429)  # el extraño queda bloqueado, también con mayúsculas
        self.assertEqual(probar(self.client, correo), 303)  # el empleado entra desde su equipo
        for _ in range(auth.MAX_INTENTOS):
            probar(self.client, correo, "se-le-olvido-1")
        self.assertEqual(probar(self.client, correo), 429)
        self.entrar("cajero")  # alguien del local olvidó su clave: los demás, en el mismo wifi, siguen entrando
        for n in range(auth.MAX_INTENTOS_IP):
            probar(extrano, f"nadie{n}@appresso.test", "equivocada-1")
        self.assertEqual(probar(extrano, "cajero.prueba@appresso.test"), 429)  # probar muchos correos también se corta
        self.assertEqual(probar(self.client, "cajero.prueba@appresso.test"), 303)

    def test_un_ataque_repartido_entre_muchas_ip_tambien_se_corta(self):
        ip = {"actual": ""}

        async def desde_la_ip(scope, receive, send):
            await self.client.app({**scope, "client": (ip["actual"], 50000)}, receive, send)
        red = TestClient(desde_la_ip)
        correo = "cocina.prueba@appresso.test"

        def probar(direccion, contrasena="equivocada-1"):
            ip["actual"] = direccion
            return red.post("/admin/login", data={"email": correo, "contrasena": contrasena}, follow_redirects=False).status_code
        # Una dirección IPv6 nueva por intento, todas de la misma conexión (/64): cuentan como una.
        self.assertEqual([probar(f"2001:db8:1:2::{n:x}") for n in range(1, 8)], [401] * auth.MAX_INTENTOS + [429] * 2)
        # Muchas conexiones distintas: se corta al llegar al tope del correo.
        estados = [probar(f"198.51.100.{n}") for n in range(1, auth.MAX_INTENTOS_CORREO + 1)]
        self.assertEqual(estados.count(401), auth.MAX_INTENTOS_CORREO - auth.MAX_INTENTOS)
        self.assertEqual(probar("203.0.113.50", CONTRASENA_PRUEBA), 429)
        self.assertEqual(self._login().status_code, 303)  # el empleado entra desde donde siempre (setUp ya entró allí)

    def test_inactivo_o_sin_contrasena_no_entra(self):
        fila = storage.user_for_login("cocina.prueba@appresso.test")
        storage.update_user(fila[0], fila[1], fila[2], fila[3], False)
        self.assertEqual(self._login().status_code, 401)
        self.assertEqual(self._login(email="laura.admin@appresso.test", contrasena="").status_code, 401)  # sembrado sin contraseña

    def test_salir_y_cambiar_la_contrasena_cierran_la_sesion(self):
        self._login()
        self.assertEqual(self.client.get("/cocina").status_code, 200)
        self.client.post("/admin/salir")
        self.assertEqual(self.client.get("/cocina", follow_redirects=False).status_code, 303)
        self._login()
        storage.set_password(storage.user_for_login("cocina.prueba@appresso.test")[0], auth.cifrar("nueva-clave-123"))
        self.assertEqual(self.client.get("/cocina", follow_redirects=False).status_code, 303)


class PermisosTest(_ConBaseTemporal):
    def test_cada_rol_ve_solo_sus_secciones(self):
        esperado = {
            "admin": {"/cocina": 200, "/facturas": 200, "/panel": 200, "/dashboard": 200, "/administracion": 200, "/laboratorio": 200},
            "cajero": {"/cocina": 200, "/facturas": 200, "/panel": 403, "/administracion": 403, "/laboratorio": 403},
            "cocina": {"/cocina": 200, "/facturas": 403, "/dashboard": 403, "/laboratorio": 403},
            "repartidor": {"/cocina": 200, "/facturas": 403},
        }
        for rol, rutas in esperado.items():
            self.client.cookies.clear()
            self.entrar(rol)
            for ruta, estado in rutas.items():
                self.assertEqual(self.client.get(ruta).status_code, estado, (rol, ruta))

    def test_inicio_y_menu_del_equipo(self):
        self.entrar("cocina")
        inicio = self.client.get("/admin").text
        self.assertIn("Cocina y despacho", inicio)
        self.assertNotIn("Facturas y pagos", inicio)
        self.assertIn('action="/admin/salir"', inicio)
        self.client.cookies.clear()
        tienda = self.client.get("/").text
        self.assertNotIn('href="/cocina"', tienda)  # la tienda no muestra el menú del equipo
        self.assertEqual(self.client.get("/admin", follow_redirects=False).headers["location"], "/admin/login?siguiente=/admin")


class AdminInicialTest(_ConBaseTemporal):
    def test_se_crea_una_vez_desde_variables_de_entorno(self):
        with mock.patch.dict(os.environ, {"APPRESSO_ADMIN_EMAIL": "dueno@appresso.test", "APPRESSO_ADMIN_PASSWORD": "clave-del-dueno-1"}):
            auth.crear_admin_inicial()
            fila = storage.user_for_login("dueno@appresso.test")
            self.assertEqual(fila[3], "admin")
            self.assertTrue(auth.verificar("clave-del-dueno-1", fila[5]))
            storage.set_password(fila[0], auth.cifrar("cambiada-despues-1"))
            auth.crear_admin_inicial()  # en el siguiente arranque no la pisa
            self.assertTrue(auth.verificar("cambiada-despues-1", storage.user_for_login("dueno@appresso.test")[5]))

    def test_una_contrasena_debil_no_se_usa(self):
        with mock.patch.dict(os.environ, {"APPRESSO_ADMIN_EMAIL": "dueno@appresso.test", "APPRESSO_ADMIN_PASSWORD": "123"}):
            auth.crear_admin_inicial()
        self.assertIsNone(storage.user_for_login("dueno@appresso.test"))


class PagoPrimeroTest(_ConBaseTemporal):
    """El pedido de un cliente entra a cocina cuando se paga; el que toma la caja con sesión entra de una vez."""

    def _pedir(self):
        producto = storage.get_products()[0]
        return self.client.post("/pedidos", data={"client": "Ana", "channel": "local", "product_id": [str(producto.id)], "quantity": ["1"]})

    def test_el_cliente_paga_antes_de_que_cocina_lo_vea(self):
        from appresso_food.nucleo import runtime
        html = self._pedir().text
        pedido = storage.get_all_orders()[-1]
        self.assertEqual(pedido.status, "Pendiente de pago")
        self.assertIn("Falta un paso: paga tu pedido", html)
        self.assertNotIn(pedido.order_id, runtime.pending_queue.as_list())
        self.assertNotIn(f'"turno": {pedido.order_id}', self.client.get("/api/turnos").text)
        self.assertTrue(runtime.confirmar_pago(pedido.order_id))
        self.assertIn(pedido.order_id, runtime.pending_queue.as_list())
        self.assertFalse(runtime.confirmar_pago(pedido.order_id))  # una sola vez

    def test_la_caja_con_sesion_cobra_en_el_mostrador(self):
        from appresso_food.nucleo import runtime
        self._pedir()
        pedido = storage.get_all_orders()[-1]
        self.entrar("cocina")
        cocina = self.client.get("/cocina").text
        self.assertIn("Por cobrar", cocina)
        self.assertNotIn("Cobrado en caja", cocina)  # cocina ve la lista pero no cobra
        token = re.search(r'name="token" value="([^"]+)"', cocina).group(1)
        self.assertEqual(self.client.post(f"/cocina/cobrar/{pedido.order_id}", data={"token": token}).status_code, 403)
        self.entrar("cajero")
        token = re.search(r'name="token" value="([^"]+)"', self.client.get("/cocina").text).group(1)
        self.client.post(f"/cocina/cobrar/{pedido.order_id}", data={"token": token})
        pagado = storage.get_order(pedido.order_id)
        self.assertTrue(pagado.paid_txn.startswith("CAJA-"))
        self.assertIn(pedido.order_id, runtime.pending_queue.as_list())
        self._pedir()  # con la sesión de caja abierta, el pedido entra directo a la cola
        self.assertEqual(storage.get_all_orders()[-1].status, "Solicitado")
        for rol in ("cocina", "repartidor"):  # las demás cuentas del equipo pagan como cualquiera
            self.entrar(rol)
            self._pedir()
            self.assertEqual(storage.get_all_orders()[-1].status, "Pendiente de pago", rol)


class CancelarSinPagarTest(_ConBaseTemporal):
    def _pedir(self):
        producto = storage.get_products()[0]
        self.client.post("/pedidos", data={"client": "Ana", "channel": "local", "product_id": [str(producto.id)], "quantity": ["1"]})
        return storage.get_all_orders()[-1]

    def _stock(self):
        return {i.name: i.stock_qty for i in storage.get_ingredients()}

    def test_la_caja_cancela_y_vuelve_el_inventario(self):
        from appresso_food.nucleo import facturacion
        antes = self._stock()
        pedido = self._pedir()
        self.assertNotEqual(self._stock(), antes)  # el pedido aparta el inventario
        self.entrar("cocina")
        token = re.search(r'name="token" value="([^"]+)"', self.client.get("/cocina").text).group(1)
        self.assertEqual(self.client.post(f"/cocina/cancelar/{pedido.order_id}", data={"token": token}).status_code, 403)
        self.entrar("cajero")
        token = re.search(r'name="token" value="([^"]+)"', self.client.get("/cocina").text).group(1)
        self.client.post(f"/cocina/cancelar/{pedido.order_id}", data={"token": token})
        self.assertEqual(storage.get_order(pedido.order_id).status, "Cancelado")
        self.assertEqual(self._stock(), antes)
        facturas = storage.get_invoices()
        emitida = next(f for f in facturas if f["order_id"] == pedido.order_id and f["kind"] != "ANULACION")
        self.assertIn(emitida["number"], facturacion.anuladas(facturas))  # anulada con nota crédito, sigue en la cadena
        self.client.cookies.clear()
        self.assertIn("Este pedido se canceló", self.client.get(f"/pagar/{pedido.order_id}?clave={pedido.pay_key}").text)
        api = self.client.post(f"/api/pedidos/{pedido.order_id}/pago", json={"idTxn": "t1", "clave": pedido.pay_key})
        self.assertEqual(api.status_code, 409)

    def test_a_las_tres_horas_sin_pagar_se_cancela_solo(self):
        import sqlite3
        from datetime import datetime, timedelta
        from appresso_food.nucleo import runtime
        viejo, nuevo = self._pedir(), self._pedir()
        hace = (datetime.now() - timedelta(minutes=runtime.MINUTOS_PARA_PAGAR + 1)).isoformat(timespec="seconds")
        conn = sqlite3.connect(storage.DB_PATH)
        conn.execute("UPDATE orders SET created_at = ? WHERE order_id = ?", (hace, viejo.order_id))
        conn.commit()
        conn.close()  # en Windows, una conexión abierta impide borrar la base temporal
        self.assertEqual(runtime.vencer_sin_pagar(), 1)
        self.assertEqual(storage.get_order(viejo.order_id).status, "Cancelado")
        self.assertEqual(storage.get_order(nuevo.order_id).status, "Pendiente de pago")


class ClienteSinCuentaTest(_ConBaseTemporal):
    def _pedido(self):
        producto = storage.get_products()[0]
        self.client.post("/pedidos", data={"client": "Ana", "channel": "local", "product_id": [str(producto.id)], "quantity": ["1"]})
        return storage.get_all_orders()[-1]

    def test_seguimiento_con_enlace_privado(self):
        producto = storage.get_products()[0]
        html = self.client.post("/pedidos", data={"client": "Ana", "channel": "local", "product_id": [str(producto.id)], "quantity": ["1"]}).text
        pedido = storage.get_all_orders()[-1]
        self.assertIn(f"/pedidos/{pedido.order_id}?clave={pedido.pay_key}", html)
        self.assertIn("En preparación", html)
        self.assertNotIn("/clientes/", html)  # ya no hay una página pública con los pedidos de cualquiera por nombre
        self.assertEqual(self.client.get("/clientes/Ana", follow_redirects=False).status_code, 303)

    def _pasarela_en_memoria(self):
        from appresso_food.antifraude import fraud_routes
        from appresso_food.antifraude.fraud_config import FraudConfig
        from appresso_food.antifraude.fraud_repo import InMemoryRepository
        from appresso_food.antifraude.fraud_service import FraudService
        servicio = FraudService(FraudConfig.from_env(), InMemoryRepository())
        servicio.startup()
        return mock.patch.object(fraud_routes, "_service", servicio)

    def test_el_cliente_paga_con_un_formulario_normal(self):
        pedido = self._pedido()
        pagina = self.client.get(f"/pagar/{pedido.order_id}?clave={pedido.pay_key}").text
        self.assertIn("Pagar tu pedido", pagina)
        for interno in ("barra--admin", "Ventana deslizante", "hash", "HMAC", "JSON"):
            self.assertNotIn(interno, pagina)  # nada de la pasarela por dentro
        self.assertEqual(self.client.get(f"/pagar/{pedido.order_id}?clave=adivinada").status_code, 404)
        for campo in ("cedula", "email", "nombre"):
            self.assertNotIn(f'name="{campo}"', pagina)
        datos = {"clave": pedido.pay_key, "nombre": "Persona Ficticia", "email": "persona@correo.com", "cedula": "1012345678", "metodo": "Nequi"}
        with self._pasarela_en_memoria():
            malo = self.client.post(f"/pagar/{pedido.order_id}", data={**datos, "metodo": "Trueque"})
            self.assertEqual(malo.status_code, 400)
            self.assertIsNone(storage.get_order(pedido.order_id).paid_txn)
            bueno = self.client.post(f"/pagar/{pedido.order_id}", data=datos, follow_redirects=False)
            from appresso_food.antifraude import fraud_routes
            guardada = str(fraud_routes.get_service().repo.get_transaction(storage.get_order(pedido.order_id).paid_txn))
        for dato in ("Ficticia", "persona@correo.com", "1012345678", "Ana"):  # GET /api/transactions es público
            self.assertNotIn(dato, guardada)
        self.assertEqual(bueno.status_code, 303)  # recargar después no reenvía el pago
        self.assertIn("¡Pago aprobado!", self.client.get(bueno.headers["location"]).text)
        self.assertIsNotNone(storage.get_order(pedido.order_id).paid_txn)

    def test_la_pasarela_completa_es_del_administrador(self):
        from fastapi import FastAPI
        from appresso_food.antifraude import fraud_routes
        app = FastAPI()
        app.include_router(fraud_routes.router)
        pedido = self._pedido()
        publico = TestClient(app)
        self.assertEqual(publico.get(f"/transacciones?pedido={pedido.order_id}&clave={pedido.pay_key}", follow_redirects=False).status_code, 303)
