"""
Scraper BetMGM Affiliates - CPA Audit Report.

Loga no portal de afiliados (que fica atras do Cloudflare) usando um navegador
real via Playwright, navega ate o relatorio de CPA Audit e:
  1. intercepta a resposta da API `cpaAuditReport` que a propria pagina dispara; e
  2. tambem chama a API diretamente reusando a sessao/cookies autenticados.

Credenciais ficam no .env:
    login=...
    password=...

Uso:
    uv run main.py                       # datas = hoje
    uv run main.py --date-from 2606 --date-to 2606
    uv run main.py --headless            # roda sem janela
"""

from __future__ import annotations

import argparse
import calendar
import csv
import io
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import Response, TimeoutError as PWTimeout, sync_playwright

BASE = "https://affiliates.betmgmbrazilaffiliates.com.br/affiliates"
LOGIN_URL = f"{BASE}/Account/Login"
REPORT_PAGE = f"{BASE}/Earnings/CPAAudit"
REPORT_API = f"{BASE}//Earnings/cpaAuditReport"  # barra dupla = igual ao site

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36"
)

OUT_DIR = Path("output")
# Caminho do storage_state e configuravel (no Cloud Run o FS so e gravavel em /tmp).
STATE_FILE = Path(os.getenv("STATE_PATH", "storage_state.json"))


_HREF_ID = re.compile(r">([^<]+)<")
_HREF_URL = re.compile(r"href=([^>\s]+)")


def log(msg: str) -> None:
    print(f"[scrap] {msg}", flush=True)


def flatten(report: dict) -> list[dict]:
    """Transforma data: [[{Key,Value}, ...], ...] em lista de dicts limpos.

    O CustomerReferenceID vem como '<a href=/affiliates/Search/Customer/123>123</a>';
    extraimos o ID puro e guardamos a URL do cliente separada.
    """
    rows: list[dict] = []
    for raw_row in report.get("data", []):
        row: dict = {}
        for cell in raw_row:
            key = cell.get("Key")
            val = cell.get("Value")
            if isinstance(val, str) and "<a " in val:
                m_id = _HREF_ID.search(val)
                m_url = _HREF_URL.search(val)
                row[key] = m_id.group(1).strip() if m_id else val
                if m_url:
                    row[f"{key}_url"] = m_url.group(1)
            else:
                row[key] = val
        rows.append(row)
    return rows


def write_csv(rows: list[dict], path: Path) -> None:
    path.write_text(rows_to_csv(rows), encoding="utf-8-sig")


def rows_to_csv(rows: list[dict]) -> str:
    if not rows:
        return ""
    cols: list[str] = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols)
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def month_range(d: date | None = None) -> tuple[str, str]:
    """Retorna (dateFrom, dateTo) em DDMM cobrindo o mes inteiro de `d` (default hoje)."""
    d = d or date.today()
    last = calendar.monthrange(d.year, d.month)[1]
    return f"01{d.month:02d}", f"{last:02d}{d.month:02d}"


def fetch_report(date_from: str, date_to: str, headless: bool = True) -> dict | str:
    """Loga (ou reusa sessao), chama a API de CPA Audit e devolve o corpo cru."""
    load_dotenv()
    login = os.getenv("login")
    password = os.getenv("password")
    if not login or not password:
        raise RuntimeError("defina 'login' e 'password' no .env")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
        )
        ctx_kwargs: dict = {
            "user_agent": UA,
            "locale": "pt-BR",
            "viewport": {"width": 1366, "height": 900},
        }
        if STATE_FILE.exists():
            ctx_kwargs["storage_state"] = str(STATE_FILE)
        context = browser.new_context(**ctx_kwargs)
        page = context.new_page()

        need_login = True
        if STATE_FILE.exists():
            page.goto(REPORT_PAGE, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(2_000)
            if "Account/Login" not in page.url:
                log("sessao reutilizada")
                need_login = False
        if need_login:
            do_login(page, login, password)

        page.goto(REPORT_PAGE, wait_until="networkidle", timeout=60_000)
        page.wait_for_timeout(2_000)
        context.storage_state(path=str(STATE_FILE))

        url = f"{REPORT_API}?dateFrom={date_from}&dateTo={date_to}"
        log(f"chamando API: {url}")
        resp = context.request.get(
            url,
            headers={
                "accept": "application/json, text/javascript, */*; q=0.01",
                "content-type": "application/json; charset=utf-8",
                "x-requested-with": "XMLHttpRequest",
                "referer": REPORT_PAGE,
            },
        )
        try:
            body = resp.json()
        except Exception:
            body = resp.text()
        browser.close()
        return body


def do_login(page, login: str, password: str) -> None:
    log(f"abrindo pagina de login: {LOGIN_URL}")
    page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60_000)

    # Cloudflare pode interpor um desafio; espera a pagina assentar.
    page.wait_for_timeout(3_000)

    # Campos do form de login ASP.NET MVC (detecta de forma robusta).
    user_sel = (
        "input[name='UserName'], input[name='Username'], input[name='username'], "
        "input[type='email'], input[type='text']:visible"
    )
    pass_sel = "input[type='password']:visible, input[name='Password']"

    log("preenchendo credenciais")
    page.wait_for_selector(user_sel, timeout=30_000)
    page.fill(user_sel, login)
    page.fill(pass_sel, password)

    submit_sel = (
        "button[type='submit'], input[type='submit'], "
        "button:has-text('Login'), button:has-text('Entrar')"
    )
    log("submetendo login")
    page.click(submit_sel)

    # Aguarda sair da pagina de login.
    try:
        page.wait_for_url(lambda u: "Account/Login" not in u, timeout=30_000)
    except PWTimeout:
        log("AVISO: ainda na pagina de login - credenciais ou Cloudflare podem ter falhado")
    page.wait_for_timeout(2_000)
    log(f"pos-login, url atual: {page.url}")


def parse_args() -> argparse.Namespace:
    # Formato da API = DDMM. Default = mes corrente inteiro (01<mm> ate <ultimo><mm>),
    # que e o intervalo que retorna todos os registros do mes.
    today = date.today()
    last = calendar.monthrange(today.year, today.month)[1]
    def_from = f"01{today.month:02d}"
    def_to = f"{last:02d}{today.month:02d}"

    p = argparse.ArgumentParser(description="Scraper CPA Audit BetMGM Affiliates")
    p.add_argument("--date-from", default=def_from, help="dateFrom no formato DDMM (ex.: 0106)")
    p.add_argument("--date-to", default=def_to, help="dateTo no formato DDMM (ex.: 3006)")
    p.add_argument("--headless", action="store_true", help="rodar sem janela do navegador")
    p.add_argument(
        "--probe",
        action="store_true",
        help="testar varios formatos de data para descobrir qual retorna dados",
    )
    return p.parse_args()


def main() -> int:
    load_dotenv()
    login = os.getenv("login")
    password = os.getenv("password")
    if not login or not password:
        log("ERRO: defina 'login' e 'password' no .env")
        return 1

    args = parse_args()
    OUT_DIR.mkdir(exist_ok=True)

    captured: list[dict] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=args.headless,
            args=["--disable-blink-features=AutomationControlled"],
        )
        ctx_kwargs = {
            "user_agent": UA,
            "locale": "pt-BR",
            "viewport": {"width": 1366, "height": 900},
        }
        if STATE_FILE.exists():
            ctx_kwargs["storage_state"] = str(STATE_FILE)
        context = browser.new_context(**ctx_kwargs)
        page = context.new_page()

        # ---- interceptacao da resposta do relatorio ----
        def on_response(resp: Response) -> None:
            if "cpaAuditReport" in resp.url:
                log(f"INTERCEPTADO {resp.status}: {resp.url}")
                try:
                    body = resp.json()
                except Exception:
                    body = resp.text()
                captured.append({"url": resp.url, "status": resp.status, "body": body})

        page.on("response", on_response)

        # Login (reusa sessao salva se valida).
        need_login = True
        if STATE_FILE.exists():
            page.goto(REPORT_PAGE, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(2_000)
            if "Account/Login" not in page.url:
                log("sessao reutilizada do storage_state.json")
                need_login = False
        if need_login:
            do_login(page, login, password)

        # Navega ate a pagina do relatorio (dispara o XHR cpaAuditReport).
        log(f"abrindo relatorio: {REPORT_PAGE}")
        page.goto(REPORT_PAGE, wait_until="networkidle", timeout=60_000)
        page.wait_for_timeout(3_000)

        # Salva a sessao para proximas execucoes.
        context.storage_state(path=str(STATE_FILE))

        def call_api(date_from: str, date_to: str) -> dict | str:
            url = f"{REPORT_API}?dateFrom={date_from}&dateTo={date_to}"
            resp = context.request.get(
                url,
                headers={
                    "accept": "application/json, text/javascript, */*; q=0.01",
                    "content-type": "application/json; charset=utf-8",
                    "x-requested-with": "XMLHttpRequest",
                    "referer": REPORT_PAGE,
                },
            )
            try:
                return resp.json()
            except Exception:
                return resp.text()

        # ---- modo probe: descobre qual formato de data retorna dados ----
        if args.probe:
            log("modo probe: testando formatos/intervalos de data")
            # (dateFrom, dateTo)
            pairs = [
                ("2606", "2606"),
                ("0106", "3006"),  # mes 06 inteiro, se DDMM
                ("0106", "0206"),
                ("0105", "0206"),
                ("2605", "2606"),
                ("0206", "0306"),
                ("2606", "0207"),
                ("01062026", "30062026"),  # DDMMYYYY
                ("2026-06-01", "2026-06-30"),  # ISO
                ("01-06-2026", "30-06-2026"),
            ]
            for df, dt in pairs:
                body = call_api(df, dt)
                n = len(body.get("data", [])) if isinstance(body, dict) else -1
                log(f"  from={df!r:14} to={dt!r:14} -> {n} linha(s)")
            browser.close()
            return 0

        # ---- chamada direta da API reusando a sessao autenticada ----
        log(f"chamando API: dateFrom={args.date_from} dateTo={args.date_to}")
        direct_body = call_api(args.date_from, args.date_to)
        browser.close()

    # ---- saida ----
    ts = f"{args.date_from}_{args.date_to}"
    raw_path = OUT_DIR / f"cpaAuditReport_{ts}.json"
    raw_path.write_text(
        json.dumps(direct_body, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    log(f"resposta crua salva em {raw_path}")

    if not isinstance(direct_body, dict):
        log(f"AVISO: resposta nao-JSON. Preview: {str(direct_body)[:400]}")
        return 1

    rows = flatten(direct_body)
    log(f"{len(rows)} linha(s) extraida(s)")

    if rows:
        clean_path = OUT_DIR / f"cpaAudit_{ts}.json"
        clean_path.write_text(
            json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        csv_path = OUT_DIR / f"cpaAudit_{ts}.csv"
        write_csv(rows, csv_path)
        log(f"JSON limpo: {clean_path}")
        log(f"CSV:        {csv_path}")

        total_cpa = sum(r.get("CPAAmount", 0) or 0 for r in rows)
        clientes = {r.get("CustomerReferenceID") for r in rows}
        log(f"resumo: {len(clientes)} cliente(s), CPA total = {total_cpa}")
    else:
        log("relatorio sem linhas para esse intervalo (tente --probe ou outras datas)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
