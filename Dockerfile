FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg icecast2 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py run.sh icecast-render.xml ./
RUN chmod +x run.sh
ENV ICECAST_URL=icecast://source:sumberKu123@127.0.0.1:10000/bmkg.mp3
EXPOSE 10000
CMD ["./run.sh"]
