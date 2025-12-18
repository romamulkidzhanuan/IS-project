import mysql.connector
import random
import time
from datetime import datetime

from prometheus_client import start_http_server, Counter, Gauge
import pika


conn = mysql.connector.connect(
    host="mysql",
    port=3306,
    user="appuser",
    password="apppass",
    database="appdb",
)
cur = conn.cursor()

cur.execute(
    """
    CREATE TABLE IF NOT EXISTS metrics (
        id INT AUTO_INCREMENT PRIMARY KEY,
        value INT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """
)
conn.commit()


insert_counter = Counter("db_inserts_total", "Total DB inserts")
last_value = Gauge("db_last_value", "Last inserted random value")


start_http_server(8000)


def create_rabbit_connection():
    params = pika.ConnectionParameters(host="rabbitmq")
    return pika.BlockingConnection(params)


while True:
    try:
        val = random.randint(0, 100)
        cur.execute("INSERT INTO metrics (value) VALUES (%s)", (val,))
        conn.commit()

        insert_counter.inc()
        last_value.set(val)

        
        if val < 50:
            level = "OK"
        elif val < 80:
            level = "WARN"
        else:
            level = "CRIT"

        now = datetime.now().strftime("%H:%M:%S")
        msg = f"[{now}] [GENERATOR] level={level} value={val}"
        print(msg, flush=True)


        try:
            connection = create_rabbit_connection()
            channel = connection.channel()
            channel.queue_declare(queue="metrics_log")
            channel.basic_publish(
                exchange="",
                routing_key="metrics_log",
                body=msg.encode(),
            )
            connection.close()
        except Exception as e:
            print("rabbitmq error:", e, flush=True)

        time.sleep(5)
    except Exception as e:
        print("db error:", e, flush=True)
        time.sleep(5)

