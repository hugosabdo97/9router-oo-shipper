# 9Router -> OpenObserve Log Shipper

A robust, daemonized Python script to monitor 9Router's internal SQLite database and ship operational logs (including 429 quota errors, model usage, and latency metrics) to OpenObserve.

## Preview

![OpenObserve Log Detail Preview](assets/openobserve-log-detail.jpg)

## Features
- **SQLite Polling:** Automatically tails 9Router's internal `requestDetails` table.
- **Enriched Logging:** Resolves internal UUIDs to human-readable provider names (e.g., `openai-compatible`, `gemini`).
- **Structured JSON:** Exports clean, structured logs for Grafana dashboards.
- **Daemon Ready:** Includes a `systemd` unit file for background execution.

## Setup

1. Copy the script to `/root/router9_oo_shipper.py`.
2. Install dependencies:
   ```bash
   pip3 install requests
   ```
3. Create the service file `/etc/systemd/system/router9-oo-shipper.service` with:
   ```ini
   [Unit]
   Description=9Router to OpenObserve Log Shipper
   After=network.target

   [Service]
   Environment="OO_URL=http://<OPENOBSERVE_IP>:5080"
   Environment="OO_USER=<OPENOBSERVE_USER>"
   Environment="OO_PASS=<OPENOBSERVE_PASS>"
   ExecStart=/usr/bin/python3 /root/router9_oo_shipper.py
   Restart=always

   [Install]
   WantedBy=multi-user.target
   ```
4. Enable and start:
   ```bash
   systemctl enable --now router9-oo-shipper
   ```

## License
MIT
