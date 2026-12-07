# Deploy sul server

Installazione della pipeline su un home server Linux, nella configurazione usata in produzione:

- **Ubuntu Server 26.04 LTS**, PostgreSQL 18 **nativo** sull'host (socket locale `/var/run/postgresql`).
- **Caddy in Docker** sulla rete esterna `proxy`, con `local_certs` e DNS locale `*.home.arpa` che punta al server.
- Collector e analytics avviati da **timer systemd**; dashboard servita da **gunicorn** (2 worker) su un **socket unix**.

```mermaid
flowchart LR
    T1["telemetry-collector.timer<br/>ogni minuto"] --> C["collector --once<br/>utente telemetry"]
    T2["telemetry-analytics.timer<br/>ogni ora, :05"] --> A["analytics --once<br/>utente telemetry"]
    C -- "peer auth" --> PG[("PostgreSQL 18<br/>db telemetry")]
    A -- "peer auth" --> PG
    PG -- "solo SELECT" --> G["gunicorn 2 worker<br/>utente telemetry_web"]
    G --> S["/srv/telemetry/run/gunicorn.sock"]
    S -- "bind mount ro" --> CD["Caddy (Docker)<br/>telemetry.home.arpa"]
    CD --> B((Browser))
```

Scelte e motivi:

| Scelta | Perché |
|--------|--------|
| Due utenti di sistema, due ruoli PostgreSQL | `telemetry` scrive (collector, analytics), `telemetry_web` legge soltanto (dashboard). Il minimo privilegio non dipende solo dal codice |
| Autenticazione `peer` sul socket locale | Nessuna password da custodire: l'utente Linux corrisponde al ruolo PostgreSQL con lo stesso nome |
| Timer al posto di cron o di un loop | Log in journald, `Persistent=true` recupera le esecuzioni perse, `systemctl list-timers` mostra la prossima esecuzione |
| gunicorn su socket unix | Nessuna porta TCP aperta sulla LAN. Caddy raggiunge il socket con un bind mount, come gli altri servizi raggiungono i container per nome |
| 2 worker gunicorn | Circa 140 MB di RAM in tutto, adatti a un Celeron con 4 GB |

> Nei comandi `server` e `utente` sono segnaposto. Non servono IP: il nome `telemetry.home.arpa` è già risolto dal DNS locale.

## 1. Pacchetti

```bash
sudo apt update
sudo apt install -y git python3-venv
```

## 2. Codice e ambiente virtuale

Il codice sta in `/opt`, di proprietà di root: i servizi lo possono leggere ma non modificare.

```bash
sudo git clone https://github.com/Eduard-Gologan/server-telemetry-analytics.git /opt/server-telemetry-analytics
sudo python3 -m venv /opt/server-telemetry-analytics/.venv
sudo /opt/server-telemetry-analytics/.venv/bin/pip install -r /opt/server-telemetry-analytics/deploy/requirements-server.txt
```

## 3. Utenti di sistema

```bash
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin telemetry
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin telemetry_web
```

## 4. Database e ruoli

```bash
cd /tmp   # evita l'avviso "could not change directory" di psql
sudo -u postgres createuser telemetry
sudo -u postgres createuser telemetry_web
sudo -u postgres createdb -O telemetry telemetry
sudo -u postgres psql -d telemetry -v ON_ERROR_STOP=1 -f /opt/server-telemetry-analytics/deploy/postgresql/roles.sql
```

Controlla che il socket locale usi `peer` (è il default di Ubuntu):

```bash
sudo grep -E '^local' /etc/postgresql/18/main/pg_hba.conf
# atteso, fra le altre:  local   all   all   peer
```

## 5. Configurazione

I file `.env` di esempio non contengono segreti, quindi bastano permessi `644`.

```bash
sudo install -d -m 755 /etc/server-telemetry-analytics
sudo install -m 644 /opt/server-telemetry-analytics/deploy/env/telemetry.env.example /etc/server-telemetry-analytics/telemetry.env
sudo install -m 644 /opt/server-telemetry-analytics/deploy/env/dashboard.env.example /etc/server-telemetry-analytics/dashboard.env
sudo install -d -o telemetry_web -g telemetry_web -m 755 /srv/telemetry/run
```

In `telemetry.env` scegli i servizi da monitorare con `COLLECTOR_SERVICES` (default: `ssh,docker,postgresql,smbd,tailscaled`).

## 6. Unit systemd

```bash
sudo cp /opt/server-telemetry-analytics/deploy/systemd/telemetry-* /etc/systemd/system/
sudo systemctl daemon-reload

# prova manuale di un ciclo, prima di attivare i timer
sudo systemctl start telemetry-collector.service
journalctl -u telemetry-collector -n 5 --no-pager
# atteso: INFO collector: cycle <UTC>: N metric rows, M log rows

sudo systemctl enable --now telemetry-collector.timer telemetry-analytics.timer telemetry-dashboard.service
```

## 7. Caddy

Nella cartella dello stack di Caddy:

1. Aggiungi al `Caddyfile` il blocco di [`deploy/caddy/telemetry.Caddyfile`](../deploy/caddy/telemetry.Caddyfile).
2. Aggiungi al servizio `caddy` del `compose.yaml` il volume di [`deploy/caddy/compose.override.yaml`](../deploy/caddy/compose.override.yaml):
   `- /srv/telemetry/run:/run/telemetry:ro`.
3. Ricrea il container (serve per il nuovo volume), poi valida:

```bash
sudo docker compose up -d
sudo docker compose exec caddy caddy validate --config /etc/caddy/Caddyfile
sudo docker compose exec caddy ls -l /run/telemetry/   # deve comparire gunicorn.sock
```

Il bind mount è sulla cartella, non sul file del socket: se la dashboard si riavvia, il socket nuovo è subito visibile
a Caddy.

## 8. Verifica

```bash
systemctl list-timers 'telemetry-*'                    # prossima esecuzione di collector e analytics
systemctl status telemetry-dashboard --no-pager        # active (running), memoria usata
journalctl -u telemetry-collector -n 3 --no-pager

# dati raccolti, letti con il ruolo della dashboard
sudo -u telemetry_web psql -d telemetry -c \
  "SELECT metric_name, count(*), max(collected_at) FROM system_metrics GROUP BY 1 ORDER BY 1;"

# il ruolo della dashboard non può scrivere: atteso "ERROR: permission denied for table anomalies"
sudo -u telemetry_web psql -d telemetry -c "DELETE FROM anomalies;"

# dashboard dal socket, senza passare da Caddy: atteso 200
curl -s -o /dev/null -w '%{http_code}\n' --unix-socket /srv/telemetry/run/gunicorn.sock \
  -H 'Host: telemetry.home.arpa' http://localhost/

# API REST dal socket: atteso JSON con "online": true
curl -s --unix-socket /srv/telemetry/run/gunicorn.sock -H 'Host: telemetry.home.arpa' http://localhost/api/hosts/
```

Dal PC apri <https://telemetry.home.arpa>. L'host deve risultare `online`. L'API è su
<https://telemetry.home.arpa/api/>.

Le anomalie compaiono solo quando c'è una baseline (almeno 10 campioni nelle 24 ore prima della finestra). Su un
server tranquillo `0 anomalies found` è il risultato normale:

```bash
sudo systemctl start telemetry-analytics.service
journalctl -u telemetry-analytics -n 20 --no-pager
```

## 9. Aggiornamento

Dopo ogni merge su `main` (ad esempio quando arriva una nuova dipendenza come Django REST Framework):

```bash
cd /opt/server-telemetry-analytics
sudo git pull
sudo .venv/bin/pip install -r deploy/requirements-server.txt
sudo cp deploy/systemd/telemetry-* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart telemetry-dashboard
```

I timer usano il codice nuovo dalla prossima esecuzione.

## Troubleshooting

| Sintomo | Causa | Soluzione |
|---------|-------|-----------|
| `Peer authentication failed for user "telemetry"` | Il ruolo PostgreSQL ha un nome diverso dall'utente Linux, oppure `pg_hba.conf` non usa `peer` per `local` | Ruolo e utente devono chiamarsi uguali (passi 3 e 4); controlla `pg_hba.conf` |
| `role "telemetry" does not exist` | Manca `createuser` | Ripeti il passo 4 |
| Dashboard 500, `permission denied for table ...` | `telemetry_web` non ha `SELECT` sulle tabelle | Rilancia `roles.sql` (passo 4): concede `SELECT` anche sulle tabelle già esistenti |
| `502 Bad Gateway` da Caddy | Socket assente o non montato nel container | `systemctl status telemetry-dashboard`, `ls -l /srv/telemetry/run`, `sudo docker compose exec caddy ls -l /run/telemetry/` |
| `400 Bad Request` | Il nome usato nel browser non è in `DASHBOARD_ALLOWED_HOSTS` | Aggiungilo in `dashboard.env`, poi `sudo systemctl restart telemetry-dashboard` |
| `WARNING collector.logs: journalctl ...` | L'utente non legge il journal | La unit usa `SupplementaryGroups=systemd-journal`: controlla con `systemctl cat telemetry-collector` |
| Metriche in più tipo `disk_percent@/tmp` | Sandboxing systemd (`PrivateTmp`, `ProtectSystem`) aggiunto al collector: crea bind mount che psutil vede come dischi | Non aggiungere quelle opzioni a `telemetry-collector.service` |
| Host `nessun dato recente` | Il timer del collector è fermo | `systemctl list-timers 'telemetry-*'`, `journalctl -u telemetry-collector -n 20` |

Backup: il database va incluso nel backup del server, ad esempio con un dump prima di restic:

```bash
sudo -u postgres pg_dump -Fc telemetry > /percorso/backup/telemetry.dump
```
