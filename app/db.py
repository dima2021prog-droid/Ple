import os
import aiosqlite


class Database:
    def __init__(self, path: str):
        self.path = path

    async def initialize(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        async with aiosqlite.connect(self.path) as conn:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS products (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    price TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS stock (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_id INTEGER NOT NULL REFERENCES products(id),
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'available',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS reply_templates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trigger TEXT NOT NULL,
                    response TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            await conn.commit()

    async def add_reply(self, trigger: str, response: str) -> int:
        async with aiosqlite.connect(self.path) as conn:
            cursor = await conn.execute(
                "INSERT INTO reply_templates(trigger, response) VALUES (?, ?)",
                (trigger, response),
            )
            await conn.commit()
            return cursor.lastrowid

    async def list_replies(self):
        async with aiosqlite.connect(self.path) as conn:
            conn.row_factory = aiosqlite.Row
            cursor = await conn.execute(
                "SELECT id, trigger, response, enabled FROM reply_templates ORDER BY id DESC"
            )
            return [dict(row) for row in await cursor.fetchall()]

    async def delete_reply(self, reply_id: int) -> bool:
        async with aiosqlite.connect(self.path) as conn:
            cursor = await conn.execute(
                "DELETE FROM reply_templates WHERE id = ?", (reply_id,)
            )
            await conn.commit()
            return cursor.rowcount > 0

    async def add_product(self, name: str, kind: str, price: str) -> int:
        async with aiosqlite.connect(self.path) as conn:
            cursor = await conn.execute(
                "INSERT INTO products(name, kind, price) VALUES (?, ?, ?)",
                (name, kind, price),
            )
            await conn.commit()
            return cursor.lastrowid

    async def get_product(self, product_id: int):
        async with aiosqlite.connect(self.path) as conn:
            conn.row_factory = aiosqlite.Row
            cursor = await conn.execute("SELECT * FROM products WHERE id = ?", (product_id,))
            row = await cursor.fetchone()
            return dict(row) if row else None

    async def add_stock(self, product_id: int, payload: str):
        async with aiosqlite.connect(self.path) as conn:
            await conn.execute(
                "INSERT INTO stock(product_id, payload) VALUES (?, ?)",
                (product_id, payload),
            )
            await conn.commit()

    async def list_products(self):
        async with aiosqlite.connect(self.path) as conn:
            conn.row_factory = aiosqlite.Row
            cursor = await conn.execute("""
                SELECT p.id, p.name, p.kind, p.price,
                       SUM(CASE WHEN s.status = 'available' THEN 1 ELSE 0 END) AS stock_count
                FROM products p
                LEFT JOIN stock s ON s.product_id = p.id
                GROUP BY p.id
                ORDER BY p.id DESC
            """)
            return [dict(row) for row in await cursor.fetchall()]

    async def stats(self):
        async with aiosqlite.connect(self.path) as conn:
            products = (await (await conn.execute("SELECT COUNT(*) FROM products")).fetchone())[0]
            stock = (await (await conn.execute("SELECT COUNT(*) FROM stock WHERE status='available'")).fetchone())[0]
            delivered = (await (await conn.execute("SELECT COUNT(*) FROM stock WHERE status='delivered'")).fetchone())[0]
            return {"products": products, "stock": stock, "delivered": delivered}
