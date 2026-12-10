"""Datos iniciales: menú, ingredientes, barrios y distancias del grafo de domicilios.

Los barrios corresponden a zonas reales de Medellín (el mismo tipo de ejemplo
usado en la diapositiva de grafos: Belén Castilla, El Poblado, etc.) y las
distancias son aproximadas, pensadas para que el grafo tenga varias rutas
posibles entre el restaurante y cada barrio -tal como en el ejemplo A-B-C-D
de la diapositiva, donde el camino más corto no siempre es el directo.
"""

from appresso_food.nucleo.graph import RESTAURANT_NODE

PRODUCTS = [
    ("Hamburguesa Clásica", "Hamburguesas", 16000),
    ("Hamburguesa Doble", "Hamburguesas", 21000),
    ("Perro Caliente", "Perros calientes", 12000),
    ("Alitas BBQ x6", "Pollo", 19000),
    ("Papas Fritas", "Acompañantes", 8000),
    ("Papas con Queso", "Acompañantes", 11000),
    ("Pizza Personal", "Pizza", 17000),
    ("Ensalada César", "Saludable", 14000),
    ("Malteada", "Bebidas", 9000),
    ("Gaseosa", "Bebidas", 5000),
]

INGREDIENTS = [
    ("Pan de hamburguesa", 500, "unidad"),
    ("Carne de res", 400, "porción"),
    ("Pollo", 300, "porción"),
    ("Salchicha", 300, "unidad"),
    ("Papa", 800, "porción"),
    ("Queso", 600, "porción"),
    ("Masa de pizza", 200, "unidad"),
    ("Lechuga", 500, "porción"),
    ("Tomate", 500, "porción"),
    ("Salsa BBQ", 400, "porción"),
    ("Leche", 300, "porción"),
    ("Gaseosa (lata)", 500, "unidad"),
]

# product_name -> [(ingredient_name, qty_required), ...]
PRODUCT_INGREDIENTS = {
    "Hamburguesa Clásica": [("Pan de hamburguesa", 1), ("Carne de res", 1), ("Lechuga", 1), ("Tomate", 1)],
    "Hamburguesa Doble": [("Pan de hamburguesa", 1), ("Carne de res", 2), ("Queso", 1), ("Lechuga", 1)],
    "Perro Caliente": [("Pan de hamburguesa", 1), ("Salchicha", 1), ("Salsa BBQ", 1)],
    "Alitas BBQ x6": [("Pollo", 2), ("Salsa BBQ", 1)],
    "Papas Fritas": [("Papa", 1)],
    "Papas con Queso": [("Papa", 1), ("Queso", 1)],
    "Pizza Personal": [("Masa de pizza", 1), ("Queso", 1), ("Tomate", 1)],
    "Ensalada César": [("Lechuga", 1), ("Tomate", 1), ("Pollo", 1)],
    "Malteada": [("Leche", 1)],
    "Gaseosa": [("Gaseosa (lata)", 1)],
}

# El restaurante está ubicado en Laureles y conecta con varios barrios;
# algunos barrios solo se alcanzan pasando por otro (para que Dijkstra tenga
# que comparar rutas, igual que el ejemplo A -> B directo vs A -> C -> D -> B).
NEIGHBORHOODS = [
    "Laureles",
    "El Poblado",
    "Belén Castilla",
    "Belén Rincón",
    "Robledo",
    "Envigado",
    "Sabaneta",
    "Centro",
    "Buenos Aires",
    "Itagüí",
]

EDGES = [
    (RESTAURANT_NODE, "Laureles", 0.8),
    ("Laureles", "Robledo", 3.5),
    ("Laureles", "Belén Castilla", 2.6),
    ("Laureles", "Centro", 4.0),
    ("Belén Castilla", "Belén Rincón", 1.8),
    ("Belén Castilla", "El Poblado", 6.5),
    ("Belén Rincón", "Itagüí", 3.2),
    ("Centro", "Buenos Aires", 3.0),
    ("Centro", "El Poblado", 4.5),
    ("Buenos Aires", "El Poblado", 2.4),
    ("El Poblado", "Envigado", 3.8),
    ("Envigado", "Sabaneta", 2.9),
    ("Itagüí", "Sabaneta", 2.2),
    ("Itagüí", "Envigado", 4.1),
]

# Centro aproximado de cada barrio en el mapa real (lat, lng). Un punto marcado por el cliente se asocia al barrio
# más cercano, que es el nodo del grafo donde termina Dijkstra.
BARRIOS_COORD = {
    "Laureles": (6.2452, -75.5968),
    "El Poblado": (6.2100, -75.5700),
    "Belén Castilla": (6.2306, -75.6040),
    "Belén Rincón": (6.2197, -75.6177),
    "Robledo": (6.2775, -75.5985),
    "Envigado": (6.1716, -75.5874),
    "Sabaneta": (6.1515, -75.6163),
    "Centro": (6.2520, -75.5685),
    "Buenos Aires": (6.2390, -75.5540),
    "Itagüí": (6.1730, -75.6110),
}

# Sedes (ficticias, en puntos reales de la ciudad). "nodo" es su nodo en el grafo: desde ahí corre Dijkstra.
# Una sede atiende si está abierta y el punto queda dentro de su radio; si cierra <= abre, cierra pasada la medianoche.
SEDES = [
    {"nombre": "Sede Laureles", "nodo": RESTAURANT_NODE, "lat": 6.2447, "lng": -75.5916, "radio_km": 5.0,
     "abre": "08:00", "cierra": "23:00", "direccion": "Circular 1 con Cra. 70, Laureles"},
    {"nombre": "Sede El Poblado", "nodo": "El Poblado", "lat": 6.2088, "lng": -75.5674, "radio_km": 5.0,
     "abre": "10:00", "cierra": "02:00", "direccion": "Parque Lleras, El Poblado"},
    {"nombre": "Sede Itagüí", "nodo": "Itagüí", "lat": 6.1719, "lng": -75.6114, "radio_km": 5.0,
     "abre": "09:00", "cierra": "21:00", "direccion": "Parque principal de Itagüí"},
]

# Usuarios del equipo (ficticios) con su rol. Los roles válidos están en el CHECK de la tabla users.
USERS = [
    ("Laura Gómez", "laura.admin@appresso.test", "admin"),
    ("Carlos Ruiz", "carlos.caja@appresso.test", "cajero"),
    ("Marta Díaz", "marta.cocina@appresso.test", "cocina"),
    ("Andrés Soto", "andres.domicilios@appresso.test", "repartidor"),
]
