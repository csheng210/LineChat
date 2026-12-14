r"""kafka_peek.py - 快速看某 topic 最晚的 N 則訊息(不需 Kafka CLI)。
用法: .venv\Scripts\python.exe kafka_peek.py [topic] [n]
預設: topic=events-line-sync, n=5
说明: 這些事件 topic 量不大, 直接從 earliest 讀起(最多 2000 則), 印出末尾 n 則。
"""
import sys
import time
from kafka import KafkaConsumer
import config

topic = sys.argv[1] if len(sys.argv) > 1 else config.TOPIC_SYNC
n = int(sys.argv[2]) if len(sys.argv) > 2 else 5
MAX_BUFFER = 2000

c = KafkaConsumer(
    bootstrap_servers=["%s:%s" % hp for hp in config.KAFKA_BROKERS],
    group_id="kafka-peek-%d" % int(time.time()),
    auto_offset_reset="earliest",
    value_deserializer=lambda v: v.decode("utf-8", "replace"),
    consumer_timeout_ms=6000,
)
c.subscribe([topic])
msgs = []
for m in c:
    msgs.append(m)
    if len(msgs) >= MAX_BUFFER:
        break
print("== %s: 共讀到 %d 則, 顯示末尾 %d 則 ==" % (topic, len(msgs), n))
for m in msgs[-n:]:
    print("[%s p%d@%d] value=%s" % (m.topic, m.partition, m.offset, (m.value or "")[:300]))
if not msgs:
    print("(這個 topic 目前沒有訊息)")
c.close()