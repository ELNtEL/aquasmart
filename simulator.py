"""
Fake ESP32: publishes realistic tank readings to Mosquitto so you can test
agent.py and the dashboard without hardware.

Use the identity the noyau gave your company (dashboard card "Mon ESP32"):
  python simulator.py --tenant <TENANT_ID> --key <TENANT_KEY>          # slow consumption
  python simulator.py --tenant <TENANT_ID> --key <TENANT_KEY> --leak   # fast drain + wet tray
(or set the env vars TENANT_ID and TENANT_KEY)
"""
import argparse, json, os, random, time
import paho.mqtt.client as mqtt

p = argparse.ArgumentParser()
p.add_argument("--host", default="localhost")
p.add_argument("--port", type=int, default=1883)
p.add_argument("--tenant", default=os.environ.get("TENANT_ID"), help="company ID from the noyau")
p.add_argument("--key", default=os.environ.get("TENANT_KEY"), help="tenant_api_key from the noyau")
p.add_argument("--interval", type=float, default=2.0)
p.add_argument("--leak", action="store_true")
a = p.parse_args()
if not a.tenant or not a.key:
    p.error("--tenant and --key are required (copy them from the dashboard card 'Mon ESP32')")

c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
c.connect(a.host, a.port)
c.loop_start()
topic = f"aquasmart/{a.tenant}/telemetry"
distance = 40.0  # cm (EMPTY=120, FULL=20 by default -> 80 %)
i = 0
while True:
    distance += (3.0 if a.leak else 0.2) + random.uniform(-0.3, 0.3)
    if distance > 118:
        distance = 25.0  # refill
    wet = 1 if a.leak and i > 3 else 0
    msg = {"key": a.key, "distance_cm": round(distance, 1), "wet": wet, "rssi": random.randint(-70, -55)}
    c.publish(topic, json.dumps(msg))
    print(topic, msg)
    i += 1
    time.sleep(a.interval)
