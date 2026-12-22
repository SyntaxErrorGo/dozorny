import time

import httpx

while True:
    try:
        httpx.post("http://shop:8000/order", timeout=5)
    except Exception:
        pass
    time.sleep(0.2)
