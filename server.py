"""
Servidor do CPA Audit: serve o CSV ja pronto de um bucket (rapido) e, como
fallback, loga ao vivo quando o cache esta velho/ausente.

Rodar local:
    uv run server.py            # sobe em http://localhost:8000

Endpoints:
    GET /                       -> CSV do DIA ATUAL (cache -> fallback live)
    GET /cpa.csv                -> idem
    GET /cpa.csv?from=0106&to=3006   -> intervalo custom (DDMM, ex.: mes todo)
    GET /refresh?token=...      -> forca raspagem do mes atual e grava no bucket
                                   (chamado de hora em hora pelo Cloud Scheduler)

Variaveis de ambiente:
    BASIC_AUTH_USER / BASIC_AUTH_PASS   -> protege os downloads (Basic Auth)
    BUCKET                              -> nome do bucket GCS para cache (opcional)
    CACHE_MAX_AGE_MIN                   -> idade max do cache antes do fallback (default 90)
    REFRESH_TOKEN                       -> token exigido no /refresh
"""

from __future__ import annotations

import base64
import os
import threading
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from main import fetch_report, flatten, rows_to_csv

PORT = int(os.getenv("PORT", "8000"))  # Cloud Run injeta PORT=8080
_lock = threading.Lock()  # 1 scrape por vez (Playwright nao curte concorrencia)

AUTH_USER = os.getenv("BASIC_AUTH_USER")
AUTH_PASS = os.getenv("BASIC_AUTH_PASS")

BUCKET = os.getenv("BUCKET")
CACHE_MAX_AGE_MIN = int(os.getenv("CACHE_MAX_AGE_MIN", "90"))
REFRESH_TOKEN = os.getenv("REFRESH_TOKEN")

BOM = "﻿"

# Cliente GCS preguicoso (so cria se BUCKET estiver setado).
_gcs_bucket = None
if BUCKET:
    from google.cloud import storage  # type: ignore

    _gcs_bucket = storage.Client().bucket(BUCKET)


def _today_ddmm() -> str:
    t = date.today()
    return f"{t.day:02d}{t.month:02d}"


def month_ddmm() -> tuple[str, str]:
    """DDMM do mes corrente: (01<mm>, 30/31<mm>)."""
    import calendar

    t = date.today()
    last = calendar.monthrange(t.year, t.month)[1]
    return f"01{t.month:02d}", f"{last:02d}{t.month:02d}"


def cache_key(date_from: str, date_to: str) -> str:
    return f"cpa_{date_from}_{date_to}.csv"


def build_csv(date_from: str, date_to: str) -> bytes:
    """Loga ao vivo, raspa e devolve o CSV (bytes, com BOM)."""
    with _lock:
        body = fetch_report(date_from, date_to, headless=True)
    if not isinstance(body, dict):
        raise RuntimeError(f"resposta nao-JSON: {str(body)[:200]}")
    rows = flatten(body)
    print(f"[scrape] {len(rows)} linhas para {date_from}-{date_to}")
    return (BOM + rows_to_csv(rows)).encode("utf-8")


def cache_get(key: str) -> tuple[bytes, float] | None:
    """Retorna (bytes, idade_em_min) do bucket, ou None se nao existir."""
    if not _gcs_bucket:
        return None
    blob = _gcs_bucket.get_blob(key)
    if not blob:
        return None
    age_min = (datetime.now(timezone.utc) - blob.updated).total_seconds() / 60
    return blob.download_as_bytes(), age_min


def cache_put(key: str, data: bytes) -> None:
    if not _gcs_bucket:
        return
    blob = _gcs_bucket.blob(key)
    blob.upload_from_string(data, content_type="text/csv; charset=utf-8")
    print(f"[cache] gravado gs://{BUCKET}/{key} ({len(data)} bytes)")


def get_csv(date_from: str, date_to: str, max_age_min: float | None = None) -> tuple[bytes, str]:
    """CSV servindo do cache se fresco; senao raspa ao vivo, grava e devolve.

    Retorna (bytes, origem) onde origem e 'cache' ou 'live'.
    """
    key = cache_key(date_from, date_to)
    limit = CACHE_MAX_AGE_MIN if max_age_min is None else max_age_min
    cached = cache_get(key)
    if cached and cached[1] <= limit:
        print(f"[cache] HIT {key} (idade {cached[1]:.0f}min <= {limit}min)")
        return cached[0], "cache"
    data = build_csv(date_from, date_to)
    cache_put(key, data)
    return data, "live"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _check_auth(self) -> bool:
        if not AUTH_USER:
            return True
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            try:
                user, _, pwd = base64.b64decode(header[6:]).decode("utf-8").partition(":")
                if user == AUTH_USER and pwd == AUTH_PASS:
                    return True
            except Exception:
                pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="CPA Audit"')
        self.end_headers()
        self.wfile.write(b"autenticacao necessaria")
        return False

    def _send_csv(self, data: bytes, fname: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)

        # /refresh: chamado pelo Cloud Scheduler. Autentica por token (nao por Basic Auth).
        if parsed.path == "/refresh":
            token = qs.get("token", [""])[0]
            if REFRESH_TOKEN and token != REFRESH_TOKEN:
                self.send_error(403, "token invalido")
                return
            df = qs.get("from", [None])[0]
            dt = qs.get("to", [None])[0]
            if not df or not dt:
                df, dt = month_ddmm()
            try:
                data = build_csv(df, dt)
                cache_put(cache_key(df, dt), data)
            except Exception as e:
                self.send_error(500, f"erro no refresh: {e}")
                print(f"[refresh] ERRO: {e}")
                return
            msg = f"refresh OK {df}-{dt}: {len(data)} bytes\n".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)
            return

        if not self._check_auth():
            return
        if parsed.path == "/favicon.ico":
            self.send_error(404)
            return

        date_from = qs.get("from", [_today_ddmm()])[0]
        date_to = qs.get("to", [_today_ddmm()])[0]
        # ?fresh=1 ignora o cache e forca raspagem ao vivo.
        max_age = 0 if qs.get("fresh", ["0"])[0] == "1" else None

        print(f"[server] pedido from={date_from} to={date_to}")
        try:
            data, origem = get_csv(date_from, date_to, max_age_min=max_age)
        except Exception as e:
            self.send_error(500, f"erro: {e}")
            print(f"[server] ERRO: {e}")
            return

        self._send_csv(data, f"cpa_audit_{date_from}_{date_to}.csv")
        print(f"[server] OK ({origem}) {len(data)} bytes")


def main() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"Servidor no ar na porta {PORT}.  Local: http://localhost:{PORT}/")
    print(f"Basic Auth: {'ATIVA' if AUTH_USER else 'desativada'} | "
          f"Cache: {'gs://' + BUCKET if BUCKET else 'desativado'} "
          f"(max {CACHE_MAX_AGE_MIN}min)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nencerrando...")
        server.shutdown()


if __name__ == "__main__":
    main()
