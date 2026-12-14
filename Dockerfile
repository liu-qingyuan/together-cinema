FROM python:3.13-slim
WORKDIR /app
# Debian's full ffmpeg pulls in Mesa's GPU stack. ffmpeg/ffprobe never load the software
# rasterizer (libgallium), LLVM or Z3, or the Mesa GLX/GBM plugins that link them, so those
# files go in the same layer; the build fails if ffmpeg or ffprobe would miss a library.
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources && apt-get update && apt-get install -y --no-install-recommends ffmpeg \
 && rm -f /usr/lib/*-linux-gnu/libLLVM*.so* /usr/lib/*-linux-gnu/libgallium-*.so /usr/lib/*-linux-gnu/libz3.so* \
    /usr/lib/*-linux-gnu/libGLX_mesa.so* /usr/lib/*-linux-gnu/libGLX_indirect.so* /usr/lib/*-linux-gnu/gbm/dri_gbm.so \
 && ! ldd /usr/bin/ffmpeg /usr/bin/ffprobe | grep 'not found' \
 && rm -rf /var/lib/apt/lists/*
RUN mkdir -p /data/media /data/subtitles /data/conversions /data/incoming && chown -R 10001:10001 /data
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY cinema ./cinema
COPY web/index.html web/admin.html ./web/
COPY web/help ./web/help
COPY web/assets ./web/assets
RUN chmod -R a+rX /app/cinema /app/web
USER 10001:10001
EXPOSE 8080
CMD ["python", "-m", "cinema.server"]
