# Viewer interface screenshots

The twelve WebPs are photographs of the running UI (six per language).
The existing entry card is unchanged. Library shows the Local | Online
switch on its Local side; Direct and Relay show the Online side's URL form; Upload shows a real, throttled local demo transfer and its
ETA. Voice shows the night-mode controls, without joining a call.

To refresh the changed panels, run `python -m scripts.capture_site_shots --only site` from
the repository root with the app dependencies, Chrome, Playwright, ffmpeg and
cwebp installed. It uses a fresh local server and temporary media directory per
language, not a production library. The files, room code and unsubmitted
media.example.org URL are demo content. Upload speed/ETA are examples, not a
speed guarantee. Each homepage links its own language’s full-size images.

The feature sections (timed comments, subtitles, online video, voice, site
settings) do not use this folder: `build.py` copies their `en-*`/`zh-CN-*`
images from `docs/showcase/`, the same real-UI captures the READMEs show.
