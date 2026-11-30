# openplot-api on the Raspberry Pi. Build context = repo root.
FROM python:3.14-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends libgomp1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app/ml

COPY ml/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY ml/*.py ./
COPY ml/models/ ./models/

ENV PYTHONIOENCODING=utf-8 PYTHONUNBUFFERED=1

USER 1000:1000

CMD ["python", "api.py"]
