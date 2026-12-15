"""Persistencia en SQLite.

Relaciones del modelo (mínimo dos, con ambas tablas vinculadas de verdad):
  1. orders.neighborhood_id -> neighborhoods.id      (pedido <-> barrio)
  2. order_items.order_id   -> orders.id             (pedido <-> producto, vía tabla puente)
     order_items.product_id -> products.id
  3. product_ingredients    -> products / ingredients (producto <-> ingrediente, bono de inventario)

Con (1) y (2) ya se puede responder, por ejemplo, "qué producto es el más
pedido en Belén Castilla": se hace un join orders -> order_items -> products
filtrando por neighborhoods.name.
"""

import json
from contextlib import closing
import os
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from appresso_food.nucleo import seed_data
from appresso_food.nucleo.graph import RESTAURANT_NODE
from appresso_food.nucleo.models import Ingredient, Order, OrderItem, Product

# En Docker la base va en un volumen (APPRESSO_DB_PATH=/data/...) para no perder los pedidos al recrear el contenedor.
DB_PATH = Path(os.getenv("APPRESSO_DB_PATH") or Path(__file__).resolve().parent.parent / "appresso_food.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    price REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS ingredients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    stock_qty REAL NOT NULL,
    unit TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS product_ingredients (
    product_id INTEGER NOT NULL REFERENCES products(id),
    ingredient_id INTEGER NOT NULL REFERENCES ingredients(id),
    qty_required REAL NOT NULL,
    PRIMARY KEY (product_id, ingredient_id)
);

CREATE TABLE IF NOT EXISTS neighborhoods (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    is_restaurant INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS neighborhood_edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    origin_id INTEGER NOT NULL REFERENCES neighborhoods(id),
    destination_id INTEGER NOT NULL REFERENCES neighborhoods(id),
    distance_km REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    order_id INTEGER PRIMARY KEY AUTOINCREMENT,
    client TEXT NOT NULL,
    channel TEXT NOT NULL,
    neighborhood_id INTEGER REFERENCES neighborhoods(id),
    status TEXT NOT NULL,
    served_by TEXT,
    distance_km REAL,
    eta_minutes REAL,
    route TEXT,
    created_at TEXT NOT NULL,
    para_llevar INTEGER NOT NULL DEFAULT 0,
    notas TEXT,
    pay_key TEXT,
    sede TEXT,
    lat REAL,
    lng REAL,
    direccion TEXT,
    recoger_a TEXT
);

-- Pago de un pedido en la pasarela (antifraude): una transacción paga un solo pedido.
CREATE TABLE IF NOT EXISTS order_payments (
    order_id INTEGER PRIMARY KEY REFERENCES orders(order_id),
    id_txn TEXT NOT NULL UNIQUE,
    paid_at TEXT NOT NULL
);

-- Módulos operativos del final: categorías, usuarios con roles, facturas y pagos.
CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    description TEXT
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK (role IN ('admin', 'cajero', 'cocina', 'repartidor', 'cliente')),
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    password_hash TEXT
);
-- Sesiones del equipo: la cookie lleva un token al azar y aquí solo se guarda su SHA-256 (si alguien copia la base,
-- no puede entrar con lo que ve). Al borrar el usuario se borran sus sesiones.
CREATE TABLE IF NOT EXISTS sesiones (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expira TEXT NOT NULL
);
-- Facturas y anulaciones (notas crédito): solo se agregan, nunca se editan. Cada fila guarda el hash de la anterior
-- (prev_hash) y el suyo; si alguien cambia una fila, su hash deja de coincidir y la cadena se rompe desde ahí.
-- order_id sin REFERENCES: al deshacer un pedido se anula su factura (queda en la cadena) y el pedido se borra.
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('FACTURA', 'ANULACION')),
    order_id INTEGER NOT NULL,
    refers_to TEXT,
    subtotal REAL NOT NULL,
    discount_pct REAL NOT NULL,
    discount REAL NOT NULL,
    tax REAL NOT NULL,
    total REAL NOT NULL,
    reason TEXT,
    issued_by TEXT,
    created_at TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
-- Pagos y comprobantes, con su propia cadena de hashes.
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('PAGO', 'COMPROBANTE')),
    order_id INTEGER NOT NULL,
    invoice_number TEXT,
    method TEXT,
    amount REAL,
    id_txn TEXT,
    receipt_name TEXT,
    receipt_sha256 TEXT,
    created_at TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(order_id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL,
    unit_price REAL NOT NULL
);
"""


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    conn = _connect()
    conn.executescript(SCHEMA)
    # Bases creadas antes del kiosko: CREATE TABLE IF NOT EXISTS no agrega columnas nuevas.
    columnas = {col[1] for col in conn.execute("PRAGMA table_info(orders)")}
    for nombre, tipo in (("para_llevar", "INTEGER NOT NULL DEFAULT 0"), ("notas", "TEXT"), ("pay_key", "TEXT"),
                         ("sede", "TEXT"), ("lat", "REAL"), ("lng", "REAL"), ("direccion", "TEXT"), ("recoger_a", "TEXT")):
        if nombre not in columnas:
            conn.execute(f"ALTER TABLE orders ADD COLUMN {nombre} {tipo}")
    if "publico" not in {col[1] for col in conn.execute("PRAGMA table_info(products)")}:
        conn.execute("ALTER TABLE products ADD COLUMN publico INTEGER NOT NULL DEFAULT 0")
        # Hasta aquí todo producto fuera del menú inicial se creó por la API pública: no se vende hasta que el admin lo guarde.
        del_menu = [nombre for nombre, _, _ in seed_data.PRODUCTS]
        conn.execute(f"UPDATE products SET publico = 1 WHERE name NOT IN ({','.join('?' * len(del_menu))})", del_menu)
    if "password_hash" not in {col[1] for col in conn.execute("PRAGMA table_info(users)")}:
        conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT")
    conn.commit()
    _seed_if_empty(conn)
    conn.close()


def _seed_if_empty(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()

    cur.execute("SELECT COUNT(*) FROM products")
    if cur.fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO products (name, category, price) VALUES (?, ?, ?)",
            seed_data.PRODUCTS,
        )

    cur.execute("SELECT COUNT(*) FROM categories")
    if cur.fetchone()[0] == 0:
        cur.executemany(
            "INSERT OR IGNORE INTO categories (name) VALUES (?)",
            [(category,) for category in dict.fromkeys(row[0] for row in cur.execute("SELECT category FROM products").fetchall())],
        )

    cur.execute("SELECT COUNT(*) FROM users")
    if cur.fetchone()[0] == 0:
        ahora = datetime.now().isoformat(timespec="seconds")
        cur.executemany(
            "INSERT INTO users (name, email, role, created_at) VALUES (?, ?, ?, ?)",
            [(name, email, role, ahora) for name, email, role in seed_data.USERS],
        )

    cur.execute("SELECT COUNT(*) FROM ingredients")
    if cur.fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO ingredients (name, stock_qty, unit) VALUES (?, ?, ?)",
            seed_data.INGREDIENTS,
        )

    cur.execute("SELECT COUNT(*) FROM product_ingredients")
    if cur.fetchone()[0] == 0:
        product_ids = dict(cur.execute("SELECT name, id FROM products").fetchall())
        ingredient_ids = dict(cur.execute("SELECT name, id FROM ingredients").fetchall())
        rows = []
        for product_name, requirements in seed_data.PRODUCT_INGREDIENTS.items():
            for ingredient_name, qty in requirements:
                rows.append((product_ids[product_name], ingredient_ids[ingredient_name], qty))
        cur.executemany(
            "INSERT INTO product_ingredients (product_id, ingredient_id, qty_required) VALUES (?, ?, ?)",
            rows,
        )

    cur.execute("SELECT COUNT(*) FROM neighborhoods")
    if cur.fetchone()[0] == 0:
        cur.execute(
            "INSERT INTO neighborhoods (name, is_restaurant) VALUES (?, 1)",
            (RESTAURANT_NODE,),
        )
        cur.executemany(
            "INSERT INTO neighborhoods (name, is_restaurant) VALUES (?, 0)",
            [(name,) for name in seed_data.NEIGHBORHOODS],
        )

    cur.execute("SELECT COUNT(*) FROM neighborhood_edges")
    if cur.fetchone()[0] == 0:
        name_to_id = dict(cur.execute("SELECT name, id FROM neighborhoods").fetchall())
        cur.executemany(
            "INSERT INTO neighborhood_edges (origin_id, destination_id, distance_km) VALUES (?, ?, ?)",
            [(name_to_id[a], name_to_id[b], dist) for a, b, dist in seed_data.EDGES],
        )

    conn.commit()


# ---------------------------------------------------------------------------
# Productos e ingredientes
# ---------------------------------------------------------------------------

def get_products() -> List[Product]:
    conn = _connect()
    rows = conn.execute("SELECT id, name, category, price, publico FROM products ORDER BY category, name").fetchall()
    conn.close()
    return [Product(*row[:4], bool(row[4])) for row in rows]


def get_product(product_id: int) -> Optional[Product]:
    conn = _connect()
    row = conn.execute("SELECT id, name, category, price, publico FROM products WHERE id = ?", (product_id,)).fetchone()
    conn.close()
    return Product(*row[:4], bool(row[4])) if row else None


def get_ingredients() -> List[Ingredient]:
    conn = _connect()
    rows = conn.execute("SELECT id, name, stock_qty, unit FROM ingredients ORDER BY name").fetchall()
    conn.close()
    return [Ingredient(*row) for row in rows]


def _recipe(cur: sqlite3.Cursor, product_id: int) -> List[Tuple[int, float]]:
    return cur.execute(
        "SELECT ingredient_id, qty_required FROM product_ingredients WHERE product_id = ?",
        (product_id,),
    ).fetchall()


def missing_ingredients(items: List[OrderItem]) -> List[str]:
    """Ingredientes cuyo inventario no alcanza para preparar todos los items juntos."""
    conn = _connect()
    cur = conn.cursor()
    needed: Dict[int, float] = {}
    for item in items:
        for ingredient_id, qty_required in _recipe(cur, item.product_id):
            needed[ingredient_id] = needed.get(ingredient_id, 0) + qty_required * item.quantity
    missing = []
    for ingredient_id, qty in needed.items():
        name, stock = cur.execute("SELECT name, stock_qty FROM ingredients WHERE id = ?", (ingredient_id,)).fetchone()
        if stock < qty:
            missing.append(name)
    conn.close()
    return sorted(missing)


def deduct_ingredients_for_items(items: List[OrderItem]) -> List[str]:
    """Descuenta inventario por cada producto vendido. Devuelve alertas de stock bajo."""
    conn = _connect()
    cur = conn.cursor()
    warnings: List[str] = []
    for item in items:
        for ingredient_id, qty_required in _recipe(cur, item.product_id):
            needed = qty_required * item.quantity
            cur.execute(
                "UPDATE ingredients SET stock_qty = stock_qty - ? WHERE id = ?",
                (needed, ingredient_id),
            )
            remaining = cur.execute("SELECT name, stock_qty FROM ingredients WHERE id = ?", (ingredient_id,)).fetchone()
            if remaining and remaining[1] <= 0:
                warnings.append(f"{remaining[0]} sin stock")
    conn.commit()
    conn.close()
    return warnings


def restore_ingredients_for_items(items: List[OrderItem]) -> None:
    """Revierte el descuento de inventario (usado por la pila de deshacer)."""
    conn = _connect()
    cur = conn.cursor()
    for item in items:
        for ingredient_id, qty_required in _recipe(cur, item.product_id):
            cur.execute(
                "UPDATE ingredients SET stock_qty = stock_qty + ? WHERE id = ?",
                (qty_required * item.quantity, ingredient_id),
            )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Barrios / grafo
# ---------------------------------------------------------------------------

def get_neighborhood_names(include_restaurant: bool = False) -> List[str]:
    conn = _connect()
    if include_restaurant:
        rows = conn.execute("SELECT name FROM neighborhoods ORDER BY is_restaurant DESC, name").fetchall()
    else:
        rows = conn.execute("SELECT name FROM neighborhoods WHERE is_restaurant = 0 ORDER BY name").fetchall()
    conn.close()
    return [row[0] for row in rows]


def get_graph_edges() -> List[Tuple[str, str, float]]:
    conn = _connect()
    rows = conn.execute(
        """
        SELECT o.name, d.name, e.distance_km
        FROM neighborhood_edges e
        JOIN neighborhoods o ON o.id = e.origin_id
        JOIN neighborhoods d ON d.id = e.destination_id
        """
    ).fetchall()
    conn.close()
    return [(row[0], row[1], row[2]) for row in rows]


# ---------------------------------------------------------------------------
# Pedidos
# ---------------------------------------------------------------------------

def create_order(order: Order) -> int:
    conn = _connect()
    cur = conn.cursor()

    neighborhood_id = None
    if order.neighborhood:
        row = cur.execute("SELECT id FROM neighborhoods WHERE name = ?", (order.neighborhood,)).fetchone()
        neighborhood_id = row[0] if row else None

    cur.execute(
        """
        INSERT INTO orders (client, channel, neighborhood_id, status, served_by, distance_km, eta_minutes, route, created_at,
                            para_llevar, notas, pay_key, sede, lat, lng, direccion, recoger_a)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            order.client,
            order.channel,
            neighborhood_id,
            order.status,
            order.served_by,
            order.distance_km,
            order.eta_minutes,
            json.dumps(order.route) if order.route else None,
            order.created_at,
            int(order.para_llevar),
            order.notas,
            order.pay_key,
            order.sede,
            order.lat,
            order.lng,
            order.direccion,
            order.recoger_a,
        ),
    )
    order_id = cur.lastrowid

    for item in order.items:
        cur.execute(
            "INSERT INTO order_items (order_id, product_id, quantity, unit_price) VALUES (?, ?, ?, ?)",
            (order_id, item.product_id, item.quantity, item.unit_price),
        )

    conn.commit()
    conn.close()
    return order_id


def delete_order(order_id: int) -> None:
    conn = _connect()
    conn.execute("DELETE FROM order_items WHERE order_id = ?", (order_id,))
    conn.execute("DELETE FROM orders WHERE order_id = ?", (order_id,))
    conn.commit()
    conn.close()


def mark_order_paid(order_id: int, id_txn: str) -> bool:
    """Registra el pago. False si el pedido ya estaba pagado o esa transacción ya pagó otro pedido."""
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO order_payments (order_id, id_txn, paid_at) VALUES (?, ?, ?)",
            (order_id, id_txn, datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def update_order_status(order_id: int, status: str) -> None:
    conn = _connect()
    conn.execute("UPDATE orders SET status = ? WHERE order_id = ?", (status, order_id))
    conn.commit()
    conn.close()


def _row_to_order(conn: sqlite3.Connection, row) -> Order:
    (order_id, client, channel, neighborhood_name, status, served_by,
     distance_km, eta_minutes, route_json, created_at, para_llevar, notas, pay_key, paid_txn,
     sede, lat, lng, direccion, recoger_a) = row
    items_rows = conn.execute(
        """
        SELECT oi.product_id, p.name, oi.quantity, oi.unit_price
        FROM order_items oi
        JOIN products p ON p.id = oi.product_id
        WHERE oi.order_id = ?
        """,
        (order_id,),
    ).fetchall()
    items = [OrderItem(product_id=r[0], product_name=r[1], quantity=r[2], unit_price=r[3]) for r in items_rows]
    return Order(
        order_id=order_id,
        client=client,
        channel=channel,
        items=items,
        status=status,
        neighborhood=neighborhood_name,
        served_by=served_by,
        distance_km=distance_km,
        eta_minutes=eta_minutes,
        route=json.loads(route_json) if route_json else None,
        created_at=created_at,
        para_llevar=bool(para_llevar),
        notas=notas,
        pay_key=pay_key,
        paid_txn=paid_txn,
        sede=sede,
        lat=lat,
        lng=lng,
        direccion=direccion,
        recoger_a=recoger_a,
    )


_ORDER_SELECT = """
    SELECT o.order_id, o.client, o.channel, n.name, o.status, o.served_by,
           o.distance_km, o.eta_minutes, o.route, o.created_at, o.para_llevar, o.notas, o.pay_key, pay.id_txn,
           o.sede, o.lat, o.lng, o.direccion, o.recoger_a
    FROM orders o
    LEFT JOIN neighborhoods n ON n.id = o.neighborhood_id
    LEFT JOIN order_payments pay ON pay.order_id = o.order_id
"""


def get_order(order_id: int) -> Optional[Order]:
    conn = _connect()
    row = conn.execute(_ORDER_SELECT + " WHERE o.order_id = ?", (order_id,)).fetchone()
    order = _row_to_order(conn, row) if row else None
    conn.close()
    return order


def get_pending_orders() -> List[Order]:
    conn = _connect()
    rows = conn.execute(
        _ORDER_SELECT + " WHERE o.status = 'Solicitado' ORDER BY o.created_at"
    ).fetchall()
    orders = [_row_to_order(conn, row) for row in rows]
    conn.close()
    return orders


def get_orders_awaiting_payment() -> List[Order]:
    """Pedidos de clientes que todavía no se pagan (no están en la cola de cocina)."""
    conn = _connect()
    rows = conn.execute(_ORDER_SELECT + " WHERE o.status = 'Pendiente de pago' ORDER BY o.created_at").fetchall()
    orders = [_row_to_order(conn, row) for row in rows]
    conn.close()
    return orders


def get_orders_by_status(status: str, channel: str, since: str, limit: int) -> List[Order]:
    """Los pedidos más recientes con ese estado y canal creados desde `since` (ISO), para la pantalla de turnos."""
    conn = _connect()
    rows = conn.execute(
        _ORDER_SELECT + " WHERE o.status = ? AND o.channel = ? AND o.created_at >= ? ORDER BY o.order_id DESC LIMIT ?",
        (status, channel, since, limit),
    ).fetchall()
    orders = [_row_to_order(conn, row) for row in rows]
    conn.close()
    return orders


def get_client_history(client: str) -> List[Order]:
    conn = _connect()
    rows = conn.execute(
        _ORDER_SELECT + " WHERE o.client = ? ORDER BY o.created_at", (client,)
    ).fetchall()
    orders = [_row_to_order(conn, row) for row in rows]
    conn.close()
    return orders


# ---------------------------------------------------------------------------
# Analítica: ranking, canales, series diarias
# ---------------------------------------------------------------------------

def top_products(limit: int = 5) -> List[Tuple[str, int]]:
    conn = _connect()
    rows = conn.execute(
        """
        SELECT p.name, SUM(oi.quantity) AS total_qty
        FROM order_items oi
        JOIN products p ON p.id = oi.product_id
        GROUP BY p.name
        ORDER BY total_qty DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    conn.close()
    return [(row[0], row[1]) for row in rows]


def top_products_by_neighborhood(limit_per_neighborhood: int = 1) -> Dict[str, List[Tuple[str, int]]]:
    """Producto más pedido por barrio: relación barrio <-> producto vía pedidos."""
    conn = _connect()
    rows = conn.execute(
        """
        SELECT n.name, p.name, SUM(oi.quantity) AS total_qty
        FROM orders o
        JOIN neighborhoods n ON n.id = o.neighborhood_id
        JOIN order_items oi ON oi.order_id = o.order_id
        JOIN products p ON p.id = oi.product_id
        WHERE o.channel = 'domicilio'
        GROUP BY n.name, p.name
        ORDER BY n.name, total_qty DESC
        """
    ).fetchall()
    conn.close()

    result: Dict[str, List[Tuple[str, int]]] = {}
    for neighborhood_name, product_name, total_qty in rows:
        bucket = result.setdefault(neighborhood_name, [])
        if len(bucket) < limit_per_neighborhood:
            bucket.append((product_name, total_qty))
    return result


def channel_summary() -> Dict[str, Dict[str, float]]:
    conn = _connect()
    rows = conn.execute(
        """
        SELECT o.channel, COUNT(DISTINCT o.order_id) AS orders_count,
               COALESCE(SUM(oi.quantity * oi.unit_price), 0) AS revenue
        FROM orders o
        LEFT JOIN order_items oi ON oi.order_id = o.order_id
        GROUP BY o.channel
        """
    ).fetchall()
    conn.close()
    return {row[0]: {"orders": row[1], "revenue": row[2]} for row in rows}


def daily_totals(channel: Optional[str] = None) -> List[float]:
    """Unidades vendidas cada día, desde el primer pedido hasta hoy (para la proyección de ventas).
    Los días sin pedidos cuentan como 0: si se saltaran, la recta trataría días separados como seguidos."""
    conn = _connect()
    query = """
        SELECT substr(o.created_at, 1, 10) AS day, SUM(oi.quantity) AS units
        FROM orders o
        JOIN order_items oi ON oi.order_id = o.order_id
    """
    params: Tuple = ()
    if channel:
        query += " WHERE o.channel = ?"
        params = (channel,)
    query += " GROUP BY day ORDER BY day"
    rows = conn.execute(query, params).fetchall()
    conn.close()
    if not rows:
        return []
    por_dia = dict(rows)
    dia, fin = date.fromisoformat(rows[0][0]), max(date.today(), date.fromisoformat(rows[-1][0]))
    serie = []
    while dia <= fin:
        serie.append(por_dia.get(dia.isoformat(), 0))
        dia += timedelta(days=1)
    return serie


# ---------------------------------------------------------------------------
# API REST de productos (GET / POST / PUT / PATCH / DELETE)
# ---------------------------------------------------------------------------

def create_product(name: str, category: str, price: float, publico: bool = False) -> Product:
    conn = _connect()
    cur = conn.execute("INSERT INTO products (name, category, price, publico) VALUES (?, ?, ?, ?)", (name, category, price, int(publico)))
    conn.commit()
    product_id = cur.lastrowid
    conn.close()
    return Product(product_id, name, category, price, publico)


def update_product(product_id: int, name: str, category: str, price: float, publico: bool = False) -> Optional[Product]:
    conn = _connect()
    cur = conn.execute("UPDATE products SET name = ?, category = ?, price = ?, publico = ? WHERE id = ?",
                       (name, category, price, int(publico), product_id))
    conn.commit()
    conn.close()
    return Product(product_id, name, category, price, publico) if cur.rowcount else None


def product_usage(product_id: int) -> Tuple[int, int]:
    """(pedidos en los que aparece, unidades vendidas). Un producto con historial no se puede borrar."""
    conn = _connect()
    row = conn.execute(
        "SELECT COUNT(DISTINCT order_id), COALESCE(SUM(quantity), 0) FROM order_items WHERE product_id = ?", (product_id,)
    ).fetchone()
    conn.close()
    return row[0], row[1]


def delete_product(product_id: int) -> None:
    conn = _connect()
    conn.execute("DELETE FROM product_ingredients WHERE product_id = ?", (product_id,))
    conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
    conn.commit()
    conn.close()


def get_all_orders() -> List[Order]:
    """Todos los pedidos (para el reporte de calidad y la analítica)."""
    conn = _connect()
    rows = conn.execute(_ORDER_SELECT + " ORDER BY o.order_id").fetchall()
    orders = [_row_to_order(conn, row) for row in rows]
    conn.close()
    return orders


# ---------------------------------------------------------------------------
# Categorías y usuarios (CRUD)
# ---------------------------------------------------------------------------
# Desde aquí las conexiones van con closing(): se cierran aunque falle un UNIQUE; si quedaran abiertas con la
# transacción a medias, la base quedaría bloqueada para las siguientes escrituras.

def get_categories() -> List[Tuple[int, str, Optional[str], int]]:
    """(id, nombre, descripción, cuántos productos la usan)."""
    with closing(_connect()) as conn:
        rows = conn.execute(
            """SELECT c.id, c.name, c.description, COUNT(p.id) FROM categories c
               LEFT JOIN products p ON p.category = c.name GROUP BY c.id ORDER BY c.name"""
        ).fetchall()
        return rows


def create_category(name: str, description: Optional[str]) -> int:
    with closing(_connect()) as conn:
        cur = conn.execute("INSERT INTO categories (name, description) VALUES (?, ?)", (name, description))
        conn.commit()
        return cur.lastrowid


def update_category(category_id: int, name: str, description: Optional[str]) -> None:
    """Renombrar también actualiza los productos que la usan, para no dejar categorías huérfanas."""
    with closing(_connect()) as conn:
        (old,) = conn.execute("SELECT name FROM categories WHERE id = ?", (category_id,)).fetchone()
        conn.execute("UPDATE categories SET name = ?, description = ? WHERE id = ?", (name, description, category_id))
        conn.execute("UPDATE products SET category = ? WHERE category = ?", (name, old))
        conn.commit()


def delete_category(category_id: int) -> None:
    with closing(_connect()) as conn:
        conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))
        conn.commit()


USER_FIELDS = "id, name, email, role, active, created_at"


def get_users() -> List[tuple]:
    with closing(_connect()) as conn:
        rows = conn.execute(f"SELECT {USER_FIELDS} FROM users ORDER BY id").fetchall()
        return rows


def get_user(user_id: int) -> Optional[tuple]:
    with closing(_connect()) as conn:
        row = conn.execute(f"SELECT {USER_FIELDS} FROM users WHERE id = ?", (user_id,)).fetchone()
        return row


def create_user(name: str, email: str, role: str, active: bool) -> int:
    with closing(_connect()) as conn:
        cur = conn.execute(
            "INSERT INTO users (name, email, role, active, created_at) VALUES (?, ?, ?, ?, ?)",
            (name, email, role, int(active), datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()
        return cur.lastrowid


def update_user(user_id: int, name: str, email: str, role: str, active: bool) -> None:
    with closing(_connect()) as conn:
        conn.execute("UPDATE users SET name = ?, email = ?, role = ?, active = ? WHERE id = ?", (name, email, role, int(active), user_id))
        conn.execute("DELETE FROM sesiones WHERE user_id = ?", (user_id,))  # con otro rol o inactivo, vuelve a entrar
        conn.commit()


def delete_user(user_id: int) -> None:
    with closing(_connect()) as conn:
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        conn.commit()


# ---------------------------------------------------------------------------
# Facturas y pagos (filas encadenadas: solo INSERT; el hash lo calcula facturacion.py)
# ---------------------------------------------------------------------------

INVOICE_FIELDS = ("number", "kind", "order_id", "refers_to", "subtotal", "discount_pct", "discount", "tax", "total",
                  "reason", "issued_by", "created_at", "prev_hash", "hash")
PAYMENT_FIELDS = ("kind", "order_id", "invoice_number", "method", "amount", "id_txn", "receipt_name", "receipt_sha256",
                  "created_at", "prev_hash", "hash")


def _chain(table: str, fields: Tuple[str, ...]) -> List[dict]:
    with closing(_connect()) as conn:
        rows = conn.execute(f"SELECT id, {', '.join(fields)} FROM {table} ORDER BY id").fetchall()
        return [dict(zip(("id",) + fields, row)) for row in rows]


def get_invoices() -> List[dict]:
    return _chain("invoices", INVOICE_FIELDS)


def get_payments() -> List[dict]:
    return _chain("payments", PAYMENT_FIELDS)


def last_hash(table: str) -> Optional[str]:
    with closing(_connect()) as conn:
        row = conn.execute(f"SELECT hash FROM {table} ORDER BY id DESC LIMIT 1").fetchone()
        return row[0] if row else None


def count_invoices(kind: str) -> int:
    with closing(_connect()) as conn:
        (n,) = conn.execute("SELECT COUNT(*) FROM invoices WHERE kind = ?", (kind,)).fetchone()
        return n


def insert_chained(table: str, row: dict) -> None:
    """Agrega una fila al final de la cadena (`row` ya trae prev_hash y hash)."""
    fields = INVOICE_FIELDS if table == "invoices" else PAYMENT_FIELDS
    with closing(_connect()) as conn:
        conn.execute(f"INSERT INTO {table} ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
                     tuple(row[f] for f in fields))
        conn.commit()


# ---------------------------------------------------------------------------
# Acceso del equipo: contraseñas (cifradas en api/auth.py) y sesiones
# ---------------------------------------------------------------------------

def user_for_login(email: str) -> Optional[tuple]:
    """(id, nombre, email, rol, activo, password_hash) del usuario con ese correo, sin importar mayúsculas."""
    with closing(_connect()) as conn:
        return conn.execute("SELECT id, name, email, role, active, password_hash FROM users WHERE lower(email) = lower(?)",
                            (email,)).fetchone()


def set_password(user_id: int, password_hash: str) -> None:
    with closing(_connect()) as conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user_id))
        conn.execute("DELETE FROM sesiones WHERE user_id = ?", (user_id,))  # cambiar la contraseña cierra las sesiones abiertas
        conn.commit()


def create_session(token_hash: str, user_id: int, expira: str) -> None:
    with closing(_connect()) as conn:
        conn.execute("DELETE FROM sesiones WHERE expira < ?", (datetime.now().isoformat(timespec="seconds"),))
        conn.execute("INSERT INTO sesiones (token_hash, user_id, expira) VALUES (?, ?, ?)", (token_hash, user_id, expira))
        conn.commit()


def session_user(token_hash: str) -> Optional[tuple]:
    """(id, nombre, email, rol) si la sesión existe, no venció y el usuario sigue activo."""
    with closing(_connect()) as conn:
        return conn.execute(
            """SELECT u.id, u.name, u.email, u.role FROM sesiones s JOIN users u ON u.id = s.user_id
               WHERE s.token_hash = ? AND s.expira > ? AND u.active = 1""",
            (token_hash, datetime.now().isoformat(timespec="seconds")),
        ).fetchone()


def delete_session(token_hash: str) -> None:
    with closing(_connect()) as conn:
        conn.execute("DELETE FROM sesiones WHERE token_hash = ?", (token_hash,))
        conn.commit()
