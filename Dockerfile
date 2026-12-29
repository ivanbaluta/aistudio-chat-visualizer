FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

COPY read_chats.py server.py storage.py backups.py ./
COPY static/ ./static/

EXPOSE 5000

ENV FLASK_RUN_HOST=0.0.0.0

CMD ["python", "server.py"]
