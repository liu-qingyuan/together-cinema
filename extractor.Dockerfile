FROM python:3.13-slim
USER 0
WORKDIR /app
# Debian's headless shell, driven over CDP by cinema/browser_resolver.py. Chromium runs with
# --disable-gpu --disable-software-rasterizer, so the Vulkan/SwiftShader files are never loaded.
# Likewise Mesa's drivers (gallium, plus the LLVM and z3 they link): Chromium links only libgbm,
# which dlopens dri_gbm.so for a GPU device it never opens. The ldd check fails the build if a
# Debian update makes Chromium link anything deleted here.
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources && apt-get update && apt-get install -y --no-install-recommends chromium-headless-shell libatomic1 && rm -rf /var/lib/apt/lists/* && cd /usr/lib/chromium && rm libVkLayer_khronos_validation.so libvk_swiftshader.so vk_swiftshader_icd.json libVkICD_mock_icd.so && cd /usr/lib/*-linux-gnu && rm libLLVM.so.19.1 libLLVM-19.so libgallium-*.so libz3.so.4 gbm/dri_gbm.so libGLX_mesa.so.0* libGLX_indirect.so.0 && ! ldd /usr/lib/chromium/chromium-headless-shell | grep 'not found'
RUN pip install --no-cache-dir aiohttp==3.14.5
# yt-dlp's YouTube JS runtime (--js-runtimes quickjs:/usr/local/bin/qjs): static QuickJS-ng, see docs/evidence/quickjs-eval.json.
RUN python -c "import urllib.request,hashlib,os,platform; arch=platform.machine(); sums={'x86_64':'85ded23b9fabe8c1644fc40a8d2bbdd71157affcbd807359c618cc717ee24d7d','aarch64':'2c005c7171424a598d31c53c8dc4a0ae2e4958eb6fbb37908c885a307c78187c'}; b=urllib.request.urlopen('https://github.com/quickjs-ng/quickjs/releases/download/v0.18.0/qjs-linux-'+arch).read(); assert hashlib.sha256(b).hexdigest()==sums[arch]; open('/usr/local/bin/qjs','wb').write(b); os.chmod('/usr/local/bin/qjs',0o755)"
COPY cinema /app/cinema
RUN chmod -R a+rX /app/cinema
# Last layer: a yt-dlp bump rebuilds only this.
RUN pip install --no-cache-dir yt-dlp==2026.12.12 yt-dlp-ejs==0.9.0
ENV PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
ENTRYPOINT ["python","-m","cinema.extractor"]
