"""Print qBittorrent's connection state as one JSON line. Runs inside clearstream-app (``docker exec -i ... python -``),
which already holds the WebUI credentials; nothing secret is printed."""
import json
import os

import httpx

url = os.environ.get("CLEARSTREAM_QBIT_URL", "http://qbittorrent:8080")
password = os.environ.get("CLEARSTREAM_QBIT_PASSWORD") or ""
if not password and os.environ.get("CLEARSTREAM_QBIT_PASSWORD_FILE"):
    with open(os.environ["CLEARSTREAM_QBIT_PASSWORD_FILE"]) as f:
        password = f.read().strip()
client = httpx.Client(base_url=url, timeout=15, headers={"Referer": url})
client.post("/api/v2/auth/login", data={"username": os.environ.get("CLEARSTREAM_QBIT_USERNAME", "admin"), "password": password})
info = client.get("/api/v2/transfer/info").json()
active = client.get("/api/v2/torrents/info", params={"filter": "active"}).json()
wanting = [t for t in client.get("/api/v2/torrents/info").json()
           if t.get("state") in ("metaDL", "downloading", "stalledDL", "forcedDL", "queuedDL")]
print(json.dumps({"conn": info.get("connection_status"), "dht": info.get("dht_nodes", 0),
                  "dl": info.get("dl_info_speed", 0), "active": len(active), "wanting": len(wanting)}))
