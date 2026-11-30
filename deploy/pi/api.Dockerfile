# openplot-api on the Raspberry Pi. Build context = repo root.
FROM python:3.14-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends libgomp1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app/ml

COPY ml/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Floor-plan OCR model (OpenThai 2.1, revision pinned in fetch_ocr.py) baked into the image.
# Own layer before the other sources, so most code changes reuse it.
COPY ml/fetch_ocr.py ml/plan_ocr.py ./
RUN python fetch_ocr.py && rm -rf models/ocr/OpenThai2.1-OCR-Text/.cache && chown -R 1000:1000 models/ocr

COPY ml/*.py ./
COPY ml/models/ ./models/

ENV PYTHONIOENCODING=utf-8 PYTHONUNBUFFERED=1

USER 1000:1000

CMD ["python", "api.py"]
