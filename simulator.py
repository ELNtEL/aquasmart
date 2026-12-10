"""
Fake ESP32: publishes realistic tank readings to Mosquitto so you can test
agent.py and the dashboard without hardware.

  python simulator.py                 # normal slow consumption
  python simulator.py --leak          # water drains fast + tray gets wet (triggers alerts)
"""
import argparse, json, random, time
import paho.mqtt.client as mqtt

p = argparse.ArgumentParser()
p.add_argument("--host", default="localhost")
p.add_argument("--port", type=int, default=1883)
p.add_argument("--tank", default="tank1")
p.add_argument("--interval", type=float, default=2.0)
p.add_argument("--leak", action="store_true")
a = p.parse_args()

c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
c.connect(a.host, a.port)
c.loop_start()
topic = f"aquasmart/{a.tank}/telemetry"
distance = 40.0  # cm (EMPTY=120, FULL=20 by default -> 80 %)
i = 0
while True:
    distance += (3.0 if a.leak else 0.2) + random.uniform(-0.3, 0.3)
    if distance > 118:
        distance = 25.0  # refill
    wet = 1 if a.leak and i > 3 else 0
    msg = {"distance_cm": round(distance, 1), "wet": wet, "rssi": random.randint(-70, -55)}
    c.publish(topic, json.dumps(msg))
    print(topic, msg)
    i += 1
    time.sleep(a.interval)
