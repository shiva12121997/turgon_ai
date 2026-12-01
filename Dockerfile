FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY sql/ ./sql/
COPY src/ ./src/
COPY tests/ ./tests/

ENV PYTHONUNBUFFERED=1

CMD ["python", "-m", "src.run_pipeline", "--auto-approve"]
