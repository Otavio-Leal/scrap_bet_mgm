#!/bin/bash
# Duplo-clique neste arquivo: sobe o servidor e abre o navegador no link de download.
cd "$(dirname "$0")"
( sleep 2 && open "http://localhost:8000/" ) &
uv run server.py
