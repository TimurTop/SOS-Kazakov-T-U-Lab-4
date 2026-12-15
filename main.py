"""REST-сервис «Магазин игр» — лабораторная работа.

Слои:
    1) DB         — соединение sqlite3, PRAGMA foreign_keys.
    2) Entities   — иммутабельные доменные объекты (frozen dataclasses).
    3) Repository — чистые SQL-функции, принимают conn и параметры, без глобального состояния.
    4) Service    — бизнес-логика (проверки, транзакции).
    5) Schemas    — иммутабельные Pydantic-модели (frozen=True).
    6) API        — FastAPI-роутеры; OpenAPI 3.0 генерируется из кода.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sqlite3
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Iterator, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from passlib.context import CryptContext
from pydantic import BaseModel, ConfigDict, Field

from datetime import date, timedelta
from fastapi.responses import Response
import reports as rpt

from init_db import DB_PATH, init_db

# ============================================================
# 1. БАЗА ДАННЫХ
# ============================================================
def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_db() -> Iterator[sqlite3.Connection]:
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ============================================================
# 2. ИММУТАБЕЛЬНЫЕ ДОМЕННЫЕ СУЩНОСТИ
# ============================================================
@dataclass(frozen=True)
class UserEnt:
    id: int; email: str; username: str; password_hash: str
    role: str; blocked: int; created_at: str; updated_at: str


@dataclass(frozen=True)
class CategoryEnt:
    id: int; name: str; description: Optional[str]
    parent_id: Optional[int]; created_at: str


@dataclass(frozen=True)
class GameEnt:
    id: int; sku: str; name: str; description: Optional[str]
    price: float; currency: str; category_id: int
    developer: Optional[str]; publisher: Optional[str]; image_url: Optional[str]
    status: str; created_at: str; updated_at: str


@dataclass(frozen=True)
class CartItemEnt:
    id: int; user_id: int; game_id: int
    game_name_snapshot: str; price_snapshot: float
    image_url_snapshot: Optional[str]; added_at: str


@dataclass(frozen=True)
class OrderEnt:
    id: int; customer_id: int; total_amount: float; currency: str
    payment_method: Optional[str]; comment: Optional[str]
    partially_refunded: int; status: str
    created_at: str; updated_at: str


@dataclass(frozen=True)
class OrderItemEnt:
    id: int; order_id: int; game_id: int
    game_name_snapshot: str; price_snapshot: float


@dataclass(frozen=True)
class LibraryEntryEnt:
    game_id: int; game_name: str; image_url: Optional[str]
    developer: Optional[str]; order_id: int
    purchased_at: str; refundable: int


@dataclass(frozen=True)
class RefundEnt:
    id: int; order_id: int; customer_id: int; game_id: int
    amount: float; currency: str; status: str
    reason: Optional[str]; admin_comment: Optional[str]
    created_at: str; resolved_at: Optional[str]


def _row_to(dc, row: sqlite3.Row):
    return dc(**{k: row[k] for k in dc.__dataclass_fields__})


# ============================================================
# 3. РЕПОЗИТОРИЙ (только SQL)
# ============================================================
# --- Users ---
def repo_get_user(conn, uid: int) -> Optional[UserEnt]:
    r = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return _row_to(UserEnt, r) if r else None


def repo_get_user_by_email(conn, email: str) -> Optional[UserEnt]:
    r = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    return _row_to(UserEnt, r) if r else None


def repo_insert_user(conn, email: str, username: str, password_hash: str) -> UserEnt:
    cur = conn.execute(
        "INSERT INTO users(email, username, password_hash) VALUES(?,?,?)",
        (email, username, password_hash),
    )
    return repo_get_user(conn, cur.lastrowid)


def repo_update_user(conn, uid: int, **fields) -> UserEnt:
    data = {k: v for k, v in fields.items() if v is not None}
    if data:
        sets = ", ".join(f"{k}=?" for k in data)
        conn.execute(
            f"UPDATE users SET {sets}, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            [*data.values(), uid],
        )
    return repo_get_user(conn, uid)


def repo_delete_user(conn, uid: int) -> None:
    conn.execute("DELETE FROM users WHERE id=?", (uid,))


def repo_list_users(conn, *, role=None, page=1, limit=20):
    w, params = [], []
    if role:
        w.append("role=?"); params.append(role)
    wsql = ("WHERE " + " AND ".join(w)) if w else ""
    total = conn.execute(f"SELECT COUNT(*) FROM users {wsql}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT * FROM users {wsql} ORDER BY id LIMIT ? OFFSET ?",
        [*params, limit, (page - 1) * limit],
    ).fetchall()
    return tuple(_row_to(UserEnt, r) for r in rows), total


# --- Categories ---
def repo_get_category(conn, cid: int) -> Optional[CategoryEnt]:
    r = conn.execute("SELECT * FROM categories WHERE id=?", (cid,)).fetchone()
    return _row_to(CategoryEnt, r) if r else None


def repo_list_categories(conn, *, parent_id=None, only_roots=False) -> tuple[CategoryEnt, ...]:
    if only_roots:
        rows = conn.execute("SELECT * FROM categories WHERE parent_id IS NULL ORDER BY id").fetchall()
    elif parent_id is not None:
        rows = conn.execute("SELECT * FROM categories WHERE parent_id=? ORDER BY id", (parent_id,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM categories ORDER BY id").fetchall()
    return tuple(_row_to(CategoryEnt, r) for r in rows)


def repo_insert_category(conn, name: str, description: Optional[str], parent_id: Optional[int]) -> CategoryEnt:
    cur = conn.execute(
        "INSERT INTO categories(name, description, parent_id) VALUES(?,?,?)",
        (name, description, parent_id),
    )
    return repo_get_category(conn, cur.lastrowid)


def repo_update_category(conn, cid, name, description, parent_id) -> CategoryEnt:
    conn.execute(
        "UPDATE categories SET name=?, description=?, parent_id=? WHERE id=?",
        (name, description, parent_id, cid),
    )
    return repo_get_category(conn, cid)


def repo_delete_category(conn, cid: int) -> None:
    conn.execute("DELETE FROM categories WHERE id=?", (cid,))


def repo_count_games_in_category(conn, cid: int) -> int:
    return conn.execute("SELECT COUNT(*) FROM games WHERE category_id=?", (cid,)).fetchone()[0]


# --- Games ---
_SORT_COLUMNS = {
    "price": "price", "createdAt": "created_at", "name": "name",
    "developer": "developer", "publisher": "publisher",
}


def repo_list_games(conn, *, category_id=None, search=None, min_price=None, max_price=None,
                    developer=None, status_=None, sort="createdAt", order="asc",
                    page=1, limit=20):
    where, params = [], []
    if category_id is not None:
        where.append("category_id=?"); params.append(category_id)
    if search:
        where.append("name LIKE ?"); params.append(f"%{search}%")
    if min_price is not None:
        where.append("price>=?"); params.append(min_price)
    if max_price is not None:
        where.append("price<=?"); params.append(max_price)
    if developer:
        where.append("developer=?"); params.append(developer)
    if status_:
        where.append("status=?"); params.append(status_)
    wsql = ("WHERE " + " AND ".join(where)) if where else ""
    sort_col = _SORT_COLUMNS.get(sort, "created_at")
    direction = "ASC" if order.lower() == "asc" else "DESC"
    total = conn.execute(f"SELECT COUNT(*) FROM games {wsql}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT * FROM games {wsql} ORDER BY {sort_col} {direction} LIMIT ? OFFSET ?",
        [*params, limit, (page - 1) * limit],
    ).fetchall()
    return tuple(_row_to(GameEnt, r) for r in rows), total


def repo_get_game(conn, gid: int) -> Optional[GameEnt]:
    r = conn.execute("SELECT * FROM games WHERE id=?", (gid,)).fetchone()
    return _row_to(GameEnt, r) if r else None


def repo_get_game_by_sku(conn, sku: str) -> Optional[GameEnt]:
    r = conn.execute("SELECT * FROM games WHERE sku=?", (sku,)).fetchone()
    return _row_to(GameEnt, r) if r else None


def repo_insert_game(conn, data: dict) -> GameEnt:
    cols = ",".join(data.keys())
    ph = ",".join("?" for _ in data)
    cur = conn.execute(f"INSERT INTO games({cols}) VALUES({ph})", list(data.values()))
    return repo_get_game(conn, cur.lastrowid)


def repo_update_game(conn, gid: int, data: dict) -> GameEnt:
    if data:
        sets = ", ".join(f"{k}=?" for k in data)
        conn.execute(
            f"UPDATE games SET {sets}, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            [*data.values(), gid],
        )
    return repo_get_game(conn, gid)


def repo_soft_delete_game(conn, gid: int) -> None:
    conn.execute(
        "UPDATE games SET status='discontinued', updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (gid,),
    )


# --- Cart ---
def repo_get_cart(conn, uid: int) -> tuple[CartItemEnt, ...]:
    rows = conn.execute("SELECT * FROM cart_items WHERE user_id=? ORDER BY added_at", (uid,)).fetchall()
    return tuple(_row_to(CartItemEnt, r) for r in rows)


def repo_get_cart_item(conn, uid, gid) -> Optional[CartItemEnt]:
    r = conn.execute(
        "SELECT * FROM cart_items WHERE user_id=? AND game_id=?", (uid, gid)
    ).fetchone()
    return _row_to(CartItemEnt, r) if r else None


def repo_insert_cart_item(conn, uid, gid, name, price, image):
    conn.execute(
        "INSERT INTO cart_items(user_id, game_id, game_name_snapshot, price_snapshot, image_url_snapshot)"
        " VALUES(?,?,?,?,?)",
        (uid, gid, name, price, image),
    )


def repo_delete_cart_item(conn, uid, gid) -> None:
    conn.execute("DELETE FROM cart_items WHERE user_id=? AND game_id=?", (uid, gid))


def repo_clear_cart(conn, uid) -> None:
    conn.execute("DELETE FROM cart_items WHERE user_id=?", (uid,))


# --- Orders ---
def repo_get_order(conn, oid: int) -> Optional[OrderEnt]:
    r = conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    return _row_to(OrderEnt, r) if r else None


def repo_insert_order(conn, uid, total, currency, payment_method, comment, status_="paid") -> OrderEnt:
    cur = conn.execute(
        "INSERT INTO orders(customer_id, total_amount, currency, payment_method, comment, status)"
        " VALUES(?,?,?,?,?,?)",
        (uid, total, currency, payment_method, comment, status_),
    )
    return repo_get_order(conn, cur.lastrowid)


def repo_list_orders(conn, *, customer_id=None, status_=None, page=1, limit=20):
    where, params = [], []
    if customer_id is not None:
        where.append("customer_id=?"); params.append(customer_id)
    if status_:
        where.append("status=?"); params.append(status_)
    wsql = ("WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT COUNT(*) FROM orders {wsql}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT * FROM orders {wsql} ORDER BY id DESC LIMIT ? OFFSET ?",
        [*params, limit, (page - 1) * limit],
    ).fetchall()
    return tuple(_row_to(OrderEnt, r) for r in rows), total


def repo_cancel_order(conn, oid: int) -> None:
    conn.execute(
        "UPDATE orders SET status='cancelled', updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (oid,),
    )


def repo_get_order_items(conn, oid: int) -> tuple[OrderItemEnt, ...]:
    rows = conn.execute("SELECT * FROM order_items WHERE order_id=?", (oid,)).fetchall()
    return tuple(_row_to(OrderItemEnt, r) for r in rows)


def repo_insert_order_item(conn, oid, gid, name, price):
    conn.execute(
        "INSERT INTO order_items(order_id, game_id, game_name_snapshot, price_snapshot)"
        " VALUES(?,?,?,?)",
        (oid, gid, name, price),
    )


# --- Library ---
def repo_insert_library(conn, uid, gid, oid) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO library_entries(user_id, game_id, order_id) VALUES(?,?,?)",
        (uid, gid, oid),
    )


def repo_user_owns_game(conn, uid, gid) -> bool:
    return conn.execute(
        "SELECT 1 FROM library_entries WHERE user_id=? AND game_id=?", (uid, gid)
    ).fetchone() is not None


def repo_list_library(conn, uid, *, search=None, page=1, limit=20):
    where = "WHERE le.user_id=?"
    params: list = [uid]
    if search:
        where += " AND g.name LIKE ?"; params.append(f"%{search}%")
    total = conn.execute(
        f"SELECT COUNT(*) FROM library_entries le JOIN games g ON g.id=le.game_id {where}",
        params,
    ).fetchone()[0]
    rows = conn.execute(
        f"""SELECT le.game_id, g.name AS game_name, g.image_url, g.developer,
                   le.order_id, le.purchased_at, le.refundable
            FROM library_entries le JOIN games g ON g.id=le.game_id
            {where} ORDER BY le.purchased_at DESC LIMIT ? OFFSET ?""",
        [*params, limit, (page - 1) * limit],
    ).fetchall()
    return tuple(_row_to(LibraryEntryEnt, r) for r in rows), total


def repo_delete_library_entry(conn, uid, gid) -> None:
    conn.execute("DELETE FROM library_entries WHERE user_id=? AND game_id=?", (uid, gid))


# --- Refunds ---
def repo_get_refund(conn, rid: int) -> Optional[RefundEnt]:
    r = conn.execute("SELECT * FROM refund_requests WHERE id=?", (rid,)).fetchone()
    return _row_to(RefundEnt, r) if r else None


def repo_insert_refund(conn, oid, uid, gid, amount, currency, reason) -> RefundEnt:
    cur = conn.execute(
        "INSERT INTO refund_requests(order_id, customer_id, game_id, amount, currency, reason)"
        " VALUES(?,?,?,?,?,?)",
        (oid, uid, gid, amount, currency, reason),
    )
    return repo_get_refund(conn, cur.lastrowid)


def repo_list_refunds(conn, *, status_=None, order_id=None, customer_id=None, page=1, limit=20):
    where, params = [], []
    if status_:
        where.append("status=?"); params.append(status_)
    if order_id is not None:
        where.append("order_id=?"); params.append(order_id)
    if customer_id is not None:
        where.append("customer_id=?"); params.append(customer_id)
    wsql = ("WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT COUNT(*) FROM refund_requests {wsql}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT * FROM refund_requests {wsql} ORDER BY id DESC LIMIT ? OFFSET ?",
        [*params, limit, (page - 1) * limit],
    ).fetchall()
    return tuple(_row_to(RefundEnt, r) for r in rows), total


def repo_resolve_refund(conn, rid, status_, admin_comment) -> None:
    conn.execute(
        "UPDATE refund_requests SET status=?, admin_comment=?, resolved_at=CURRENT_TIMESTAMP WHERE id=?",
        (status_, admin_comment, rid),
    )


def repo_mark_order_partially_refunded(conn, oid) -> None:
    conn.execute(
        "UPDATE orders SET partially_refunded=1, updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (oid,),
    )


def repo_set_order_status(conn, oid, status_) -> None:
    conn.execute(
        "UPDATE orders SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (status_, oid),
    )


def repo_insert_finance(conn, type_, amount, currency, *, order_id=None, refund_id=None,
                        developer=None, description=None) -> None:
    conn.execute(
        "INSERT INTO finance_transactions(type, amount, currency, order_id, refund_id, developer, description)"
        " VALUES(?,?,?,?,?,?,?)",
        (type_, amount, currency, order_id, refund_id, developer, description),
    )


def repo_stats(conn, from_date=None, to_date=None) -> dict:
    where, params = [], []
    if from_date:
        where.append("created_at>=?"); params.append(from_date)
    if to_date:
        where.append("created_at<=?"); params.append(f"{to_date} 23:59:59")
    wsql = ("WHERE " + " AND ".join(where)) if where else ""
    total_orders = conn.execute(f"SELECT COUNT(*) FROM orders {wsql}", params).fetchone()[0]
    total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    total_games = conn.execute("SELECT COUNT(*) FROM games").fetchone()[0]
    by_status_rows = conn.execute(
        f"SELECT status, COUNT(*) AS c FROM orders {wsql} GROUP BY status", params
    ).fetchall()
    top_rows = conn.execute(
        """SELECT oi.game_id, oi.game_name_snapshot AS name, COUNT(*) AS sold
           FROM order_items oi JOIN orders o ON o.id=oi.order_id
           WHERE o.status IN ('paid','refunded')
           GROUP BY oi.game_id ORDER BY sold DESC LIMIT 5"""
    ).fetchall()
    return {
        "totalOrders": total_orders,
        "totalUsers": total_users,
        "totalGames": total_games,
        "ordersByStatus": {r["status"]: r["c"] for r in by_status_rows},
        "topGames": tuple({"gameId": r["game_id"], "name": r["name"], "sold": r["sold"]} for r in top_rows),
    }


# ============================================================
# 4. СЕРВИСНЫЙ СЛОЙ (бизнес-логика)
# ============================================================
_pwd = CryptContext(schemes=["bcrypt"], deprecated="auto")
_SECRET = "lab-dev-secret-do-not-use-in-prod"


def hash_password(p: str) -> str: return _pwd.hash(p)
def verify_password(p: str, h: str) -> bool: return _pwd.verify(p, h)


def _b64e(b: bytes) -> str: return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _b64d(s: str) -> bytes: return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_token(payload: dict, ttl: int = 3600) -> str:
    body = _b64e(json.dumps({**payload, "exp": int(time.time()) + ttl}).encode())
    sig = hmac.new(_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def decode_token(token: str) -> dict:
    try:
        body, sig = token.rsplit(".", 1)
        expected = hmac.new(_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            raise ValueError("bad signature")
        payload = json.loads(_b64d(body))
        if payload.get("exp", 0) < time.time():
            raise ValueError("expired")
        return payload
    except Exception:
        raise HTTPException(401, "Invalid token")


def svc_register(conn, email, username, password) -> UserEnt:
    if repo_get_user_by_email(conn, email):
        raise HTTPException(409, "Email уже занят")
    return repo_insert_user(conn, email, username, hash_password(password))


def svc_login(conn, email, password) -> UserEnt:
    u = repo_get_user_by_email(conn, email)
    if not u or not verify_password(password, u.password_hash):
        raise HTTPException(401, "Неверный email или пароль")
    if u.blocked:
        raise HTTPException(403, "Пользователь заблокирован")
    return u


def svc_checkout(conn, uid, payment_method, comment) -> OrderEnt:
    items = repo_get_cart(conn, uid)
    if not items:
        raise HTTPException(409, "Корзина пуста")
    for it in items:
        if repo_user_owns_game(conn, uid, it.game_id):
            raise HTTPException(409, f"Игра {it.game_id} уже в библиотеке")
    total = round(sum(i.price_snapshot for i in items), 2)
    order = repo_insert_order(conn, uid, total, "RUB", payment_method, comment)
    for it in items:
        repo_insert_order_item(conn, order.id, it.game_id, it.game_name_snapshot, it.price_snapshot)
        repo_insert_library(conn, uid, it.game_id, order.id)
    repo_insert_finance(conn, "order_payment", total, "RUB", order_id=order.id,
                        description="Checkout")
    repo_clear_cart(conn, uid)
    return order


def svc_add_to_cart(conn, uid, gid) -> None:
    game = repo_get_game(conn, gid)
    if not game:
        raise HTTPException(404, "Игра не найдена")
    if game.status != "available":
        raise HTTPException(409, "Игра недоступна для покупки")
    if repo_user_owns_game(conn, uid, gid):
        raise HTTPException(409, "Игра уже в библиотеке")
    if repo_get_cart_item(conn, uid, gid):
        return  # идемпотентно
    repo_insert_cart_item(conn, uid, gid, game.name, game.price, game.image_url)


def svc_cancel_order(conn, uid, oid, is_admin: bool) -> OrderEnt:
    order = repo_get_order(conn, oid)
    if not order:
        raise HTTPException(404, "Заказ не найден")
    if not is_admin and order.customer_id != uid:
        raise HTTPException(403, "Нет доступа к заказу")
    if order.status in ("cancelled", "refunded"):
        raise HTTPException(409, "Заказ уже нельзя отменить")
    repo_cancel_order(conn, oid)
    return repo_get_order(conn, oid)


def svc_request_refund(conn, uid, oid, gid, reason) -> RefundEnt:
    order = repo_get_order(conn, oid)
    if not order or order.customer_id != uid:
        raise HTTPException(404, "Заказ не найден")
    if order.status not in ("paid",):
        raise HTTPException(409, "Возврат возможен только для оплаченных заказов")
    if not repo_user_owns_game(conn, uid, gid):
        raise HTTPException(409, "Игра не найдена в библиотеке")
    items = repo_get_order_items(conn, oid)
    item = next((i for i in items if i.game_id == gid), None)
    if item is None:
        raise HTTPException(404, "Игра не входит в заказ")
    return repo_insert_refund(conn, oid, uid, gid, item.price_snapshot, order.currency, reason)


def svc_resolve_refund(conn, rid, new_status, admin_comment) -> RefundEnt:
    r = repo_get_refund(conn, rid)
    if not r:
        raise HTTPException(404, "Заявка не найдена")
    if r.status != "pending":
        raise HTTPException(409, "Заявка уже рассмотрена")
    repo_resolve_refund(conn, rid, new_status, admin_comment)
    if new_status == "approved":
        repo_delete_library_entry(conn, r.customer_id, r.game_id)
        repo_mark_order_partially_refunded(conn, r.order_id)
        repo_insert_finance(conn, "refund", r.amount, r.currency,
                            order_id=r.order_id, refund_id=rid, description="Refund approved")
        remaining = len(repo_get_order_items(conn, r.order_id))
        refunded = sum(
            1 for x in repo_list_refunds(conn, order_id=r.order_id, limit=1000)[0]
            if x.status == "approved"
        )
        if refunded >= remaining:
            repo_set_order_status(conn, r.order_id, "refunded")
    return repo_get_refund(conn, rid)


# ============================================================
# 5. ИММУТАБЕЛЬНЫЕ PYDANTIC-СХЕМЫ
# ============================================================
class UserOut(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: int
    email: str
    username: str
    role: str
    blocked: bool
    createdAt: str
    updatedAt: str


class AuthOut(BaseModel):
    model_config = ConfigDict(frozen=True)
    accessToken: str
    refreshToken: str
    expiresIn: int
    tokenType: str
    user: UserOut


class RegisterIn(BaseModel):
    model_config = ConfigDict(frozen=True)
    email: str
    password: str = Field(min_length=8)
    username: str = Field(min_length=2)


class LoginIn(BaseModel):
    model_config = ConfigDict(frozen=True)
    email: str
    password: str


class TokenIn(BaseModel):
    model_config = ConfigDict(frozen=True)
    refreshToken: str


class UserPatchIn(BaseModel):
    model_config = ConfigDict(frozen=True)
    username: Optional[str] = None


class PasswordIn(BaseModel):
    model_config = ConfigDict(frozen=True)
    oldPassword: str
    newPassword: str = Field(min_length=8)


class CategoryOut(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: int
    name: str
    description: Optional[str] = None
    parentId: Optional[int] = None
    children: tuple["CategoryOut", ...] = ()
    createdAt: str


CategoryOut.model_rebuild()


class CategoryIn(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    description: Optional[str] = None
    parentId: Optional[int] = None


class GameOut(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: int
    sku: str
    name: str
    description: Optional[str] = None
    price: float
    currency: str
    categoryId: int
    developer: Optional[str] = None
    publisher: Optional[str] = None
    imageUrl: Optional[str] = None
    status: str
    createdAt: str
    updatedAt: str


class GameIn(BaseModel):
    model_config = ConfigDict(frozen=True)
    sku: str
    name: str
    description: Optional[str] = None
    price: float = Field(ge=0)
    currency: str = "RUB"
    categoryId: int
    developer: Optional[str] = None
    publisher: Optional[str] = None
    imageUrl: Optional[str] = None
    status: str = "available"


class GamePatchIn(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: Optional[str] = None
    description: Optional[str] = None
    price: Optional[float] = Field(default=None, ge=0)
    currency: Optional[str] = None
    categoryId: Optional[int] = None
    developer: Optional[str] = None
    publisher: Optional[str] = None
    imageUrl: Optional[str] = None
    status: Optional[str] = None


class CartItemOut(BaseModel):
    model_config = ConfigDict(frozen=True)
    gameId: int
    gameName: str
    imageUrl: Optional[str] = None
    price: float


class CartOut(BaseModel):
    model_config = ConfigDict(frozen=True)
    items: tuple[CartItemOut, ...]
    totalAmount: float
    currency: str = "RUB"


class OrderItemOut(BaseModel):
    model_config = ConfigDict(frozen=True)
    gameId: int
    gameName: str
    price: float


class OrderOut(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: int
    customerId: int
    items: tuple[OrderItemOut, ...]
    totalAmount: float
    currency: str
    paymentMethod: Optional[str] = None
    comment: Optional[str] = None
    partiallyRefunded: bool
    status: str
    createdAt: str
    updatedAt: str


class CheckoutIn(BaseModel):
    model_config = ConfigDict(frozen=True)
    paymentMethod: str = "online"
    comment: Optional[str] = None


class LibraryEntryOut(BaseModel):
    model_config = ConfigDict(frozen=True)
    gameId: int
    gameName: str
    imageUrl: Optional[str] = None
    developer: Optional[str] = None
    orderId: int
    purchasedAt: str
    refundable: bool


class RefundIn(BaseModel):
    model_config = ConfigDict(frozen=True)
    gameId: int
    reason: Optional[str] = Field(default=None, max_length=500)


class RefundOut(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: int
    orderId: int
    customerId: int
    gameId: int
    amount: float
    currency: str
    status: str
    reason: Optional[str] = None
    adminComment: Optional[str] = None
    createdAt: str
    resolvedAt: Optional[str] = None


class AdminRefundResolveIn(BaseModel):
    model_config = ConfigDict(frozen=True)
    status: str
    comment: Optional[str] = Field(default=None, max_length=500)


class AdminUserPatchIn(BaseModel):
    model_config = ConfigDict(frozen=True)
    role: Optional[str] = None
    blocked: Optional[bool] = None


class PageOut(BaseModel):
    model_config = ConfigDict(frozen=True)
    page: int
    limit: int
    total: int
    totalPages: int


# ---- мапперы ----
def user_out(u: UserEnt) -> UserOut:
    return UserOut(id=u.id, email=u.email, username=u.username, role=u.role,
                   blocked=bool(u.blocked), createdAt=u.created_at, updatedAt=u.updated_at)


def game_out(g: GameEnt) -> GameOut:
    return GameOut(id=g.id, sku=g.sku, name=g.name, description=g.description,
                   price=g.price, currency=g.currency, categoryId=g.category_id,
                   developer=g.developer, publisher=g.publisher, imageUrl=g.image_url,
                   status=g.status, createdAt=g.created_at, updatedAt=g.updated_at)


def category_out(c: CategoryEnt) -> CategoryOut:
    return CategoryOut(id=c.id, name=c.name, description=c.description,
                       parentId=c.parent_id, createdAt=c.created_at)


def cart_out(items: tuple[CartItemEnt, ...]) -> CartOut:
    out = tuple(CartItemOut(gameId=i.game_id, gameName=i.game_name_snapshot,
                            imageUrl=i.image_url_snapshot, price=i.price_snapshot) for i in items)
    return CartOut(items=out, totalAmount=round(sum(i.price_snapshot for i in items), 2))


def order_out(conn, o: OrderEnt) -> OrderOut:
    items = repo_get_order_items(conn, o.id)
    return OrderOut(
        id=o.id, customerId=o.customer_id,
        items=tuple(OrderItemOut(gameId=i.game_id, gameName=i.game_name_snapshot, price=i.price_snapshot)
                    for i in items),
        totalAmount=o.total_amount, currency=o.currency,
        paymentMethod=o.payment_method, comment=o.comment,
        partiallyRefunded=bool(o.partially_refunded),
        status=o.status, createdAt=o.created_at, updatedAt=o.updated_at,
    )


def library_out(e: LibraryEntryEnt) -> LibraryEntryOut:
    return LibraryEntryOut(gameId=e.game_id, gameName=e.game_name, imageUrl=e.image_url,
                           developer=e.developer, orderId=e.order_id,
                           purchasedAt=e.purchased_at, refundable=bool(e.refundable))


def refund_out(r: RefundEnt) -> RefundOut:
    return RefundOut(id=r.id, orderId=r.order_id, customerId=r.customer_id, gameId=r.game_id,
                     amount=r.amount, currency=r.currency, status=r.status,
                     reason=r.reason, adminComment=r.admin_comment,
                     createdAt=r.created_at, resolvedAt=r.resolved_at)


def page_out(page: int, limit: int, total: int) -> PageOut:
    return PageOut(page=page, limit=limit, total=total,
                   totalPages=(total + limit - 1) // limit if limit else 0)


# ============================================================
# 6. FASTAPI
# ============================================================
@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="API Магазина игр",
    version="1.0.0",
    description="REST API для **Web-приложения Магазин игр**. OpenAPI 3.0 генерируется из кода.",
    lifespan=lifespan,
)

_bearer = HTTPBearer(auto_error=False)


def current_user(cred: Optional[HTTPAuthorizationCredentials] = Security(_bearer),
                 conn: sqlite3.Connection = Depends(get_db)) -> UserEnt:
    if cred is None:
        raise HTTPException(401, "Требуется авторизация")
    payload = decode_token(cred.credentials)
    user = repo_get_user(conn, int(payload.get("sub", 0)))
    if not user:
        raise HTTPException(401, "Пользователь не найден")
    if user.blocked:
        raise HTTPException(403, "Пользователь заблокирован")
    return user


def admin_only(user: UserEnt = Depends(current_user)) -> UserEnt:
    if user.role != "admin":
        raise HTTPException(403, "Недостаточно прав")
    return user


# ---- System ----
@app.get("/v1/health", tags=["System"], summary="Health-check")
def health():
    return {"status": "ok", "timestamp": __import__("datetime").datetime.utcnow().isoformat()}


@app.get("/v1/version", tags=["System"], summary="Версия API")
def version():
    return {"apiVersion": "1.0.0", "buildDate": "2025-01-01"}


# ---- Auth ----
@app.post("/v1/auth/register", response_model=AuthOut, status_code=201, tags=["Auth"])
def register(body: RegisterIn, conn: sqlite3.Connection = Depends(get_db)):
    user = svc_register(conn, body.email, body.username, body.password)
    return AuthOut(accessToken=make_token({"sub": user.id, "role": user.role}),
                   refreshToken=make_token({"sub": user.id, "type": "refresh"}, ttl=7 * 86400),
                   expiresIn=3600, tokenType="Bearer", user=user_out(user))


@app.post("/v1/auth/login", response_model=AuthOut, tags=["Auth"])
def login(body: LoginIn, conn: sqlite3.Connection = Depends(get_db)):
    user = svc_login(conn, body.email, body.password)
    return AuthOut(accessToken=make_token({"sub": user.id, "role": user.role}),
                   refreshToken=make_token({"sub": user.id, "type": "refresh"}, ttl=7 * 86400),
                   expiresIn=3600, tokenType="Bearer", user=user_out(user))


@app.post("/v1/auth/refresh", response_model=AuthOut, tags=["Auth"])
def refresh(body: TokenIn, conn: sqlite3.Connection = Depends(get_db)):
    payload = decode_token(body.refreshToken)
    if payload.get("type") != "refresh":
        raise HTTPException(401, "Не refresh-токен")
    user = repo_get_user(conn, int(payload["sub"]))
    if not user or user.blocked:
        raise HTTPException(401, "Пользователь недоступен")
    return AuthOut(accessToken=make_token({"sub": user.id, "role": user.role}),
                   refreshToken=make_token({"sub": user.id, "type": "refresh"}, ttl=7 * 86400),
                   expiresIn=3600, tokenType="Bearer", user=user_out(user))


@app.post("/v1/auth/logout", status_code=204, tags=["Auth"])
def logout(_: TokenIn):
    # В лабораторной токен-отзыв не реализуется (in-memory storage не хранится)
    return None


# ---- Me ----
@app.get("/v1/users/me", response_model=UserOut, tags=["Users"])
def me(user: UserEnt = Depends(current_user)):
    return user_out(user)


@app.patch("/v1/users/me", response_model=UserOut, tags=["Users"])
def patch_me(body: UserPatchIn, user: UserEnt = Depends(current_user),
             conn: sqlite3.Connection = Depends(get_db)):
    updated = repo_update_user(conn, user.id, username=body.username)
    return user_out(updated)


@app.delete("/v1/users/me", status_code=204, tags=["Users"])
def delete_me(user: UserEnt = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    repo_delete_user(conn, user.id)


@app.put("/v1/users/me/password", status_code=204, tags=["Users"])
def change_password(body: PasswordIn, user: UserEnt = Depends(current_user),
                    conn: sqlite3.Connection = Depends(get_db)):
    if not verify_password(body.oldPassword, user.password_hash):
        raise HTTPException(400, "Старый пароль неверен")
    repo_update_user(conn, user.id, password_hash=hash_password(body.newPassword))


@app.get("/v1/users/me/library", tags=["Users"])
def my_library(page: int = 1, limit: int = 20, search: Optional[str] = None,
               user: UserEnt = Depends(current_user),
               conn: sqlite3.Connection = Depends(get_db)):
    items, total = repo_list_library(conn, user.id, search=search, page=page, limit=limit)
    return {"items": tuple(library_out(e) for e in items),
            "pagination": page_out(page, limit, total)}


@app.get("/v1/users/me/orders", tags=["Orders"])
def my_orders(page: int = 1, limit: int = 20, status: Optional[str] = None,
              user: UserEnt = Depends(current_user),
              conn: sqlite3.Connection = Depends(get_db)):
    items, total = repo_list_orders(conn, customer_id=user.id, status_=status, page=page, limit=limit)
    return {"items": tuple(order_out(conn, o) for o in items),
            "pagination": page_out(page, limit, total)}


# ---- Games ----
@app.get("/v1/games", tags=["Games"])
def list_games(categoryId: Optional[int] = None, search: Optional[str] = None,
               minPrice: Optional[float] = None, maxPrice: Optional[float] = None,
               developer: Optional[str] = None, status: Optional[str] = None,
               sort: str = Query("createdAt", pattern="^(price|createdAt|name|developer|publisher)$"),
               order: str = Query("asc", pattern="^(asc|desc)$"),
               page: int = Query(1, ge=1), limit: int = Query(20, ge=1, le=100),
               conn: sqlite3.Connection = Depends(get_db)):
    items, total = repo_list_games(conn, category_id=categoryId, search=search,
                                   min_price=minPrice, max_price=maxPrice, developer=developer,
                                   status_=status, sort=sort, order=order, page=page, limit=limit)
    return {"items": tuple(game_out(g) for g in items),
            "pagination": page_out(page, limit, total)}


@app.get("/v1/games/{gameId}", response_model=GameOut, tags=["Games"])
def get_game(gameId: int, conn: sqlite3.Connection = Depends(get_db)):
    g = repo_get_game(conn, gameId)
    if not g:
        raise HTTPException(404, "Игра не найдена")
    return game_out(g)


@app.post("/v1/games", response_model=GameOut, status_code=201, tags=["Games"])
def create_game(body: GameIn, _: UserEnt = Depends(admin_only),
                conn: sqlite3.Connection = Depends(get_db)):
    if repo_get_game_by_sku(conn, body.sku):
        raise HTTPException(409, "SKU уже существует")
    if not repo_get_category(conn, body.categoryId):
        raise HTTPException(400, "Категория не найдена")
    g = repo_insert_game(conn, {
        "sku": body.sku, "name": body.name, "description": body.description,
        "price": body.price, "currency": body.currency, "category_id": body.categoryId,
        "developer": body.developer, "publisher": body.publisher,
        "image_url": body.imageUrl, "status": body.status,
    })
    return game_out(g)


@app.put("/v1/games/{gameId}", response_model=GameOut, tags=["Games"])
def update_game(gameId: int, body: GameIn, _: UserEnt = Depends(admin_only),
                conn: sqlite3.Connection = Depends(get_db)):
    if not repo_get_game(conn, gameId):
        raise HTTPException(404, "Игра не найдена")
    g = repo_update_game(conn, gameId, {
        "sku": body.sku, "name": body.name, "description": body.description,
        "price": body.price, "currency": body.currency, "category_id": body.categoryId,
        "developer": body.developer, "publisher": body.publisher,
        "image_url": body.imageUrl, "status": body.status,
    })
    return game_out(g)


@app.patch("/v1/games/{gameId}", response_model=GameOut, tags=["Games"])
def patch_game(gameId: int, body: GamePatchIn, _: UserEnt = Depends(admin_only),
               conn: sqlite3.Connection = Depends(get_db)):
    if not repo_get_game(conn, gameId):
        raise HTTPException(404, "Игра не найдена")
    data = {k: v for k, v in {
        "name": body.name, "description": body.description, "price": body.price,
        "currency": body.currency, "category_id": body.categoryId,
        "developer": body.developer, "publisher": body.publisher,
        "image_url": body.imageUrl, "status": body.status,
    }.items() if v is not None}
    return game_out(repo_update_game(conn, gameId, data))


@app.delete("/v1/games/{gameId}", status_code=204, tags=["Games"])
def delete_game(gameId: int, _: UserEnt = Depends(admin_only),
                conn: sqlite3.Connection = Depends(get_db)):
    if not repo_get_game(conn, gameId):
        raise HTTPException(404, "Игра не найдена")
    repo_soft_delete_game(conn, gameId)


# ---- Categories ----
def _build_tree(cats: tuple[CategoryEnt, ...]) -> tuple[CategoryOut, ...]:
    by_parent: dict[Optional[int], list[CategoryEnt]] = {}
    for c in cats:
        by_parent.setdefault(c.parent_id, []).append(c)

    def make(c: CategoryEnt) -> CategoryOut:
        children = tuple(make(ch) for ch in by_parent.get(c.id, ()))
        return CategoryOut(id=c.id, name=c.name, description=c.description,
                           parentId=c.parent_id, children=children, createdAt=c.created_at)

    return tuple(make(c) for c in by_parent.get(None, ()))


@app.get("/v1/categories", tags=["Categories"])
def list_categories(tree: bool = False, parentId: Optional[int] = None,
                    conn: sqlite3.Connection = Depends(get_db)):
    if tree:
        cats = repo_list_categories(conn)
        return _build_tree(cats)
    cats = repo_list_categories(conn, parent_id=parentId,
                                only_roots=(parentId is None))
    return tuple(category_out(c) for c in cats)


@app.get("/v1/categories/{categoryId}", response_model=CategoryOut, tags=["Categories"])
def get_category(categoryId: int, conn: sqlite3.Connection = Depends(get_db)):
    c = repo_get_category(conn, categoryId)
    if not c:
        raise HTTPException(404, "Категория не найдена")
    return category_out(c)


@app.post("/v1/categories", response_model=CategoryOut, status_code=201, tags=["Categories"])
def create_category(body: CategoryIn, _: UserEnt = Depends(admin_only),
                    conn: sqlite3.Connection = Depends(get_db)):
    if body.parentId is not None and not repo_get_category(conn, body.parentId):
        raise HTTPException(400, "Родительская категория не найдена")
    return category_out(repo_insert_category(conn, body.name, body.description, body.parentId))


@app.put("/v1/categories/{categoryId}", response_model=CategoryOut, tags=["Categories"])
def update_category(categoryId: int, body: CategoryIn, _: UserEnt = Depends(admin_only),
                    conn: sqlite3.Connection = Depends(get_db)):
    if not repo_get_category(conn, categoryId):
        raise HTTPException(404, "Категория не найдена")
    return category_out(repo_update_category(conn, categoryId, body.name,
                                             body.description, body.parentId))


@app.delete("/v1/categories/{categoryId}", status_code=204, tags=["Categories"])
def delete_category(categoryId: int, _: UserEnt = Depends(admin_only),
                    conn: sqlite3.Connection = Depends(get_db)):
    if not repo_get_category(conn, categoryId):
        raise HTTPException(404, "Категория не найдена")
    if repo_count_games_in_category(conn, categoryId) > 0:
        raise HTTPException(409, "В категории есть игры — сначала перенесите их")
    repo_delete_category(conn, categoryId)


# ---- Cart ----
@app.get("/v1/cart", response_model=CartOut, tags=["Cart"])
def get_cart(user: UserEnt = Depends(current_user),
             conn: sqlite3.Connection = Depends(get_db)):
    return cart_out(repo_get_cart(conn, user.id))


@app.put("/v1/cart/items/{gameId}", response_model=CartOut, tags=["Cart"])
def add_cart_item(gameId: int, user: UserEnt = Depends(current_user),
                  conn: sqlite3.Connection = Depends(get_db)):
    svc_add_to_cart(conn, user.id, gameId)
    return cart_out(repo_get_cart(conn, user.id))


@app.delete("/v1/cart/items/{gameId}", status_code=204, tags=["Cart"])
def remove_cart_item(gameId: int, user: UserEnt = Depends(current_user),
                     conn: sqlite3.Connection = Depends(get_db)):
    if not repo_get_cart_item(conn, user.id, gameId):
        raise HTTPException(404, "Игра не в корзине")
    repo_delete_cart_item(conn, user.id, gameId)


@app.post("/v1/cart/checkout", response_model=OrderOut, status_code=201, tags=["Cart", "Orders"])
def checkout(body: CheckoutIn, user: UserEnt = Depends(current_user),
             conn: sqlite3.Connection = Depends(get_db)):
    order = svc_checkout(conn, user.id, body.paymentMethod, body.comment)
    return order_out(conn, order)


# ---- Orders ----
@app.get("/v1/orders/{orderId}", response_model=OrderOut, tags=["Orders"])
def get_order(orderId: int, user: UserEnt = Depends(current_user),
              conn: sqlite3.Connection = Depends(get_db)):
    o = repo_get_order(conn, orderId)
    if not o or (o.customer_id != user.id and user.role != "admin"):
        raise HTTPException(404, "Заказ не найден")
    return order_out(conn, o)


@app.delete("/v1/orders/{orderId}", response_model=OrderOut, tags=["Orders"])
def cancel_order(orderId: int, user: UserEnt = Depends(current_user),
                 conn: sqlite3.Connection = Depends(get_db)):
    o = svc_cancel_order(conn, user.id, orderId, is_admin=(user.role == "admin"))
    return order_out(conn, o)


@app.post("/v1/orders/{orderId}/refund", response_model=RefundOut,
          status_code=201, tags=["Orders"])
def request_refund(orderId: int, body: RefundIn, user: UserEnt = Depends(current_user),
                   conn: sqlite3.Connection = Depends(get_db)):
    r = svc_request_refund(conn, user.id, orderId, body.gameId, body.reason)
    return refund_out(r)


# ---- Admin ----
@app.get("/v1/admin/orders", tags=["Admin"])
def admin_orders(page: int = 1, limit: int = 20, status: Optional[str] = None,
                 customerId: Optional[int] = None, _: UserEnt = Depends(admin_only),
                 conn: sqlite3.Connection = Depends(get_db)):
    items, total = repo_list_orders(conn, customer_id=customerId, status_=status,
                                    page=page, limit=limit)
    return {"items": tuple(order_out(conn, o) for o in items),
            "pagination": page_out(page, limit, total)}


@app.get("/v1/admin/refunds", tags=["Admin"])
def admin_refunds(page: int = 1, limit: int = 20, status: Optional[str] = None,
                  orderId: Optional[int] = None, customerId: Optional[int] = None,
                  _: UserEnt = Depends(admin_only),
                  conn: sqlite3.Connection = Depends(get_db)):
    items, total = repo_list_refunds(conn, status_=status, order_id=orderId,
                                     customer_id=customerId, page=page, limit=limit)
    return {"items": tuple(refund_out(r) for r in items),
            "pagination": page_out(page, limit, total)}


@app.patch("/v1/admin/refunds/{refundId}", response_model=RefundOut, tags=["Admin"])
def admin_resolve_refund(refundId: int, body: AdminRefundResolveIn,
                         _: UserEnt = Depends(admin_only),
                         conn: sqlite3.Connection = Depends(get_db)):
    if body.status not in ("approved", "rejected"):
        raise HTTPException(400, "Некорректный статус")
    return refund_out(svc_resolve_refund(conn, refundId, body.status, body.comment))


@app.get("/v1/admin/users", tags=["Admin"])
def admin_users(page: int = 1, limit: int = 20, role: Optional[str] = None,
                _: UserEnt = Depends(admin_only),
                conn: sqlite3.Connection = Depends(get_db)):
    items, total = repo_list_users(conn, role=role, page=page, limit=limit)
    return {"items": tuple(user_out(u) for u in items),
            "pagination": page_out(page, limit, total)}


@app.patch("/v1/admin/users/{userId}", response_model=UserOut, tags=["Admin"])
def admin_patch_user(userId: int, body: AdminUserPatchIn,
                     _: UserEnt = Depends(admin_only),
                     conn: sqlite3.Connection = Depends(get_db)):
    if not repo_get_user(conn, userId):
        raise HTTPException(404, "Пользователь не найден")
    u = repo_update_user(conn, userId, role=body.role,
                         blocked=(int(body.blocked) if body.blocked is not None else None))
    return user_out(u)


@app.delete("/v1/admin/users/{userId}", status_code=204, tags=["Admin"])
def admin_delete_user(userId: int, _: UserEnt = Depends(admin_only),
                      conn: sqlite3.Connection = Depends(get_db)):
    if not repo_get_user(conn, userId):
        raise HTTPException(404, "Пользователь не найден")
    repo_delete_user(conn, userId)


@app.get("/v1/admin/stats", tags=["Admin"])
def admin_stats(from_: Optional[str] = Query(None, alias="from"),
                to: Optional[str] = None, _: UserEnt = Depends(admin_only),
                conn: sqlite3.Connection = Depends(get_db)):
    return repo_stats(conn, from_date=from_, to_date=to)

# ---- Reports (доступны только admin) ----
@app.get("/v1/reports/orders", tags=["Reports"], summary="Отчёт по заказам (PDF/DOCX/XLSX/ODT)")
def generate_orders_report(
    from_: str = Query(..., alias="from", description="YYYY-MM-DD"),
    to: str = Query(..., description="YYYY-MM-DD"),
    status: Optional[str] = Query(
        None, pattern="^(created|awaiting_payment|paid|cancelled|refunded)$"
    ),
    format: str = Query(..., pattern="^(pdf|docx|xlsx|odt)$"),
    _: UserEnt = Depends(admin_only),
    conn: sqlite3.Connection = Depends(get_db),
):
    where = ["o.created_at >= ?", "o.created_at <= ?"]
    params: list = [from_, f"{to} 23:59:59"]
    if status:
        where.append("o.status = ?")
        params.append(status)

    rows = conn.execute(
        "SELECT o.id, o.created_at, o.status, o.total_amount, o.currency, "
        "       o.customer_id, u.email AS customer_email, u.username AS customer_name "
        "FROM orders o JOIN users u ON u.id = o.customer_id "
        f"WHERE {' AND '.join(where)} ORDER BY o.created_at",
        params,
    ).fetchall()

    rep = rpt.build_orders_report(rows, from_date=from_, to_date=to)
    data, mime, ext = rpt.render(rep, format)
    return Response(
        content=data,
        media_type=mime,
        headers={"Content-Disposition": f'attachment; filename="orders_{from_}_{to}.{ext}"'},
    )


@app.get("/v1/reports/sales", tags=["Reports"], summary="Отчёт по продажам (PDF/XLSX)")
def generate_sales_report(
    period: str = Query("month", pattern="^(day|week|month|quarter|year)$"),
    format: str = Query("pdf", pattern="^(pdf|xlsx)$"),
    _: UserEnt = Depends(admin_only),
    conn: sqlite3.Connection = Depends(get_db),
):
    today = date.today()
    if period == "day":
        start = today
    elif period == "week":
        start = today - timedelta(days=today.weekday())
    elif period == "month":
        start = today.replace(day=1)
    elif period == "quarter":
        q_month = ((today.month - 1) // 3) * 3 + 1
        start = today.replace(month=q_month, day=1)
    else:  # year
        start = today.replace(month=1, day=1)

    start_str, end_str = start.isoformat(), today.isoformat()

    by_status = conn.execute(
        "SELECT status, COUNT(*) AS cnt, COALESCE(SUM(total_amount), 0) AS total "
        "FROM orders WHERE created_at >= ? GROUP BY status",
        (start_str,),
    ).fetchall()

    by_day = conn.execute(
        "SELECT DATE(created_at) AS day, COUNT(*) AS cnt, COALESCE(SUM(total_amount), 0) AS total "
        "FROM orders WHERE created_at >= ? GROUP BY DATE(created_at) ORDER BY day",
        (start_str,),
    ).fetchall()

    top_games = conn.execute(
        "SELECT oi.game_name_snapshot AS name, COUNT(*) AS sold, "
        "       COALESCE(SUM(oi.price_snapshot), 0) AS total "
        "FROM order_items oi JOIN orders o ON o.id = oi.order_id "
        "WHERE o.status = 'paid' AND o.created_at >= ? "
        "GROUP BY oi.game_name_snapshot ORDER BY sold DESC LIMIT 10",
        (start_str,),
    ).fetchall()

    rep = rpt.build_sales_report(
        period=period, from_date=start_str, to_date=end_str,
        by_status=by_status, by_day=by_day, top_games=top_games,
    )
    data, mime, ext = rpt.render(rep, format)
    return Response(
        content=data,
        media_type=mime,
        headers={"Content-Disposition": f'attachment; filename="sales_{period}_{start_str}.{ext}"'},
    )


@app.get("/v1/reports/customers/{customerId}/orders", tags=["Reports"],
         summary="Персональный отчёт по заказам клиента (PDF/DOCX)")
def generate_customer_report(
    customerId: int,
    format: str = Query("pdf", pattern="^(pdf|docx)$"),
    _: UserEnt = Depends(admin_only),
    conn: sqlite3.Connection = Depends(get_db),
):
    user = repo_get_user(conn, customerId)
    if not user:
        raise HTTPException(404, "Пользователь не найден")

    orders = conn.execute(
        "SELECT id, created_at, status, total_amount, currency "
        "FROM orders WHERE customer_id = ? ORDER BY created_at",
        (customerId,),
    ).fetchall()

    # Собираем позиции по каждому заказу отдельно
    temp_items: dict[int, list] = {}
    if orders:
        ids = [o["id"] for o in orders]
        placeholders = ",".join("?" * len(ids))
        all_items = conn.execute(
            f"SELECT order_id, game_name_snapshot, price_snapshot "
            f"FROM order_items WHERE order_id IN ({placeholders}) "
            f"ORDER BY order_id, id",
            ids,
        ).fetchall()
        for it in all_items:
            temp_items.setdefault(it["order_id"], []).append(it)

    # Иммутабельные tuple вместо list
    order_items_by_order = {k: tuple(v) for k, v in temp_items.items()}

    rep = rpt.build_customer_orders_report(
        customer={
            "id": user.id, "email": user.email, "username": user.username,
            "role": user.role, "created_at": user.created_at,
        },
        orders=orders,
        order_items_by_order=order_items_by_order,
    )
    data, mime, ext = rpt.render(rep, format)
    return Response(
        content=data,
        media_type=mime,
        headers={"Content-Disposition": f'attachment; filename="customer_{customerId}.{ext}"'},
    )