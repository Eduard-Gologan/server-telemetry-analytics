# server-telemetry-analytics

Telemetria per server Linux: un **collector** salva metriche di sistema (CPU, RAM, disco, load, temperatura) ed eventi di
servizio (journald, stato delle unit systemd) in un database condiviso. Un modulo di **analytics** in pandas rileva le anomalie
(z-score, IQR, picchi di errori nei log). Una **dashboard Django in sola lettura** mostra stato degli host, serie temporali,
anomalie e log. Il progetto serve a notare in fretta un servizio che inizia a fallire o una risorsa che esce dal suo
comportamento normale, senza mettere in piedi uno stack Prometheus/Grafana su un server domestico o di laboratorio.

## Architettura

I tre moduli sono indipendenti e comunicano **solo attraverso il database** (SQLite in locale, PostgreSQL in produzione).

```mermaid
flowchart LR
    subgraph host["Server Linux"]
        PS["psutil<br/>CPU · RAM · disco · load · temp"]
        JD["journald / systemctl"]
    end
    PS --> C[collector]
    JD --> C
    C -- INSERT --> M[(system_metrics)]
    C -- INSERT --> L[(service_logs)]
    M -- SELECT --> A["analytics<br/>pandas: zscore · iqr · error_rate"]
    L -- SELECT --> A
    A -- INSERT --> AN[(anomalies)]
    M -. SELECT sola lettura .-> D["dashboard<br/>Django"]
    L -.-> D
    AN -.-> D
    D --> U((Browser))
```

| Modulo | Scrive | Legge |
|--------|--------|-------|
| `collector/` | `system_metrics`, `service_logs` | — |
| `analytics/` | `anomalies` | `system_metrics`, `service_logs` |
| `dashboard/` | — (connessione read-only) | tutte e tre |

Lo schema SQL, il contratto sui dati (timestamp UTC, nomi delle metriche, mappatura dei livelli) e le regole di
rilevamento sono descritti in [`ARCHITECTURE.md`](ARCHITECTURE.md). Il DDL eseguibile è in [`schema.sql`](schema.sql).

**Rilevamento anomalie.** Ogni finestra (default 60 min, allineata all'epoch, quindi rieseguire l'analisi dà lo stesso
risultato) viene confrontata con le 24 h precedenti:

- `zscore`: `(valore − media) / deviazione standard` della baseline.
- `iqr`: distanza oltre le recinzioni di Tukey `Q1 − k·IQR`, `Q3 + k·IQR`.
- `error_rate`: conteggio `ERROR` + `CRITICAL` per servizio rispetto alle finestre della baseline.

La severità (LOW → CRITICAL) dipende da quanto il punteggio supera la soglia. Il vincolo `UNIQUE` sulla tabella rende gli
insert idempotenti.

**Sola lettura della dashboard**, garantita su tre livelli:
1. Connessione: SQLite aperto con `mode=ro`; su PostgreSQL `default_transaction_read_only=on`.
2. Modelli Django `managed = False`, con `save()` e `delete()` disabilitati e un router che blocca le migrazioni.
3. Viste solo `GET`.

I test verificano che l'hash del file del database resti identico dopo la navigazione e dopo tentativi di scrittura.

### Stack tecnologico

| Ambito | Tecnologie |
|--------|------------|
| Linguaggio | Python 3.10+ |
| Raccolta | `psutil`, `journalctl` (cursore incrementale), `systemctl is-active` |
| Analisi | `pandas`, `numpy` |
| Web | Django 5.2+, template HTML con grafici SVG generati lato server (nessun JS o CDN) |
| API | Django REST Framework: JSON in sola lettura, paginazione a cursore, orari in UTC |
| Database | SQLite (stdlib) in sviluppo · PostgreSQL con `psycopg` 3 in produzione |
| Test | `unittest`: 48 test su SQLite (in memoria o file temporaneo, comandi di sistema simulati con mock) + 8 test di integrazione su PostgreSQL, eseguiti in CI con GitHub Actions |
| Deploy | systemd (service + timer), gunicorn su socket unix, Caddy come reverse proxy HTTPS ([`docs/deploy.md`](docs/deploy.md)) |

## Struttura del repository

```
server-telemetry-analytics/
├── ARCHITECTURE.md          # schema condiviso, contratto dati, regole di rilevamento
├── schema.sql               # DDL eseguito all'avvio da collector e analytics (CREATE IF NOT EXISTS)
├── .env.example             # tutte le variabili di configurazione, con i default
├── collector/               # raccolta metriche + log -> system_metrics, service_logs
│   ├── main.py              #   CLI: --once | --interval N
│   ├── metrics.py           #   psutil: cpu/mem/disk (anche mount extra), load, temperatura
│   ├── logs.py              #   journald incrementale, stato servizi systemd, normalizzazione livelli
│   ├── db.py · config.py
│   └── requirements.txt
├── analytics/               # analisi pandas -> anomalies
│   ├── main.py              #   CLI: --once | --window-hours H
│   ├── pipeline.py          #   finestra allineata, baseline, severità, insert idempotente
│   ├── metrics_analysis.py  #   statistiche, zscore, iqr
│   ├── logs_analysis.py     #   conteggi per livello, picchi error_rate
│   ├── db.py · config.py
│   └── requirements.txt
├── dashboard/               # Django, sola lettura
│   ├── manage.py
│   ├── dashboard/           #   settings (DATABASE_URL -> connessione read-only), urls, wsgi
│   ├── telemetry_ui/        #   modelli non gestiti, router, viste, template, api.py (DRF)
│   └── requirements.txt
├── deploy/                  # produzione: unit systemd, env di esempio, ruoli PostgreSQL, blocco Caddy
│   ├── systemd/             #   collector e analytics (service + timer), dashboard (gunicorn)
│   ├── env/ · postgresql/ · caddy/
│   └── requirements-server.txt
├── docs/deploy.md           # installazione passo passo sul server, verifiche, troubleshooting
├── .github/workflows/       # CI: tutti i test, anche su un PostgreSQL 18 di servizio
├── scripts/
│   └── seed_demo_data.py    # dati sintetici di prova con anomalie già inserite
└── tests/                   # test_collector.py · test_analytics.py · test_dashboard.py · test_postgres.py
```

## Provare la pipeline in locale (SQLite)

Prerequisiti: Python 3.10+ e Git. Il collector va eseguito su Linux per avere i log di journald: su Windows o macOS
raccoglie solo le metriche. Tutti i comandi partono dalla root del repository.

**1. Clona e crea l'ambiente virtuale**

```bash
git clone https://github.com/Eduard-Gologan/server-telemetry-analytics.git
cd server-telemetry-analytics
python -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
```

**2. Installa le dipendenze dei tre moduli**

```bash
pip install -r collector/requirements.txt -r analytics/requirements.txt -r dashboard/requirements.txt
```

`psycopg` serve solo con PostgreSQL. Se dà problemi in locale puoi toglierlo: SQLite usa la libreria standard.

**3. Configura l'ambiente**

```bash
cp .env.example .env               # Windows: Copy-Item .env.example .env
```

I default vanno già bene per la prova: `DATABASE_URL=sqlite:///data/telemetry.db`, con il percorso relativo alla root
del repo. **Non ci sono migrazioni Django da lanciare.** Lo schema viene creato da `schema.sql` (collector, analytics e
lo script di seed lo eseguono all'avvio) e la dashboard non modifica mai il database.

**4. Genera dati di prova**: scegli una delle due strade.

```bash
# a) 26 ore di dati sintetici per "demo-srv", con un picco CPU e una raffica di errori nginx
#    inseriti nell'ultima finestra completa
python scripts/seed_demo_data.py

# b) dati reali di questa macchina: un ciclo del collector (ripetilo o usa la modalità continua)
python -m collector.main --once
python -m collector.main --interval 30      # continuo, Ctrl+C per fermare
```

Con la strada (b) analytics trova anomalie solo dopo aver accumulato una baseline: servono almeno 10 campioni per
metrica nelle 24 h precedenti la finestra.

**5. Lancia l'analisi**

```bash
python -m analytics.main --once                    # ultima finestra completa da 60 min
python -m analytics.main --once --window-hours 6   # finestra più ampia
```

**6. Avvia la dashboard**

```bash
cd dashboard
python manage.py runserver        # ascolta su DASHBOARD_HOST:DASHBOARD_PORT, default 127.0.0.1:8050
```

Apri <http://127.0.0.1:8050>:

- `/`: stato degli host, ultime metriche, grafico della serie temporale (filtri per host, metrica, ore) e ultimo evento per servizio.
- `/anomalies/`: anomalie ordinate per severità e finestra, con filtri per host, metodo e severità.
- `/logs/`: eventi filtrabili per host, servizio e livello (`ERROR`, `CRITICAL`, …).
- `/api/`: API REST in JSON, descritta più sotto.

**7. Esegui i test**

```bash
python -m unittest discover -s tests -t .
```

I test di `tests/test_postgres.py` vengono saltati (`skipped=8`) finché non indichi un database PostgreSQL di prova.
Il nome deve finire in `_test`, perché le tabelle vengono cancellate e ricreate:

```bash
createdb telemetry_test
TEST_POSTGRES_URL=postgresql:///telemetry_test python -m unittest discover -s tests -t .
```

`seed_demo_data.py` scrive nel database di `DATABASE_URL`, quindi la demo funziona anche su PostgreSQL.

## API REST

Django REST Framework espone gli stessi dati della dashboard in JSON, **in sola lettura**: solo `GET`, mentre
`POST`, `PUT` e `DELETE` rispondono `405`. Non c'è autenticazione, come per le pagine HTML: va tenuta in LAN o dietro
il reverse proxy.

| Endpoint | Contenuto | Filtri |
|----------|-----------|--------|
| `GET /api/` | elenco degli endpoint | |
| `GET /api/hosts/` | host, ultimo campione, `online` | |
| `GET /api/metrics/` | campioni, dal più recente | `host`, `metric`, `since`, `until`, `limit` |
| `GET /api/metrics/latest/` | ultimo valore di ogni metrica per host | `host`, `metric` |
| `GET /api/metrics/series/` | una serie per i grafici: `[[timestamp, valore], ...]`, dalla più vecchia, max 2000 punti | `host` e `metric` obbligatori, `hours` (1-720) |
| `GET /api/logs/` | eventi di servizio, dal più recente | `host`, `service`, `level`, `since`, `until`, `limit` |
| `GET /api/anomalies/` | anomalie, dalla finestra più recente | `host`, `source`, `subject`, `method`, `severity`, `since`, `until`, `limit` |

- **Orari sempre in UTC** (`2026-12-07T10:00:00Z`), qualunque sia `DASHBOARD_TIME_ZONE`. Anche `since` e `until` sono
  in UTC: un valore senza fuso viene letto come UTC.
- **Paginazione a cursore**: la risposta ha `next`, `previous` e `results`. Non serve un `COUNT(*)` su tabelle da
  milioni di righe e le pagine non "scivolano" mentre il collector inserisce dati. `limit` va da 1 a 1000 (default 100).
- Un parametro non valido (`level=LOUD`, `since=ieri`) risponde `400` con il motivo, non `500`.

```bash
curl -s http://127.0.0.1:8050/api/hosts/
curl -s "http://127.0.0.1:8050/api/anomalies/?severity=CRITICAL"
curl -s "http://127.0.0.1:8050/api/metrics/series/?host=demo-srv&metric=cpu_percent&hours=6"
```

Dalla API a pandas, ad esempio per un notebook di analisi:

```python
import pandas as pd, requests

data = requests.get("http://127.0.0.1:8050/api/metrics/series/",
                    params={"host": "demo-srv", "metric": "cpu_percent", "hours": 24}).json()
df = pd.DataFrame(data["points"], columns=["time", "value"]).assign(time=lambda d: pd.to_datetime(d["time"]))
print(df.set_index("time").resample("15min").mean())
```

## Verifica e output atteso

Dopo `seed_demo_data.py`, l'analisi segnala le tre anomalie inserite nei dati:

```text
$ python scripts/seed_demo_data.py
data/telemetry.db: 3120 metric rows, 39 log rows for demo-srv; anomalies planted in window 2026-12-07 10:00:00 UTC

$ python -m analytics.main --once
INFO analytics: window 2026-12-07 10:00:00 - 2026-12-07 11:00:00: 3 anomalies found, 3 new

Metric statistics
                      mean   min   max   p95  count
host     metric_name
demo-srv cpu_percent 21.72 14.48 95.00 24.36     60
         mem_percent 40.38 35.25 44.67 43.55     60

Log events
level             DEBUG  INFO  WARNING  ERROR  CRITICAL
host     service
demo-srv nginx        0     0        0     12         3
```

| subject | method | osservato | atteso | score | severità |
|---------|--------|-----------|--------|-------|----------|
| cpu_percent | zscore | 95.0 | 20.0 | 24.39 | CRITICAL |
| cpu_percent | iqr | 95.0 | 20.0 | 15.81 | CRITICAL |
| nginx | error_rate | 15 | 1 | 14.00 | CRITICAL |

Rilanciare `analytics.main --once` nella stessa ora dà `3 anomalies found, 0 new`: gli insert sono idempotenti.
Un ciclo del collector su Linux stampa `INFO collector: cycle <UTC>: N metric rows, M log rows`.

## Troubleshooting

| Sintomo | Causa | Soluzione |
|---------|-------|-----------|
| La dashboard risponde 500, `unable to open database file` | La dashboard apre SQLite in sola lettura e non crea il file | Genera prima i dati (passo 4); controlla che `DATABASE_URL` punti allo stesso file usato da collector e analytics |
| `analytics` riporta `0 anomalies found` con i dati di seed | Il seed è stato eseguito in un'ora diversa: i dati sono relativi all'ora di generazione e la finestra analizzata è cambiata | Rilancia `python scripts/seed_demo_data.py` e subito dopo `analytics.main --once` |
| `WARNING collector.logs: journalctl unavailable` | Sistema senza systemd (Windows, macOS, container) | È atteso: vengono salvate solo le metriche. Su Linux, se `journalctl` non può leggere il journal, aggiungi l'utente al gruppo `systemd-journal` |
| `DisallowedHost` o pagina irraggiungibile da un'altra macchina | La dashboard ascolta solo su `127.0.0.1` e **non ha autenticazione** | Non esporla in rete: usa un tunnel SSH, `ssh -L 8050:127.0.0.1:8050 utente@server`, e apri <http://127.0.0.1:8050> in locale |

Comandi utili sul server: `ss -tulpn | grep 8050` (porta in ascolto), `journalctl -p warning -n 20` (cosa vedrà il collector),
`systemctl status ssh cron` (i servizi di `COLLECTOR_SERVICES`).

## Note per la produzione

La guida completa per il server (Ubuntu Server, PostgreSQL nativo, Caddy in Docker) è in
[`docs/deploy.md`](docs/deploy.md). In sintesi:

- `DATABASE_URL=postgresql://...` per tutti e tre i moduli. Per la dashboard usa un ruolo PostgreSQL con solo `SELECT`.
  La connessione è comunque aperta in sola lettura.
- Sul server non servono password: i servizi girano come utenti di sistema dedicati (`telemetry`, `telemetry_web`) e
  si collegano a PostgreSQL via socket locale con autenticazione `peer`.
- I segreti stanno solo in `.env`, che è escluso da `.gitignore`. `DJANGO_SECRET_KEY` vuota genera una chiave casuale a
  ogni avvio: va bene perché la dashboard non ha sessioni né login.
- `runserver` va bene solo per lo sviluppo: in produzione servi `dashboard.wsgi` con un server WSGI (ad es. gunicorn)
  dietro un reverse proxy. In `deploy/` gunicorn ascolta su un socket unix, quindi nessuna porta è aperta sulla LAN.
