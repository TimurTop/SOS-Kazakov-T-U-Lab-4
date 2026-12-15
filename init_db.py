import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).with_name("game_store.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    username TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'customer'
        CHECK (role IN ('customer', 'admin')),
    blocked INTEGER NOT NULL DEFAULT 0
        CHECK (blocked IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT,
    parent_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS games (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL UNIQUE
        CHECK (length(sku) BETWEEN 3 AND 32 AND sku NOT GLOB '*[^A-Z0-9-]*'),
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    description TEXT,
    price REAL NOT NULL CHECK (price >= 0),
    currency TEXT NOT NULL DEFAULT 'RUB'
        CHECK (currency IN ('RUB', 'USD', 'EUR')),
    category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE RESTRICT,
    developer TEXT,
    publisher TEXT,
    image_url TEXT,
    status TEXT NOT NULL DEFAULT 'available'
        CHECK (status IN ('available', 'discontinued')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_games_category ON games(category_id);
CREATE INDEX IF NOT EXISTS idx_games_status ON games(status);

CREATE TABLE IF NOT EXISTS images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    url TEXT NOT NULL,
    is_primary INTEGER NOT NULL DEFAULT 0
        CHECK (is_primary IN (0, 1)),
    uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_images_game ON images(game_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_images_primary
    ON images(game_id) WHERE is_primary = 1;

CREATE TABLE IF NOT EXISTS cart_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    game_name_snapshot TEXT NOT NULL,
    price_snapshot REAL NOT NULL CHECK (price_snapshot >= 0),
    image_url_snapshot TEXT,
    added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, game_id)
);

CREATE INDEX IF NOT EXISTS idx_cart_user ON cart_items(user_id);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    total_amount REAL NOT NULL CHECK (total_amount >= 0),
    currency TEXT NOT NULL DEFAULT 'RUB'
        CHECK (currency IN ('RUB', 'USD', 'EUR')),
    payment_method TEXT
        CHECK (payment_method IN ('card', 'online')),
    comment TEXT,
    partially_refunded INTEGER NOT NULL DEFAULT 0
        CHECK (partially_refunded IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'created'
        CHECK (status IN ('created', 'awaiting_payment', 'paid', 'cancelled', 'refunded')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);

CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE RESTRICT,
    game_name_snapshot TEXT NOT NULL,
    price_snapshot REAL NOT NULL CHECK (price_snapshot >= 0)
);

CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items(order_id);
CREATE INDEX IF NOT EXISTS idx_order_items_game ON order_items(game_id);

CREATE TABLE IF NOT EXISTS library_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE RESTRICT,
    purchased_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    refundable INTEGER NOT NULL DEFAULT 1
        CHECK (refundable IN (0, 1)),
    UNIQUE (user_id, game_id)
);

CREATE INDEX IF NOT EXISTS idx_library_user ON library_entries(user_id);
CREATE INDEX IF NOT EXISTS idx_library_game ON library_entries(game_id);

CREATE TABLE IF NOT EXISTS refund_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE RESTRICT,
    customer_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE RESTRICT,
    amount REAL NOT NULL CHECK (amount >= 0),
    currency TEXT NOT NULL DEFAULT 'RUB'
        CHECK (currency IN ('RUB', 'USD', 'EUR')),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected')),
    reason TEXT,
    admin_comment TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    resolved_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_refund_order ON refund_requests(order_id);
CREATE INDEX IF NOT EXISTS idx_refund_customer ON refund_requests(customer_id);
CREATE INDEX IF NOT EXISTS idx_refund_status ON refund_requests(status);

CREATE TABLE IF NOT EXISTS finance_transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL
        CHECK (type IN ('order_payment', 'refund', 'developer_payout')),
    amount REAL NOT NULL CHECK (amount >= 0),
    currency TEXT NOT NULL DEFAULT 'RUB'
        CHECK (currency IN ('RUB', 'USD', 'EUR')),
    order_id INTEGER REFERENCES orders(id) ON DELETE SET NULL,
    refund_id INTEGER REFERENCES refund_requests(id) ON DELETE SET NULL,
    developer TEXT,
    description TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_finance_type ON finance_transactions(type);
CREATE INDEX IF NOT EXISTS idx_finance_order ON finance_transactions(order_id);
CREATE INDEX IF NOT EXISTS idx_finance_refund ON finance_transactions(refund_id);
CREATE INDEX IF NOT EXISTS idx_finance_created ON finance_transactions(created_at);
"""


def init_db(db_path: str | Path = DB_PATH) -> None:
    """Создаёт SQLite-БД и все таблицы, если они ещё не существуют."""
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    init_db()
    print(f"База данных успешно инициализирована: {DB_PATH}")