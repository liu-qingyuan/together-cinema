# Compatibility and known limits

- Mac/desktop Chrome, iPhone/iPad Safari and other devices differ in H.265, native fullscreen, subtitle and autoplay behavior. Prefer stage fullscreen to preserve PGS overlays; OS picture-in-picture cannot be assumed to carry custom overlays.
- Android Quark: a user reported a black rectangle obscuring the upper half of video and the play icon. Standard mobile-viewport Chromium tests pass; a CSS-inset-unavailable experiment produces a different failure. Root cause is not confirmed and no blind compatibility patch is shipped. Compare with another browser and supply the original media page URL/Quark version privately when reproducing. Do not advertise this as fixed.
- Browser background tabs, network jitter and autoplay restrictions can delay sync until a user gesture.
- Generic extraction cannot support every site. DRM, login, CAPTCHA and some browser redirects are unsupported. Direct mode requires every viewer to reach the original source; relay consumes per-viewer egress.
- Unsupported subtitle/codecs may not be selectable or playable. MKV container support is not universal browser decode support.
- The room library shows each film's format label (for example `H.265 · 1080p · AAC`) and marks films that “may not play on this device” using the browser's `MediaCapabilities.decodingInfo()` (`canPlayType` where that API is missing). This is the browser's own prediction, checked only on local desktop Chrome with synthetic media; it is not a guarantee that a film plays or fails on Safari or real phones. Files the server cannot read show no label and no mark.

Release validation must distinguish host unit tests, real Docker builds, desktop browser emulation and real physical devices. See the [historical Alpha validation](history/validation.md) for its dated results, and the [current code map](code-map.md) for regression entry points.
