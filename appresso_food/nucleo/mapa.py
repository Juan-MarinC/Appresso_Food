"""Domicilios sobre el mapa real: sedes con horario y cobertura, y cuánto tarda el pedido en llegar.

[EXPOSICIÓN] CÓMO SE ELIGE LA SEDE
El cliente marca su punto exacto en el mapa. El punto se asocia al barrio más cercano (un nodo del grafo). Para cada
sede abierta cuyo radio cubre el punto se corre Dijkstra desde el nodo de la sede hasta ese barrio y se suma el último
tramo (del centro del barrio hasta la puerta). Gana la sede que llega antes. El servidor siempre recalcula: el
navegador solo manda lat y lng.
"""

import math
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from appresso_food.nucleo import runtime
from appresso_food.nucleo.graph import RESTAURANT_NODE
from appresso_food.nucleo.seed_data import BARRIOS_COORD, SEDES

PREPARACION_MIN = 15   # minutos de cocina antes de salir
FACTOR_VIA = 1.3       # las calles no van en línea recta: 1 km en el mapa son ~1,3 km de vía
MAX_KM_BARRIO = 3.0    # más lejos que esto del barrio conocido más cercano: fuera de la zona del grafo
ZONA = (6.10, 6.36, -75.70, -75.50)  # Valle de Aburrá: lat mín, lat máx, lng mín, lng máx
INTERVALO_RECOGIDA = 15                # minutos entre las horas que se ofrecen para recoger
HORIZONTE_RECOGIDA = timedelta(hours=6)  # se puede programar la recogida hasta 6 horas después


def distancia_km(a, b) -> float:
    """Haversine: distancia en línea recta entre dos puntos (lat, lng) sobre la Tierra."""
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def en_zona(lat: float, lng: float) -> bool:
    lat_min, lat_max, lng_min, lng_max = ZONA
    return lat_min <= lat <= lat_max and lng_min <= lng <= lng_max  # NaN o infinito quedan por fuera


def barrio_cercano(punto) -> tuple:
    """(barrio, km) del barrio del grafo más cercano al punto. O(barrios)."""
    return min(((barrio, distancia_km(centro, punto)) for barrio, centro in BARRIOS_COORD.items()), key=lambda x: x[1])


def abierta(sede: dict, ahora: datetime) -> bool:
    abre, cierra, hora = sede["abre"], sede["cierra"], ahora.strftime("%H:%M")
    return abre <= hora < cierra if abre < cierra else (hora >= abre or hora < cierra)


def cotizar(lat: float, lng: float, ahora: Optional[datetime] = None) -> dict:
    """Qué sede atiende el punto y en cuánto llega. `sedes` trae el estado de cada una para mostrarlo en el mapa."""
    ahora = ahora or datetime.now()
    if not en_zona(lat, lng):
        return {"ok": False, "motivo": "FUERA_DE_ZONA", "sedes": [],
                "mensaje": "Por ahora solo llevamos domicilios en Medellín y el sur del Valle de Aburrá."}
    punto = (lat, lng)
    barrio, km_barrio = barrio_cercano(punto)
    ultimo_tramo = km_barrio * FACTOR_VIA
    sedes, mejor, cubre_cerrada = [], None, False
    for sede in SEDES:
        recta = distancia_km((sede["lat"], sede["lng"]), punto)
        info = {"nombre": sede["nombre"], "horario": f"{sede['abre']} a {sede['cierra']}", "km_recta": round(recta, 1)}
        camino = runtime.graph.shortest_path(sede["nodo"], barrio) if km_barrio <= MAX_KM_BARRIO else None
        if not abierta(sede, ahora):
            info["estado"] = "cerrada"
            cubre_cerrada |= recta <= sede["radio_km"] and camino is not None
        elif recta > sede["radio_km"] or camino is None:
            info["estado"] = "lejos"
        else:
            ruta, km_grafo = camino  # Dijkstra desde el nodo de la sede hasta el barrio del cliente
            km = km_grafo + ultimo_tramo
            minutos_camino = int(runtime.graph.eta_minutes(km) + 0.5)  # redondeo hacia arriba en .5, igual que la confirmación
            info.update(estado="disponible", ruta=ruta, distancia_km=round(km, 1),
                        minutos_camino=minutos_camino, minutos_total=PREPARACION_MIN + minutos_camino)
            if mejor is None or info["minutos_total"] < mejor["minutos_total"]:
                mejor = info
        sedes.append(info)
    if mejor is None:
        motivo = "SEDES_CERRADAS" if cubre_cerrada else "FUERA_DE_COBERTURA"
        mensaje = ("La sede que cubre tu dirección está cerrada en este momento." if motivo == "SEDES_CERRADAS"
                   else "Ninguna sede llega hasta ese punto. Prueba con una dirección más cercana a nuestras sedes.")
        return {"ok": False, "motivo": motivo, "mensaje": mensaje, "barrio": barrio, "sedes": sedes}
    mejor["elegida"] = True
    return {"ok": True, "barrio": barrio, "sede": mejor["nombre"], "ruta": mejor["ruta"], "distancia_km": mejor["distancia_km"],
            "preparacion_min": PREPARACION_MIN, "minutos_camino": mejor["minutos_camino"], "minutos_total": mejor["minutos_total"],
            "sedes": sedes}


def datos_mapa(ahora: Optional[datetime] = None) -> dict:
    """Lo que dibuja el mapa: sedes con su cobertura, y el grafo de barrios con coordenadas reales."""
    ahora = ahora or datetime.now()
    nodos = {barrio: list(c) for barrio, c in BARRIOS_COORD.items()}
    nodos[RESTAURANT_NODE] = [SEDES[0]["lat"], SEDES[0]["lng"]]  # el nodo "Restaurante" es la Sede Laureles
    return {
        "sedes": [{"nombre": s["nombre"], "lat": s["lat"], "lng": s["lng"], "radio_km": s["radio_km"], "direccion": s["direccion"],
                   "horario": f"{s['abre']} a {s['cierra']}", "abierta": abierta(s, ahora)} for s in SEDES],
        "nodos": nodos,
        "aristas": [{"origen": o, "destino": d, "km": km} for o, d, km in runtime.graph.edges()],
        "preparacion_min": PREPARACION_MIN,
    }


# --- Recoger en una sede ---------------------------------------------------------------------------------------------
def _sede(nombre: str) -> Optional[dict]:
    return next((s for s in SEDES if s["nombre"] == nombre), None)


def ventana(sede: dict, ahora: datetime) -> Tuple[datetime, datetime]:
    """(abre, cierra) del turno de la sede que está en curso o, si ya cerró, del próximo. Cubre horarios que pasan
    la medianoche (El Poblado de 10:00 a 02:00): a la 01:00 sigue en curso el turno que abrió ayer."""
    for dias in (-1, 0, 1):
        dia = ahora.date() + timedelta(days=dias)
        abre = datetime.combine(dia, datetime.strptime(sede["abre"], "%H:%M").time())
        cierra = datetime.combine(dia, datetime.strptime(sede["cierra"], "%H:%M").time())
        if cierra <= abre:
            cierra += timedelta(days=1)
        if cierra > ahora:
            return abre, cierra
    raise AssertionError("un turno de mañana siempre cierra después de ahora")


def horas_recogida(sede: dict, ahora: datetime) -> List[datetime]:
    """Horas (cada 15 min) en que se puede pasar: desde que el pedido estaría listo, dentro del turno y del horizonte."""
    abre, cierra = ventana(sede, ahora)
    t = max(ahora + timedelta(minutes=PREPARACION_MIN), abre)
    t = t.replace(second=0, microsecond=0) + timedelta(minutes=1 if t.second or t.microsecond else 0)
    t += timedelta(minutes=-t.minute % INTERVALO_RECOGIDA)
    horas = []
    while t < cierra and t <= ahora + HORIZONTE_RECOGIDA:
        horas.append(t)
        t += timedelta(minutes=INTERVALO_RECOGIDA)
    return horas


def sedes_recogida(ahora: Optional[datetime] = None) -> List[dict]:
    """Lo que muestra el apartado "Recoger en una sede": cada sede con su estado y las horas para pasar."""
    ahora = ahora or datetime.now()
    sedes = []
    for sede in SEDES:
        abre, cierra = ventana(sede, ahora)
        horas = horas_recogida(sede, ahora)
        abierta_ahora = abre <= ahora and ahora + timedelta(minutes=PREPARACION_MIN) <= cierra
        sedes.append({
            "nombre": sede["nombre"], "direccion": sede["direccion"], "horario": f"{sede['abre']} a {sede['cierra']}",
            "abierta": abierta_ahora,
            "pronto": (ahora + timedelta(minutes=PREPARACION_MIN)).strftime("%H:%M") if abierta_ahora else "",
            "abre_a": abre.strftime("%H:%M"),
            "horas": [[h.isoformat(timespec="minutes"), h.strftime("%H:%M")] for h in horas],
        })
    return sedes


def validar_recogida(nombre: str, hora_texto: str, ahora: Optional[datetime] = None) -> Tuple[Optional[datetime], Optional[str]]:
    """(hora en que pasa, None) o (None, mensaje). Sin hora es "lo antes posible": la sede debe estar abierta."""
    ahora = ahora or datetime.now()
    sede = _sede(nombre)
    if sede is None:
        return None, "Elige una de nuestras sedes para recoger el pedido."
    abre, cierra = ventana(sede, ahora)
    if not hora_texto:
        listo = (ahora + timedelta(minutes=PREPARACION_MIN)).replace(second=0, microsecond=0)
        if not abre <= ahora or listo > cierra:
            return None, f"{nombre} está cerrada en este momento. Elige a qué hora pasas por tu pedido."
        return listo, None
    try:
        hora = datetime.fromisoformat(hora_texto)
    except ValueError:
        return None, "La hora de recogida no es válida."
    valida = (hora.tzinfo is None and hora.second == 0 and hora.minute % INTERVALO_RECOGIDA == 0
              and abre <= hora < cierra and ahora <= hora <= ahora + HORIZONTE_RECOGIDA)
    if not valida:
        return None, f"Elige una hora de recogida dentro del horario de {nombre} ({sede['abre']} a {sede['cierra']})."
    return hora, None
