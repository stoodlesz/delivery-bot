# Runs the delivery bot in a container. The bot only makes outgoing connections
# (Telegram, Gmail, Outlook), so the container needs no open ports.
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    DATA_DIR=/data

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py ./

CMD ["python", "bot.py"]
