# CLAUDE.md

Guia técnico do projeto para desenvolvedores e para agentes de IA. Para uso/operação
do dia a dia, veja o **README.md**.

## O que é

Scraper do relatório **CPA Audit** do portal **BetMGM Affiliates**
(`https://affiliates.betmgmbrazilaffiliates.com.br/affiliates`). O site está atrás do
**Cloudflare**, então usamos um **navegador real (Playwright/Chromium)** para logar — não
dá para fazer só com `requests`. Depois do login, a API do relatório é chamada diretamente
reusando os cookies da sessão autenticada.

## Layout

| Arquivo | Papel |
|---------|-------|
| `main.py` | Núcleo: login, chamada à API, achatamento (`flatten`), CSV (`rows_to_csv`/`write_csv`), CLI. Funções reutilizáveis: `fetch_report`, `month_range`. |
| `server.py` | HTTP server (stdlib): Basic Auth, cache em GCS, endpoints `/cpa.csv` e `/refresh`. Importa de `main.py`. |
| `Dockerfile` | Imagem `mcr.microsoft.com/playwright/python` (Chromium já incluso) + deps. |
| `env.deploy.yaml` | Env vars do Cloud Run (gerado, **gitignored**). Modelo: `env.deploy.example.yaml`. |
| `.deploy_auth.txt` | Credenciais geradas (Basic Auth, REFRESH_TOKEN, BUCKET) — **gitignored**. |
| `Baixar CPA.command` | Atalho macOS: sobe o server e abre o navegador. |

## Comandos

```bash
uv sync && uv run playwright install chromium   # setup
uv run main.py --headless                       # roda CLI (mês atual)
uv run main.py --probe --headless               # investiga formato de data
uv run server.py                                # server local :8000
```

Não há suíte de testes nem linter configurados. Validação é manual (rodar e conferir
o nº de linhas / o CSV). Se for adicionar testes, prefira não bater na API real em CI.

---

## Conhecimento crítico (não-óbvio — leia antes de mexer)

### 1. Formato de data da API = `DDMM`
- Endpoint: `GET /affiliates//Earnings/cpaAuditReport?dateFrom=DDMM&dateTo=DDMM`
  (a **barra dupla** após `affiliates` é intencional — é como o site chama).
- `DDMM` ou `DDMMYYYY` funcionam; **ISO (`2026-06-01`) e `dd-mm-yyyy` retornam erro/não-JSON**.
- É um **intervalo**. Mês inteiro = `01<mm>` → `<últ.dia><mm>` (ex.: junho `0106`→`3006`).
- A semântica exata do filtro é opaca (descoberta por `--probe`): `0106→3006` traz ~31k
  linhas; o dia atual costuma vir vazio (CPA processado em lote, normalmente no dia 01).
  **Não invente outro formato sem rodar `--probe`.**

### 2. Formato da resposta
A API devolve `{"data": [[{"Key":..,"Value":..}, ...], ...], "columns": [...], ...}`.
Cada linha é uma **lista de pares Key/Value**. `flatten()` transforma em dict e extrai o ID
de dentro de `Value: "<a href=/.../Customer/123>123</a>"` (gera `CustomerReferenceID` +
`CustomerReferenceID_url`). Se o HTML do `<a>` mudar, ajuste os regexes `_HREF_ID`/`_HREF_URL`.

### 3. Login e Cloudflare
- `do_login()` detecta os campos do form ASP.NET por seletores genéricos (não há `name`
  fixo garantido). Se o portal mudar o form, revise os seletores.
- Sessão reusada via `storage_state.json`; se a navegação cair em `Account/Login`, reloga.
- O cookie `cf_clearance` é **atrelado ao IP**. Funciona no Cloud Run hoje, mas se o IP de
  saída mudar o Cloudflare pode desafiar. **Plano B** se começar a falhar: VPC connector +
  Cloud NAT para dar IP de saída fixo ao Cloud Run.
- Validade prática: `ASP.NET_SessionId` é cookie de sessão (servidor expira por inatividade
  ~20min); `__cf_bm` ~30min; `cf_clearance` nominal ~1 ano. O relogin automático cobre tudo isso.

### 4. Filesystem no Cloud Run
Só `/tmp` é gravável e **some no cold start**. Por isso `STATE_PATH=/tmp/storage_state.json`
e cada instância nova **reloga do zero**. Não dependa de persistência local — a persistência
real é o **cache no bucket GCS**.

### 5. Concorrência
Playwright sync **não** roda concorrente no mesmo processo. `server.py` serializa com um
`threading.Lock` (`_lock`) e o Cloud Run roda com `--concurrency 1`. Mantenha assim.

---

## Arquitetura em produção (GCP)

- **Projeto:** `rare-bastion-411718` · **Região:** `us-central1`
- **Cloud Run:** serviço `cpa-audit` (2Gi/2cpu, timeout 600, concurrency 1, max-instances 3,
  `--allow-unauthenticated` — a proteção é o Basic Auth na app).
- **GCS:** bucket `rare-bastion-411718-cpa-audit`. A service account do Cloud Run
  (`<projnum>-compute@developer.gserviceaccount.com`) tem `roles/storage.objectAdmin`.
- **Cloud Scheduler:** job `cpa-audit-refresh`, cron `0 */4 * * *` (America/Sao_Paulo),
  chama `GET /refresh?token=...`.

Fluxo de request:
```
GET /cpa.csv?from=&to=  --(Basic Auth)-->  cache GCS fresco (<CACHE_MAX_AGE_MIN)?
   sim -> serve do bucket (~1,6s)
   não -> fetch_report() loga+raspa ao vivo (~45s) -> grava no bucket -> serve
GET /refresh?token=     --(token)-->  raspa mês atual -> grava no bucket  (Scheduler 4/4h)
```

`CACHE_MAX_AGE_MIN` (300) deve ser **≥** o intervalo do Scheduler (240min) para os downloads
nunca caírem no fallback entre refreshes. Se mudar a cadência do Scheduler, reavalie esse valor.

---

## Convenções

- Código e comentários em **pt-BR**, estilo direto. Mantenha o padrão dos arquivos vizinhos.
- **Sem segredos no git.** Tudo sensível vai para arquivos `*.gitignored`; versione apenas
  os `*.example`. Para deploy, segredos vão em `env.deploy.yaml` (env vars simples — pode-se
  migrar para Secret Manager depois, se quiser endurecer).
- Mudou código/Dockerfile → `gcloud run deploy --source .`. Mudou só env var →
  `gcloud run services update --update-env-vars` (sem rebuild, mais rápido).

## Ideias de evolução (não feitas)
- Persistir `storage_state` no bucket para acelerar o cold start.
- Migrar credenciais para Secret Manager.
- Endpoint/param para varrer múltiplos meses; filtro `CPAAmount > 0`.
- Log/alerta quando uma chamada cair em relogin (sinal de sessão/Cloudflare).
