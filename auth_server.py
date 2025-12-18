from fastapi import FastAPI, Form
from fastapi.responses import HTMLResponse, PlainTextResponse
import sqlite3
import bcrypt
import threading
import time
import pika
import requests

app = FastAPI()

DB_PATH = "auth.db"

conn = sqlite3.connect(DB_PATH, check_same_thread=False)
cur = conn.cursor()

# Таблиця користувачів
cur.execute(
    """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL
    )
    """
)
conn.commit()

# Таблиця для логу RabbitMQ
cur.execute(
    """
    CREATE TABLE IF NOT EXISTS mq_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        message TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """
)
conn.commit()


def send_to_mq(msg: str):
    """Надіслати подію в RabbitMQ (спільна черга з генератором)."""
    try:
        params = pika.ConnectionParameters(host="rabbitmq")
        connection = pika.BlockingConnection(params)
        channel = connection.channel()
        channel.queue_declare(queue="metrics_log")
        channel.basic_publish(
            exchange="",
            routing_key="metrics_log",
            body=msg.encode(),
        )
        connection.close()
    except Exception as e:
        print("rabbitmq producer error:", e, flush=True)


def page(title: str, body: str) -> HTMLResponse:
    html = f"""
    <!DOCTYPE html>
    <html lang="uk">
    <head>
        <meta charset="UTF-8">
        <title>{title}</title>
        <style>
            body {{
                font-family: sans-serif;
                background: #111827;
                color: #e5e7eb;
                display: flex;
                align-items: center;
                justify-content: center;
                height: 100vh;
                margin: 0;
            }}
            .card {{
                background: #1f2933;
                padding: 24px 28px;
                border-radius: 12px;
                box-shadow: 0 10px 25px rgba(0,0,0,0.5);
                min-width: 360px;
                max-width: 900px;
            }}
            h1 {{
                margin-top: 0;
                margin-bottom: 16px;
                font-size: 22px;
                text-align: center;
            }}
            label {{
                display: block;
                margin-top: 8px;
                margin-bottom: 4px;
                font-size: 14px;
            }}
            input[type="text"], input[type="password"] {{
                width: 100%;
                padding: 8px 10px;
                border-radius: 6px;
                border: 1px solid #4b5563;
                background: #111827;
                color: #e5e7eb;
            }}
            .buttons {{
                display: flex;
                gap: 8px;
                margin-top: 12px;
            }}
            button {{
                flex: 1;
                padding: 8px 0;
                border-radius: 6px;
                border: none;
                cursor: pointer;
                font-weight: 600;
            }}
            .btn-primary {{
                background: #3b82f6;
                color: white;
            }}
            .btn-secondary {{
                background: #374151;
                color: #e5e7eb;
            }}
            .msg {{
                margin-top: 10px;
                font-size: 14px;
            }}
            a {{
                color: #93c5fd;
            }}
            ul {{
                padding-left: 18px;
            }}
            pre {{
                background: #000000;
                color: #00ff00;
                padding: 10px;
                border-radius: 6px;
                max-height: 260px;
                overflow-y: auto;
                font-size: 12px;
                margin-top: 12px;
            }}
        </style>
    </head>
    <body>
        <div class="card">
            {body}
        </div>
    </body>
    </html>
    """
    return HTMLResponse(html)


@app.get("/", response_class=HTMLResponse)
def index():
    body = """
    <h1>Вхід до системи моніторингу</h1>
    <form method="post" action="/auth/register">
        <label for="username">Логін</label>
        <input type="text" id="username" name="username" required>

        <label for="password">Пароль</label>
        <input type="password" id="password" name="password" required>

        <div class="buttons">
            <button type="submit" class="btn-secondary">Реєстрація</button>
            <button type="submit" formaction="/auth/login" class="btn-primary">Вхід</button>
        </div>
    </form>
    <div class="msg">
        Спочатку один раз зареєструйтесь, потім використовуйте кнопку “Вхід”.
    </div>
    """
    return page("Авторизація", body)


@app.post("/auth/register", response_class=HTMLResponse)
def register(username: str = Form(...), password: str = Form(...)):
    cur.execute("SELECT id FROM users WHERE username=?", (username,))
    if cur.fetchone():
        body = f"""
        <h1>Реєстрація</h1>
        <div class="msg">Користувач <b>{username}</b> вже існує.</div>
        <div class="msg"><a href="/">Повернутися на сторінку входу</a></div>
        """
        return page("Реєстрація", body)

    hashed = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    cur.execute(
        "INSERT INTO users (username, password_hash) VALUES (?, ?)",
        (username, hashed),
    )
    conn.commit()

    send_to_mq(f"[AUTH] registered user {username}")

    body = f"""
    <h1>Реєстрація успішна</h1>
    <div class="msg">Користувача <b>{username}</b> створено.</div>
    <div class="msg"><a href="/">Перейти до входу</a></div>
    """
    return page("Реєстрація", body)


@app.post("/auth/login", response_class=HTMLResponse)
def login(username: str = Form(...), password: str = Form(...)):
    cur.execute("SELECT password_hash FROM users WHERE username=?", (username,))
    row = cur.fetchone()
    if not row:
        send_to_mq(f"[AUTH] failed login: user {username} not found")
        body = """
        <h1>Помилка входу</h1>
        <div class="msg">Користувача з таким логіном не існує.</div>
        <div class="msg"><a href="/">Повернутися на сторінку входу</a></div>
        """
        return page("Помилка входу", body)

    stored_hash = row[0].encode()
    if not bcrypt.checkpw(password.encode(), stored_hash):
        send_to_mq(f"[AUTH] failed login: wrong password for {username}")
        body = """
        <h1>Помилка входу</h1>
        <div class="msg">Невірний логін або пароль.</div>
        <div class="msg"><a href="/">Спробувати ще раз</a></div>
        """
        return page("Помилка входу", body)

    send_to_mq(f"[AUTH] user {username} logged in")

    body = f"""
    <h1>Вітаю, {username}!</h1>
    <div class="msg">Доступ до сервісів моніторингу надано.</div>
    <ul>
        <li><a href="http://localhost:3000/d/ad6cq7l/1?orgId=1&from=now-5m&to=now&timezone=browser" target="_blank">Grafana – панель моніторингу</a></li>
        <li><a href="http://localhost:9090/targets" target="_blank">Prometheus – сирі метрики</a></li>
        <li><a href="http://localhost:8000" target="_blank">HTTP-метрики Python-сервісу</a></li>
    </ul>

    <div class="msg">лог подій системи (RabbitMQ):</div>
    <pre id="mq-console">Завантаження...</pre>

    <div class="msg"><a href="/">Вийти / змінити користувача</a></div>

    <script>
    async function loadLog() {{
        try {{
            const resp = await fetch('/mq-log-data');
            const text = await resp.text();
            document.getElementById('mq-console').textContent = text || 'Поки що немає повідомлень.';
        }} catch (e) {{
            document.getElementById('mq-console').textContent = 'Помилка завантаження логу.';
        }}
    }}
    loadLog();
    setInterval(loadLog, 3000);
    </script>
    """
    return page("Меню моніторингу", body)


@app.get("/mq-log-data", response_class=PlainTextResponse)
def mq_log_data():
    cur.execute(
        "SELECT created_at, message FROM mq_log ORDER BY id DESC LIMIT 50"
    )
    rows = cur.fetchall()
    lines = "\n".join(
        f"[{created}] {msg}" for created, msg in rows[::-1]
    )
    if not lines:
        lines = "Поки що немає повідомлень."
    return lines


@app.get("/status", response_class=HTMLResponse)
def status_page():
    cur.execute("SELECT COUNT(*) FROM users")
    count = cur.fetchone()[0]
    body = f"""
    <h1>Статус сервісу авторизації</h1>
    <div class="msg">Кількість зареєстрованих користувачів: <b>{count}</b></div>
    <div class="msg"><a href="/">Повернутися на сторінку входу</a></div>
    """
    return page("Статус", body)


# ----- Consumer RabbitMQ -> SQLite (mq_log) ----- #

def consume_rabbit():
    while True:
        try:
            params = pika.ConnectionParameters(host="rabbitmq")
            connection = pika.BlockingConnection(params)
            channel = connection.channel()
            channel.queue_declare(queue="metrics_log")

            for method, properties, body in channel.consume(
                "metrics_log", inactivity_timeout=5
            ):
                if body:
                    msg = body.decode()
                    cur.execute(
                        "INSERT INTO mq_log (message) VALUES (?)",
                        (msg,),
                    )
                    conn.commit()
                    channel.basic_ack(method.delivery_tag)
        except Exception as e:
            print("rabbitmq consumer error:", e, flush=True)
            time.sleep(5)


# ----- Опрос Prometheus і логування його "реакції" ----- #

def poll_prometheus():
    while True:
        try:
            # спрашиваем Prometheus внутри docker-сети
            r = requests.get(
                "http://prometheus:9090/api/v1/query",
                params={"query": "db_inserts_total"},
                timeout=3,
            )
            data = r.json()
            if data.get("status") == "success" and data["data"]["result"]:
                value_total = data["data"]["result"][0]["value"][1]
                # можемо ще раз запитати db_last_value
                r2 = requests.get(
                    "http://prometheus:9090/api/v1/query",
                    params={"query": "db_last_value"},
                    timeout=3,
                )
                data2 = r2.json()
                last_val = None
                if data2.get("status") == "success" and data2["data"]["result"]:
                    last_val = data2["data"]["result"][0]["value"][1]

                msg = f"[PROMETHEUS] db_inserts_total={value_total}"
                if last_val is not None:
                    msg += f" db_last_value={last_val}"

                send_to_mq(msg)
        except Exception as e:
            print("prometheus poll error:", e, flush=True)

        time.sleep(10)


@app.on_event("startup")
def start_background():
    t1 = threading.Thread(target=consume_rabbit, daemon=True)
    t1.start()
    t2 = threading.Thread(target=poll_prometheus, daemon=True)
    t2.start()

