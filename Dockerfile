FROM python:3.12-slim

# ffmpeg لفصل/تحويل الصوت، وca-certificates لاتصالات HTTPS
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .
COPY static ./static

# مستخدم غير جذري
RUN useradd --create-home appuser && chown -R appuser /app
USER appuser

# Render يمرر المنفذ في $PORT
ENV PORT=8000
EXPOSE 8000
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT}"]
