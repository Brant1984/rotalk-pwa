# ROtalk(로톡) Android PWA — 단독 실행 이미지
# 빌드: docker build -t rotalk-pwa .
# 실행: docker run -p 8080:8080 -v rotalk-data:/data rotalk-pwa
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PORT=8080 \
    DATA_DIR=/data

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY server.py stickers.py ./
COPY static ./static

RUN mkdir -p /data
VOLUME ["/data"]
EXPOSE 8080

CMD ["python", "server.py"]
