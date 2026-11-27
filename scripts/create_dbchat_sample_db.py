"""Create data/dbchat_sample.db: a small online-shop SQLite database for the DBChat page.

Used by the tests and as a demo database (Admin -> DBChat -> database address
sqlite:///L:/projects/InsightPilot/data/dbchat_sample.db). Usage:

    .venv/Scripts/python.exe scripts/create_dbchat_sample_db.py [path]
"""

import random
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

DB = (Path(sys.argv[1]) if len(sys.argv) > 1
      else Path(__file__).resolve().parents[1] / "data" / "dbchat_sample.db")
DB.parent.mkdir(parents=True, exist_ok=True)
random.seed(42)

DB.unlink(missing_ok=True)
con = sqlite3.connect(DB)
con.executescript(
    """
    CREATE TABLE customers (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        email TEXT UNIQUE NOT NULL,
        country TEXT NOT NULL,
        joined_on DATE NOT NULL
    );
    CREATE TABLE products (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        category TEXT NOT NULL,
        price REAL NOT NULL
    );
    CREATE TABLE orders (
        id INTEGER PRIMARY KEY,
        customer_id INTEGER NOT NULL REFERENCES customers(id),
        ordered_on DATE NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('pending','shipped','delivered','cancelled'))
    );
    CREATE TABLE order_items (
        order_id INTEGER NOT NULL REFERENCES orders(id),
        product_id INTEGER NOT NULL REFERENCES products(id),
        quantity INTEGER NOT NULL,
        PRIMARY KEY (order_id, product_id)
    );
    CREATE INDEX idx_orders_customer ON orders(customer_id);
    CREATE VIEW order_totals AS
        SELECT o.id AS order_id, o.customer_id, o.ordered_on, o.status,
               SUM(oi.quantity * p.price) AS total
        FROM orders o
        JOIN order_items oi ON oi.order_id = o.id
        JOIN products p ON p.id = oi.product_id
        GROUP BY o.id;
    """
)

first = ["Amina", "Youssef", "Lena", "Carlos", "Mei", "Omar", "Sara", "Jonas", "Priya", "Lucas", "Nora", "Hiro"]
last = ["Benali", "Smith", "Garcia", "Chen", "Müller", "Haddad", "Rossi", "Kim", "Dubois", "Silva"]
countries = ["Morocco", "France", "Germany", "Spain", "USA", "Japan", "Brazil", "India"]
customers = []
for i in range(1, 61):
    f, l = random.choice(first), random.choice(last)
    customers.append(
        (i, f"{f} {l}", f"{f.lower()}.{l.lower()}{i}@example.com", random.choice(countries),
         (date(2024, 1, 1) + timedelta(days=random.randint(0, 600))).isoformat())
    )
con.executemany("INSERT INTO customers VALUES (?,?,?,?,?)", customers)

products = [
    (1, "Wireless Mouse", "Electronics", 24.99), (2, "Mechanical Keyboard", "Electronics", 89.0),
    (3, "USB-C Hub", "Electronics", 39.5), (4, "Noise-Cancelling Headphones", "Electronics", 199.0),
    (5, "Desk Lamp", "Home", 34.0), (6, "Office Chair", "Home", 249.0), (7, "Coffee Mug", "Home", 12.5),
    (8, "Notebook A5", "Stationery", 6.0), (9, "Gel Pens (10)", "Stationery", 9.9),
    (10, "Backpack", "Accessories", 59.0), (11, "Water Bottle", "Accessories", 19.0),
    (12, "Monitor 27\"", "Electronics", 329.0),
]
con.executemany("INSERT INTO products VALUES (?,?,?,?)", products)

statuses = ["pending", "shipped", "delivered", "delivered", "delivered", "cancelled"]
for oid in range(1, 301):
    con.execute(
        "INSERT INTO orders VALUES (?,?,?,?)",
        (oid, random.randint(1, 60), (date(2025, 1, 1) + timedelta(days=random.randint(0, 330))).isoformat(),
         random.choice(statuses)),
    )
    for pid in random.sample(range(1, 13), random.randint(1, 4)):
        con.execute("INSERT INTO order_items VALUES (?,?,?)", (oid, pid, random.randint(1, 3)))

con.commit()
con.close()
print(f"Created {DB}")
