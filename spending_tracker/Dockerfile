FROM python:3.12-alpine

WORKDIR /app
COPY app/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ .

# Keys and bank data live in /data, which Home Assistant keeps between restarts
ENV DATA_DIR=/data HOST=0.0.0.0 PYTHONUNBUFFERED=1
CMD ["python", "app.py"]
