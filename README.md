# scrap_bet_mgm — CPA Audit (BetMGM Affiliates)

Scraper que loga no portal **BetMGM Affiliates** (atrás de Cloudflare), baixa o
relatório **CPA Audit** e entrega como **CSV**. Roda de 3 formas:

1. **CLI** — gera CSV/JSON local (`main.py`).
2. **Servidor local** — abre um link no navegador e baixa o CSV (`server.py`).
3. **Cloud Run** — link público com Basic Auth, **cache em bucket (GCS)** atualizado
   por um **Cloud Scheduler** a cada 4h. Os downloads vêm do cache (~1,6s); só caem
   em raspagem ao vivo (~45s) se o cache estiver velho/ausente.

---

## Pré-requisitos

- [uv](https://docs.astral.sh/uv/) (gerenciador Python)
- Python 3.12 (o uv resolve sozinho)
- Para deploy: `gcloud` autenticado e Docker (build é feito no Cloud Build)

## Setup

```bash
uv sync                               # instala dependências
uv run playwright install chromium    # baixa o navegador
cp .env.example .env                  # preencha login/password do BetMGM
```

`.env`:
```
login=seu_usuario
password=sua_senha
```

---

## 1) CLI

```bash
uv run main.py                                   # mês corrente inteiro (default)
uv run main.py --date-from 0106 --date-to 3006   # intervalo específico
uv run main.py --headless                        # sem janela do navegador
uv run main.py --probe --headless                # testa formatos de data
```

Saídas em `output/`:
- `cpaAuditReport_<de>_<até>.json` — resposta crua da API
- `cpaAudit_<de>_<até>.json` — JSON achatado (1 objeto por linha)
- `cpaAudit_<de>_<até>.csv` — CSV (UTF-8 BOM, abre no Excel)

### ⚠️ Formato de data — importante
A API usa **`DDMM`** (`DDMMYYYY` também funciona; **ISO/`dd-mm-yyyy` quebram**).
É um **intervalo** `dateFrom → dateTo`. Para um mês inteiro use `01<mm>` → `<últ.dia><mm>`:

| Mês | from | to |
|-----|------|----|
| Junho | `0106` | `3006` |
| Maio  | `0105` | `3105` |
| Abril | `0104` | `3004` |

> O **dia atual** quase sempre vem **vazio**: o CPA é processado em lote (cai em ~01 do mês).

---

## 2) Servidor local

```bash
uv run server.py        # sobe em http://localhost:8000
```
ou dois cliques em **`Baixar CPA.command`** (macOS) — sobe o servidor e abre o navegador.

Links:
- `http://localhost:8000/` ou `/cpa.csv` → dia atual
- `http://localhost:8000/cpa.csv?from=0106&to=3006` → mês inteiro
- `&fresh=1` → ignora cache e raspa ao vivo

---

## 3) Cloud Run (produção)

**URL do serviço:** veja `.service_url.txt` (gitignored) ou:
```bash
gcloud run services describe cpa-audit --region us-central1 \
  --project rare-bastion-411718 --format="value(status.url)"
```

Links de download (pedem Basic Auth — credenciais em `.deploy_auth.txt`):
```
https://<url>/cpa.csv?from=0106&to=3006      # junho
https://<url>/cpa.csv                         # dia atual
https://<url>/cpa.csv?...&fresh=1             # força raspagem ao vivo
```
Para baixar sem digitar a senha, embuta as credenciais:
`https://USER:PASS@<url>/cpa.csv?from=0106&to=3006`

### Como funciona o cache
- **Cloud Scheduler** `cpa-audit-refresh` (cron `0 */4 * * *`, fuso SP) chama
  `GET /refresh?token=...` → raspa o mês atual e grava `cpa_<de>_<até>.csv` no bucket.
- Download serve do bucket se o objeto tiver **< `CACHE_MAX_AGE_MIN` (300 min)**;
  senão faz fallback ao vivo, grava e serve.

### Variáveis de ambiente (Cloud Run)
| Var | Função |
|-----|--------|
| `login`, `password` | credenciais do BetMGM |
| `BASIC_AUTH_USER`, `BASIC_AUTH_PASS` | protege os downloads |
| `BUCKET` | bucket GCS do cache |
| `REFRESH_TOKEN` | token exigido no `/refresh` |
| `CACHE_MAX_AGE_MIN` | idade máx do cache antes do fallback (default 90; em prod = 300) |
| `STATE_PATH` | caminho do storage_state (no container = `/tmp/...`) |
| `PORT` | injetado pelo Cloud Run (8080) |

### Redeploy
```bash
# rebuild + deploy (quando muda código/Dockerfile)
gcloud run deploy cpa-audit --source . --region us-central1 \
  --project rare-bastion-411718 --allow-unauthenticated \
  --memory 2Gi --cpu 2 --timeout 600 --concurrency 1 --max-instances 3 \
  --env-vars-file env.deploy.yaml --quiet

# só trocar uma env var (sem rebuild)
gcloud run services update cpa-audit --region us-central1 \
  --project rare-bastion-411718 --update-env-vars CACHE_MAX_AGE_MIN=300
```

### Operação rápida
```bash
# logs
gcloud run services logs read cpa-audit --region us-central1 --project rare-bastion-411718

# disparar refresh manual
gcloud scheduler jobs run cpa-audit-refresh --location us-central1 --project rare-bastion-411718

# ver objetos no cache
gcloud storage ls -l gs://rare-bastion-411718-cpa-audit/
```

---

## Segredos (NÃO commitar)
`.env`, `.deploy_auth.txt`, `env.deploy.yaml`, `storage_state.json`, `*.csv` — todos no `.gitignore`.
Os arquivos `*.example` são os modelos versionáveis.

## Arquitetura em 1 parágrafo
`main.py` faz login com Playwright (Chromium real para passar pelo Cloudflare),
reusa `storage_state.json` quando válido e **reloga automaticamente** se cair na tela de
login; chama a API `/Earnings/cpaAuditReport` e achata a resposta. `server.py` expõe isso
via HTTP com Basic Auth e cache em GCS. No Cloud Run o `/tmp` é o único FS gravável e some
em cold start (cada instância nova reloga) — o cache no bucket é o que mantém os downloads
rápidos. Mais detalhes técnicos em **CLAUDE.md**.
# -scrap_bet_mgm
