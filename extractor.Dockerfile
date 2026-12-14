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
# The only Node: yt-dlp's YouTube JS runtime (--js-runtimes node:/usr/local/bin/node).
RUN python -c "import urllib.request,hashlib,tarfile,io,shutil,os,platform; arch={'x86_64':'x64','aarch64':'arm64'}[platform.machine()]; sums={'x64':'cdeb8670a0c81f51b4dc4ac61919f9b1ad917b304bf8221eb939570663d240f8','arm64':'2babb9eb5264860d540849f4b064a6fbdebcdc323657d9d382ce23d313fd5e09'}; name='node-v22.23.5-linux-'+arch; b=urllib.request.urlopen('https://nodejs.org/dist/v22.23.5/'+name+'.tar.xz').read(); assert hashlib.sha256(b).hexdigest()==sums[arch]; t=tarfile.open(fileobj=io.BytesIO(b),mode='r:xz'); shutil.copyfileobj(t.extractfile(name+'/bin/node'),open('/usr/local/bin/node','wb')); os.chmod('/usr/local/bin/node',0o755)"
COPY cinema /app/cinema
RUN chmod -R a+rX /app/cinema
# Last layer: a yt-dlp bump rebuilds only this.
RUN pip install --no-cache-dir yt-dlp==2026.12.12 yt-dlp-ejs==0.9.0
ENV PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
ENTRYPOINT ["python","-m","cinema.extractor"]
