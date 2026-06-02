# Imagem oficial do Playwright: ja vem com Chromium + libs do sistema.
FROM mcr.microsoft.com/playwright/python:v1.60.0-noble

WORKDIR /app

# Dependencias Python (sem precisar de uv no container).
RUN pip install --no-cache-dir "playwright==1.60.0" "python-dotenv==1.2.2" "google-cloud-storage==2.18.2"

COPY main.py server.py ./

# Cloud Run injeta PORT (8080). Storage_state vai pra /tmp (unico FS gravavel).
ENV PORT=8080 \
    STATE_PATH=/tmp/storage_state.json \
    PYTHONUNBUFFERED=1

EXPOSE 8080
CMD ["python", "server.py"]
