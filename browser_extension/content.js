/**
 * TurboIDM Classic Floating "Download this video" Panel & Instant Quality Dropdown
 * Universal Any-Site Detector (YouTube, Dailymotion, Facebook, Instagram, TikTok,
 * Vimeo, X/Twitter, Reddit, Twitch, Shadow DOM players, cross-origin iframes,
 * and ANY custom HTML5 / HLS .m3u8 / DASH .mpd video site — just like Real IDM!).
 */

(function () {
  const IS_TOP_FRAME = window === window.top;
  const HOST_ID = "turboidm-video-panel-host";

  // ---------------------------------------------------------------------------
  // Shared Helpers (used in both Top Frame and Embedded Video Iframes)
  // ---------------------------------------------------------------------------
  let invalidated = false;

  function isExtensionContextValid() {
    if (invalidated) return false;
    try {
      return Boolean(typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.id);
    } catch (_) {
      return false;
    }
  }

  /** Recursively collect all <video> elements across Light DOM + open Shadow Roots. */
  function queryAllVideosDeep(root, maxDepth = 6) {
    const out = [];
    const visited = new Set();

    function walk(node, depth) {
      if (!node || depth > maxDepth || visited.has(node)) return;
      visited.add(node);
      try {
        const vids = node.querySelectorAll ? node.querySelectorAll("video") : [];
        for (const v of vids) out.push(v);
        const all = node.querySelectorAll ? node.querySelectorAll("*") : [];
        for (const el of all) {
          if (el.shadowRoot) {
            walk(el.shadowRoot, depth + 1);
          }
        }
      } catch (_) {}
    }

    walk(root || document, 0);
    return out;
  }

  const TERABOX_HOST_RE =
    /(?:^|\.)(?:terabox|teraboxapp|1024terabox|1024tera|1024box|1024-terabox|tera1024box|freeterabox|teraboxfree|teraboxlite|4funbox|mirrobox|nephobox|momerybox|tibibox|gibibox|pebibox|teraboxlink|teraboxshare|terasharelink|terasharefile|terafileshare|dubox|bestclouddrive)\.[a-z]+$|fancybox\.in$/i;

  function isTeraBoxHost() {
    return TERABOX_HOST_RE.test(window.location.hostname || "");
  }

  function cleanPageTitle() {
    if (isTeraBoxHost()) {
      const selectors = [
        ".is-active .file-name",
        ".selected .file-name",
        ".active .file-name",
        ".video-title",
        ".file-item.active",
        "[class*='active'] [title]",
        "[class*='select'] [title]"
      ];
      for (const sel of selectors) {
        try {
          const el = document.querySelector(sel);
          const raw = ((el && (el.getAttribute("title") || el.textContent)) || "").trim();
          if (raw && raw.length >= 3 && !/^(1024GB|TeraBox|All content)$/i.test(raw)) {
            return raw.replace(/\.(mp4|mkv|webm|mov|avi|flv|m4v|ts)$/i, "").trim() || raw;
          }
        } catch (_) {}
      }
    }
    let t = (document.title || "Video").trim();
    t = t.replace(/^\(\d+\)\s*/, "");
    t = t.replace(
      /\s*[-|\u2013\u2014]\s*(YouTube|Dailymotion|Vimeo|Facebook|Twitch|TikTok|Instagram|X|Twitter|Share Files Online.*|TeraBox.*|1024GB.*).*$/i,
      ""
    );
    if (/^1024GB\s+Cloud\s+Storage$/i.test(t)) {
      return "TeraBox_Video";
    }
    return t || "Video";
  }

  function formatBytesJS(bytes) {
    const b = Number(bytes || 0);
    if (!b || b <= 0) return "";
    if (b >= 1024 * 1024 * 1024) return `${(b / (1024 * 1024 * 1024)).toFixed(2)} GB`;
    if (b >= 1024 * 1024) return `${(b / (1024 * 1024)).toFixed(2)} MB`;
    if (b >= 1024) return `${(b / (1024 * 1024)).toFixed(1)} KB`;
    return `${b} B`;
  }

  function isHlsOrDashUrlJS(urlStr) {
    if (!urlStr) return false;
    return (
      /\.(m3u8|mpd)(?:$|[?#&])/i.test(urlStr) ||
      /\/share\/streaming/i.test(urlStr) ||
      /[?&](?:type|format|mime)=[^&#]*(?:m3u8|mpegurl|mpd)/i.test(urlStr)
    );
  }

  function collectDirectDomStreams(titleOverride) {
    const list = [];
    const seen = new Set();
    const title = titleOverride || cleanPageTitle();
    const videos = queryAllVideosDeep(document);
    for (const v of videos) {
      const srcs = [];
      if (v.currentSrc) srcs.push(v.currentSrc);
      if (v.src) srcs.push(v.src);
      for (const s of v.querySelectorAll("source")) {
        if (s.src) srcs.push(s.src);
      }
      for (const src of srcs) {
        if (!src || !src.startsWith("http") || src.startsWith("blob:") || seen.has(src)) {
          continue;
        }
        seen.add(src);
        const cleanPath = src.split("?")[0].split("#")[0];
        const extMatch = cleanPath.match(/\.([a-z0-9]{2,5})$/i);
        const isStream = isHlsOrDashUrlJS(src);
        const rawExt = isStream ? "m3u8" : extMatch ? extMatch[1].toLowerCase() : "mp4";
        const ext = isStream ? "mp4" : rawExt;
        const height = v.videoHeight || 0;
        const qualityText =
          height >= 720
            ? `${height}p HD`
            : height > 0
              ? `${height}p`
              : isStream
                ? "HLS Stream"
                : "Direct";
        list.push({
          format_id: isStream ? "__stream__" : "__direct__",
          direct_src_only: src,
          filename: `${title}.${ext}`,
          ext,
          resolution: qualityText,
          filesize: 0,
          filesize_str: "",
          is_audio_only: false,
          idm_label: `${ext.toUpperCase()} file, quality ${qualityText}`,
          referer: window.location.href
        });
      }
    }
    return list;
  }

  // ---------------------------------------------------------------------------
  // SUB-FRAME MODE (Cross-Origin Embedded Video Players: Dailymotion, Vimeo,
  // Drama/Movie/Anime Embeds, JWPlayer, etc.)
  // Never renders a clipped duplicate bar inside an iframe — instead reports
  // live <video> elements & playback events cleanly to the top frame!
  // ---------------------------------------------------------------------------
  if (!IS_TOP_FRAME) {
    let subPollTimer = null;
    let lastReportKey = "";

    function teardownSubFrame() {
      invalidated = true;
      if (subPollTimer) {
        clearInterval(subPollTimer);
        subPollTimer = null;
      }
      document.removeEventListener("play", onSubPlayEvent, true);
      document.removeEventListener("playing", onSubPlayEvent, true);
      document.removeEventListener("loadedmetadata", onSubPlayEvent, true);
    }

    function reportIframeVideos(force = false) {
      if (!isExtensionContextValid()) {
        teardownSubFrame();
        return;
      }
      const videos = queryAllVideosDeep(document);
      let best = null;
      let bestScore = -1;
      for (const v of videos) {
        const r = v.getBoundingClientRect();
        const isPlaying = !v.paused && !v.ended && v.readyState >= 2;
        if (!isPlaying && (r.width < 140 || r.height < 80)) continue;
        const score = (isPlaying ? 1e9 : 0) + r.width * r.height + (v.readyState || 0) * 1000;
        if (score > bestScore) {
          bestScore = score;
          best = v;
        }
      }
      if (!best) return;

      const r = best.getBoundingClientRect();
      const isPlaying = !best.paused && !best.ended && best.readyState >= 2;
      const directStreams = collectDirectDomStreams("");
      const key = `${window.location.href}|${isPlaying ? 1 : 0}|${directStreams.length}|${Math.round(r.width)}x${Math.round(r.height)}`;
      if (!force && key === lastReportKey) return;
      lastReportKey = key;

      try {
        chrome.runtime.sendMessage(
          {
            type: "IFRAME_VIDEO_DETECTED",
            frameUrl: window.location.href,
            title: cleanPageTitle(),
            directStreams,
            playing: isPlaying,
            width: Math.round(r.width),
            height: Math.round(r.height)
          },
          () => {
            if (chrome.runtime.lastError) {
              // Ignore benign wake errors; only teardown if context actually invalidated
              if (!isExtensionContextValid()) teardownSubFrame();
            }
          }
        );
      } catch (_) {
        teardownSubFrame();
      }
    }

    function onSubPlayEvent(e) {
      if (e && e.target && e.target.tagName === "VIDEO") {
        reportIframeVideos(true);
      }
    }

    document.addEventListener("play", onSubPlayEvent, true);
    document.addEventListener("playing", onSubPlayEvent, true);
    document.addEventListener("loadedmetadata", onSubPlayEvent, true);

    setTimeout(() => reportIframeVideos(false), 700);
    subPollTimer = setInterval(() => reportIframeVideos(false), 2000);
    return;
  }

  // ---------------------------------------------------------------------------
  // TOP-FRAME MODE (Classic IDM Floating Video Bar + Dark Numbered Dropdown)
  // ---------------------------------------------------------------------------
  let dismissedForUrl = "";
  let currentUrl = "";
  let cachedFormatsUrl = "";
  let cachedVideoData = null; // { title, formats: [...], sourceUrl }
  let isFetching = false;
  let lastError = "";
  let isOffline = false;
  let dropdownOpen = false;
  let helpOpen = false;
  let barEnabled = true;

  // Live network-sniffed media & iframe video reports pushed from background.js
  let tabSniffedMedia = [];
  let tabIframeVideos = [];

  let hostEl = null;
  let shadow = null;
  let tabBtn = null;
  let tabTextEl = null;
  let dropdownEl = null;
  let helpBoxEl = null;
  let pollTimer = null;
  let initTimer = null;

  // Classic IDM-style free drag state (move the floating bar in ANY direction!)
  let hasCustomPos = false;
  let customLeft = 0;
  let customTop = 0;
  let isDragging = false;
  let suppressNextClick = false;
  let dragStartX = 0;
  let dragStartY = 0;
  let dragOrigLeft = 0;
  let dragOrigTop = 0;

  const KNOWN_VIDEO_IFRAME_RE =
    /dailymotion\.com|dai\.ly|vimeo\.com|youtube\.com\/embed|youtube-nocookie\.com|youtu\.be|twitch\.tv|kick\.com|rumble\.com|facebook\.com\/plugins\/video|streamable\.com|ok\.ru\/videoembed|vk\.com\/video_ext|bilibili\.com|jwplayer|vidcloud|megacloud|streamtape|dood|mixdrop|filemoon|mp4upload|voe\.sx|embed|player/i;

  function onDocClick() {
    if (dropdownOpen) closeDropdown();
    if (helpOpen && helpBoxEl) {
      helpOpen = false;
      helpBoxEl.classList.remove("visible");
    }
  }

  function onDocKeydown(e) {
    if (e.key === "Escape") {
      closeDropdown();
      helpOpen = false;
      if (helpBoxEl) helpBoxEl.classList.remove("visible");
    }
  }

  function onYtNavigate() {
    if (!isExtensionContextValid()) {
      teardownInvalidated();
      return;
    }
    setTimeout(evaluate, 450);
  }

  function onMediaEvent(e) {
    if (!isExtensionContextValid()) {
      teardownInvalidated();
      return;
    }
    if (e && e.target && e.target.tagName === "VIDEO") {
      evaluate();
    }
  }

  function getActiveTeraBoxFid() {
    if (!isTeraBoxHost()) return "";
    for (const m of tabSniffedMedia) {
      if (m && m.url && /\/share\/streaming/i.test(m.url)) {
        try {
          const fid = new URL(m.url).searchParams.get("fid") || "";
          if (fid) return fid;
        } catch (_) {}
      }
    }
    return "";
  }

  function getCurrentStateKey() {
    const fid = getActiveTeraBoxFid();
    return fid ? `${window.location.href}#fid=${fid}` : window.location.href;
  }

  function onRuntimeMessage(msg) {
    if (!isExtensionContextValid()) {
      teardownInvalidated();
      return;
    }
    if (msg && msg.type === "TAB_MEDIA_DETECTED") {
      const prevKey = getCurrentStateKey();
      if (Array.isArray(msg.media)) tabSniffedMedia = msg.media;
      if (Array.isArray(msg.iframes)) tabIframeVideos = msg.iframes;
      const nextKey = getCurrentStateKey();
      evaluate();
      // If TeraBox stream `fid` just appeared or changed (e.g. user clicked Play or next episode), refresh formats!
      if (isTeraBoxHost() && nextKey !== prevKey) {
        requestFormats(true);
      }
      if (dropdownOpen) {
        renderDropdownContent();
        positionHostOverVideo();
      }
    }
  }

  function teardownInvalidated() {
    if (invalidated) return;
    invalidated = true;
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    if (initTimer) {
      clearTimeout(initTimer);
      initTimer = null;
    }
    window.removeEventListener("scroll", positionHostOverVideo);
    window.removeEventListener("resize", positionHostOverVideo);
    document.removeEventListener("fullscreenchange", positionHostOverVideo);
    window.removeEventListener("yt-navigate-finish", onYtNavigate);
    window.removeEventListener("popstate", onYtNavigate);
    document.removeEventListener("play", onMediaEvent, true);
    document.removeEventListener("playing", onMediaEvent, true);
    document.removeEventListener("loadedmetadata", onMediaEvent, true);
    document.removeEventListener("click", onDocClick);
    document.removeEventListener("keydown", onDocKeydown);
    try {
      if (chrome.runtime && chrome.runtime.onMessage) {
        chrome.runtime.onMessage.removeListener(onRuntimeMessage);
      }
    } catch (_) {}
    closeDropdown();
    if (hostEl && hostEl.parentNode) {
      hostEl.parentNode.removeChild(hostEl);
    }
    hostEl = null;
  }

  function isKnownVideoSiteUrl() {
    const host = (window.location.hostname || "").toLowerCase();
    const path = (window.location.pathname || "").toLowerCase();
    if (isTeraBoxHost() && (path.includes("/s/") || path.includes("/sharing/") || path.includes("/share/"))) {
      return true;
    }
    if (host.includes("youtube.com") && (path.includes("/watch") || path.includes("/shorts/") || path.includes("/live/"))) {
      return true;
    }
    if (host.includes("youtu.be")) return true;
    if (host.includes("dailymotion.com") && (path.includes("/video/") || path.includes("/embed/"))) return true;
    if (host === "dai.ly") return true;
    if (host.includes("vimeo.com") && /\/\d+/.test(path)) return true;
    if (
      host.includes("facebook.com") &&
      (path.includes("/videos") ||
        path.includes("/watch") ||
        path.includes("/reel") ||
        path.includes("/share/v/") ||
        path.includes("/share/r/") ||
        path.includes("/story.php") ||
        path.includes("/permalink.php"))
    ) {
      return true;
    }
    if (host.includes("fb.watch")) return true;
    if (host.includes("instagram.com") && (path.includes("/reel/") || path.includes("/p/") || path.includes("/tv/"))) return true;
    if (host.includes("tiktok.com") && path.includes("/video/")) return true;
    if ((host.includes("x.com") || host.includes("twitter.com")) && path.includes("/status/")) return true;
    if (host.includes("twitch.tv") && path.length > 1) return true;
    if (host.includes("kick.com") && path.length > 1) return true;
    if (host.includes("rumble.com") && path.startsWith("/v")) return true;
    if (host.includes("bilibili.com") && path.includes("/video/")) return true;
    if (host.includes("streamable.com") && path.length > 1) return true;
    if (host.includes("ok.ru") && path.includes("/video/")) return true;
    if (host.includes("vk.com") && path.includes("/video")) return true;
    return false;
  }

  function isElementVisibleInViewport(el, minW = 160, minH = 90) {
    if (!el) return null;
    try {
      const style = window.getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden" || parseFloat(style.opacity) === 0) {
        return null;
      }
      const r = el.getBoundingClientRect();
      if (r.width < minW || r.height < minH) return null;
      if (r.bottom < 10 || r.top > window.innerHeight - 10) return null;
      if (r.right < 10 || r.left > window.innerWidth - 10) return null;
      return r;
    } catch (_) {
      return null;
    }
  }

  function findPrimaryPlayerElement() {
    // 1. Prefer YouTube main player video
    const ytPlayer = document.querySelector("#movie_player video.html5-main-video");
    if (ytPlayer && isElementVisibleInViewport(ytPlayer, 200, 120)) {
      return ytPlayer;
    }

    // 2. Search ALL <video> elements across Light DOM + nested open Shadow DOMs
    const videos = queryAllVideosDeep(document);
    let bestVideo = null;
    let bestVideoScore = -1;
    for (const v of videos) {
      const r = isElementVisibleInViewport(v, 160, 90);
      if (!r) continue;
      // Skip invisible/placeholder empty video tags unless playing or having a source/dimensions
      const hasMedia =
        v.readyState >= 1 ||
        Boolean(v.currentSrc) ||
        Boolean(v.src) ||
        Boolean(v.poster) ||
        v.videoWidth > 0 ||
        v.querySelectorAll("source").length > 0 ||
        (r.width >= 300 && r.height >= 170);
      if (!hasMedia) continue;
      const isPlaying = !v.paused && !v.ended && v.currentTime > 0;
      const area = r.width * r.height;
      const score = (isPlaying ? 1e10 : 0) + area;
      if (score > bestVideoScore) {
        bestVideoScore = score;
        bestVideo = v;
      }
    }
    if (bestVideo) return bestVideo;

    // 3. Search visible player <iframe>s (Dailymotion, Vimeo, embedded drama/movie/course players!)
    const iframes = Array.from(document.querySelectorAll("iframe"));
    let bestIframe = null;
    let bestIframeScore = -1;
    const reportedUrls = new Set(tabIframeVideos.map((x) => x.frameUrl).filter(Boolean));
    const hasNetworkMedia = tabSniffedMedia.length > 0 || tabIframeVideos.length > 0;

    for (const ifr of iframes) {
      const r = isElementVisibleInViewport(ifr, 220, 130);
      if (!r) continue;
      const src = String(ifr.src || ifr.getAttribute("data-src") || "");
      const matchesReported = src && reportedUrls.has(src);
      const matchesKnownHost = src && KNOWN_VIDEO_IFRAME_RE.test(src);
      const allowFs = ifr.hasAttribute("allowfullscreen") || String(ifr.getAttribute("allow") || "").includes("fullscreen");

      if (!matchesReported && !matchesKnownHost && !(hasNetworkMedia && (allowFs || (r.width >= 300 && r.height >= 180)))) {
        continue;
      }
      const area = r.width * r.height;
      const score = (matchesReported ? 2e10 : 0) + (matchesKnownHost ? 1e10 : 0) + area;
      if (score > bestIframeScore) {
        bestIframeScore = score;
        bestIframe = ifr;
      }
    }
    if (bestIframe) return bestIframe;

    return null;
  }

  function isVideoPage() {
    if (isKnownVideoSiteUrl()) return true;
    if (findPrimaryPlayerElement()) return true;
    if (tabIframeVideos.length > 0) return true;
    if (tabSniffedMedia.length > 0) return true;
    return false;
  }

  function buildQualityLabelJS(ext, height, fps = 0, extra = "") {
    const container = (ext || "mp4").toUpperCase();
    let tier = "";
    if (height >= 2160) tier = `${height}p 4K`;
    else if (height >= 720) tier = `${height}p HD`;
    else if (height > 0) tier = `${height}p`;
    const fpsStr = fps >= 48 ? ` ${fps} fps` : "";
    if (tier) {
      return `${container} file, quality ${tier}${fpsStr}`;
    }
    return `${container} file${extra ? ", " + extra : ""}`;
  }

  function buildSniffedFormatRows(videoTitle) {
    const out = [];
    const seenUrls = new Set();
    const seenHeights = new Set();

    // 1. Direct DOM <video src> in top frame
    for (const item of collectDirectDomStreams(videoTitle)) {
      if (item.direct_src_only && !seenUrls.has(item.direct_src_only)) {
        seenUrls.add(item.direct_src_only);
        out.push(item);
      }
    }

    // 2. Direct <video src> reported by embedded iframes
    for (const ifr of tabIframeVideos) {
      for (const item of ifr.directStreams || []) {
        if (item.direct_src_only && !seenUrls.has(item.direct_src_only)) {
          seenUrls.add(item.direct_src_only);
          out.push({
            ...item,
            filename: `${videoTitle}.${item.ext || "mp4"}`,
            referer: item.referer || ifr.frameUrl || window.location.href
          });
        }
      }
    }

    // 3. Universal Chrome webRequest-sniffed streams (with parsed HLS master resolutions!)
    // First pass: collect ALL parsed resolution variants from master .m3u8 playlists
    let hasParsedHlsVariants = false;
    for (const m of tabSniffedMedia) {
      if (!m || !Array.isArray(m.variants) || m.variants.length === 0) continue;
      hasParsedHlsVariants = true;
      for (const v of m.variants) {
        if (!v || !v.url || seenUrls.has(v.url)) continue;
        const h = Number(v.height || 0);
        if (h > 0 && seenHeights.has(h)) continue;
        seenUrls.add(v.url);
        if (h > 0) seenHeights.add(h);
        const bwKbps = v.bandwidth ? Math.round(v.bandwidth / 1000) : 0;
        const extra = bwKbps > 0 ? `${bwKbps} kbps` : "HLS Stream";
        out.push({
          format_id: "__stream__",
          direct_src_only: v.url,
          filename: `${videoTitle}.mp4`,
          ext: "mp4",
          resolution: h > 0 ? `${h}p` : extra,
          height: h,
          fps: Number(v.fps || 0),
          filesize: 0,
          filesize_str: "",
          is_audio_only: false,
          idm_label: buildQualityLabelJS("mp4", h, Number(v.fps || 0), extra),
          referer: m.referer || window.location.href,
          origin: m.origin || ""
        });
      }
    }

    // Second pass: direct MP4/WebM files & unparsed HLS/DASH streams (skip raw master .m3u8 if variants already parsed!)
    for (const m of tabSniffedMedia) {
      if (!m || !m.url || seenUrls.has(m.url)) continue;
      const isHls = m.kind === "hls" || m.ext === "m3u8";
      const isDash = m.kind === "dash" || m.ext === "mpd";
      if (isHls && (m.isMaster || (Array.isArray(m.variants) && m.variants.length > 0))) {
        continue;
      }
      if (isHls && hasParsedHlsVariants) {
        continue;
      }
      seenUrls.add(m.url);

      const outExt = isHls || isDash ? "mp4" : m.ext || "mp4";
      const h = Number(m.guessedHeight || 0);
      if (h > 0 && seenHeights.has(h)) continue;
      if (h > 0) seenHeights.add(h);

      // NEVER display tiny .m3u8/.mpd manifest file size (e.g. 2.1 KB) as video size!
      const realBytes = isHls || isDash ? 0 : Number(m.size || 0);
      const sizeStr = realBytes > 0 ? formatBytesJS(realBytes) : "";
      const durMin = m.durationSec >= 60 ? `${Math.round(m.durationSec / 60)} min` : "";
      const fallbackTag = isHls
        ? durMin
          ? `HLS Video (${durMin})`
          : "HLS Stream"
        : isDash
          ? "DASH Stream"
          : sizeStr
            ? `Direct · ${sizeStr}`
            : "Direct Video";

      out.push({
        format_id: isHls || isDash ? "__stream__" : "__direct__",
        direct_src_only: m.url,
        filename: `${videoTitle}.${outExt}`,
        ext: outExt,
        resolution: h > 0 ? `${h}p` : fallbackTag,
        height: h,
        filesize: realBytes,
        filesize_str: sizeStr,
        is_audio_only: false,
        idm_label: buildQualityLabelJS(outExt, h, 0, fallbackTag),
        referer: m.referer || window.location.href,
        origin: m.origin || ""
      });
    }

    out.sort((a, b) => Number(b.height || 0) - Number(a.height || 0));
    return out;
  }

  function mergeYtdlpAndSniffedFormats(ytdlpFormats, sniffedRows) {
    if (!Array.isArray(ytdlpFormats) || ytdlpFormats.length === 0) return sniffedRows || [];
    if (!Array.isArray(sniffedRows) || sniffedRows.length === 0) return ytdlpFormats;

    // On YouTube & TeraBox, our backend extractor already provides complete verified formats + sizes!
    const host = (window.location.hostname || "").toLowerCase();
    if (host.includes("youtube.com") || host.includes("youtu.be") || isTeraBoxHost()) {
      return ytdlpFormats;
    }

    // On Dailymotion & other HLS sites: if Chrome's live master .m3u8 discovered HIGHER resolutions
    // (e.g. 1080p/720p/480p) than anonymous yt-dlp (e.g. 360p/288p), merge them cleanly!
    const existingHeights = new Set(
      ytdlpFormats.filter((f) => !f.is_audio_only && Number(f.height || 0) > 0).map((f) => Number(f.height))
    );
    const extraHighRes = sniffedRows.filter(
      (r) => Number(r.height || 0) > 0 && !existingHeights.has(Number(r.height))
    );
    if (extraHighRes.length === 0) return ytdlpFormats;

    const videos = [...extraHighRes, ...ytdlpFormats.filter((f) => !f.is_audio_only)];
    const audios = ytdlpFormats.filter((f) => f.is_audio_only);
    videos.sort((a, b) => Number(b.height || 0) - Number(a.height || 0));
    return [...videos, ...audios];
  }

  function ensureHostMounted() {
    if (hostEl && document.contains(hostEl)) return;
    const stale = document.getElementById(HOST_ID);
    if (stale && stale.parentNode) {
      stale.parentNode.removeChild(stale);
    }

    hostEl = document.createElement("div");
    hostEl.id = HOST_ID;
    hostEl.style.cssText = [
      "position: fixed",
      "z-index: 2147483647",
      "top: 60px",
      "right: 24px",
      "pointer-events: auto",
      "display: none"
    ].join(";");

    shadow = hostEl.attachShadow({ mode: "open" });

    const style = document.createElement("style");
    style.textContent = `
      * {
        box-sizing: border-box;
        font-family: "Segoe UI", Tahoma, Arial, sans-serif;
      }

      .idm-wrapper {
        position: relative;
        display: inline-flex;
        flex-direction: column;
        align-items: flex-start;
        user-select: none;
      }

      /* Classic IDM glossy silver-blue floating tab (freely draggable in any direction!) */
      .idm-bar {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        height: 25px;
        padding: 0 4px 0 4px;
        background: linear-gradient(180deg, #FFFFFF 0%, #EEF4FC 46%, #D3E3F5 54%, #BFD5EE 100%);
        border: 1px solid #6D89AD;
        border-radius: 3px;
        box-shadow: 0 2px 7px rgba(0, 0, 0, 0.42), inset 0 1px 0 rgba(255,255,255,0.9);
        cursor: grab;
        touch-action: none;
        transition: filter 0.12s ease;
      }

      .idm-bar.dragging {
        cursor: grabbing;
        opacity: 0.94;
        box-shadow: 0 6px 18px rgba(0, 0, 0, 0.55), inset 0 1px 0 rgba(255,255,255,0.95);
      }

      .idm-grip {
        width: 8px;
        height: 15px;
        flex-shrink: 0;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        cursor: move;
        opacity: 0.65;
      }

      .idm-grip:hover {
        opacity: 1;
      }

      .idm-bar.open {
        border-bottom-left-radius: 0;
        border-bottom-right-radius: 0;
        border-bottom-color: #4D4D4D;
      }

      .idm-bar:hover {
        filter: brightness(1.03);
      }

      .idm-play-icon {
        width: 14px;
        height: 14px;
        flex-shrink: 0;
        display: block;
      }

      .idm-bar-label {
        color: #D63916;
        font-size: 12.5px;
        font-weight: 700;
        letter-spacing: -0.1px;
        white-space: nowrap;
        padding-right: 4px;
        text-shadow: 0 1px 0 rgba(255, 255, 255, 0.75);
      }

      .idm-mini-btns {
        display: inline-flex;
        align-items: center;
        gap: 2px;
        margin-left: 2px;
      }

      .idm-mini-btn {
        width: 15px;
        height: 15px;
        padding: 0;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        font-size: 10.5px;
        font-weight: 700;
        line-height: 1;
        color: #364B68;
        background: linear-gradient(180deg, #FAFCFF 0%, #DCE7F5 100%);
        border: 1px solid #829BB9;
        border-radius: 2px;
        cursor: pointer;
      }

      .idm-mini-btn:hover {
        background: linear-gradient(180deg, #FFFFFF 0%, #C6DCF7 100%);
        border-color: #4976AA;
        color: #102A4A;
      }

      /* Classic IDM Dark Numbered Format Dropdown */
      .idm-dropdown {
        display: none;
        position: absolute;
        top: 24px;
        left: 0;
        width: 495px;
        max-width: calc(100vw - 24px);
        background: rgba(34, 34, 34, 0.96);
        backdrop-filter: blur(5px);
        border: 1px solid #4E4E4E;
        border-radius: 0 3px 4px 4px;
        box-shadow: 0 10px 28px rgba(0, 0, 0, 0.62);
        padding: 4px 0 6px 0;
        color: #ECECEC;
        font-size: 12.5px;
        line-height: 1.35;
      }

      .idm-dropdown.visible {
        display: block;
      }

      .idm-download-all {
        display: flex;
        align-items: center;
        padding: 6px 14px 7px 34px;
        color: #F2F2F2;
        font-size: 12.5px;
        cursor: pointer;
        border-bottom: 1px solid #444444;
        margin-bottom: 4px;
      }

      .idm-download-all:hover {
        background: rgba(255, 255, 255, 0.13);
        color: #FFFFFF;
      }

      .idm-format-list {
        max-height: 310px;
        overflow-y: auto;
      }

      .idm-format-row {
        display: flex;
        align-items: center;
        gap: 8px;
        padding: 5px 14px 5px 16px;
        cursor: pointer;
        color: #EBEBEB;
        transition: background 0.08s ease;
      }

      .idm-format-row:hover {
        background: rgba(255, 255, 255, 0.14);
        color: #FFFFFF;
      }

      .idm-row-left {
        flex: 1 1 auto;
        min-width: 0;
        display: flex;
        align-items: baseline;
        gap: 4px;
        overflow: hidden;
      }

      .idm-row-num {
        flex-shrink: 0;
        min-width: 18px;
        color: #DCDCDC;
      }

      .idm-row-title {
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        color: #F0F0F0;
      }

      .idm-row-quality {
        flex: 0 0 auto;
        white-space: nowrap;
        color: #E3E3E3;
        text-align: left;
        min-width: 196px;
      }

      .idm-state-msg {
        display: flex;
        align-items: center;
        gap: 9px;
        padding: 11px 16px;
        color: #D2D8E0;
        font-size: 12px;
      }

      .idm-spinner {
        width: 13px;
        height: 13px;
        border: 2px solid rgba(255, 255, 255, 0.25);
        border-top-color: #63D95B;
        border-radius: 50%;
        animation: idmSpin 0.75s linear infinite;
        flex-shrink: 0;
      }

      @keyframes idmSpin {
        to { transform: rotate(360deg); }
      }

      .idm-action-link {
        color: #6BB8FF;
        text-decoration: underline;
        cursor: pointer;
        margin-left: 6px;
      }

      .idm-help-tip {
        display: none;
        position: absolute;
        top: 28px;
        right: 0;
        width: 285px;
        background: #FFFDF2;
        border: 1px solid #9AAEC7;
        border-radius: 3px;
        padding: 8px 10px;
        color: #203040;
        font-size: 11.5px;
        line-height: 1.4;
        box-shadow: 0 4px 12px rgba(0, 0, 0, 0.35);
      }

      .idm-help-tip.visible {
        display: block;
      }
    `;

    const wrapper = document.createElement("div");
    wrapper.className = "idm-wrapper";

    tabBtn = document.createElement("div");
    tabBtn.className = "idm-bar";
    tabBtn.title = "Click to pick quality • Drag anywhere to move • Double-click grip to reset position";
    tabBtn.innerHTML = `
      <span class="idm-grip" data-grip="1" title="Drag to move • Double-click to reset position">
        <svg width="6" height="14" viewBox="0 0 6 14" aria-hidden="true">
          <circle cx="1.5" cy="2.5" r="1" fill="#5A7290"/>
          <circle cx="4.5" cy="2.5" r="1" fill="#5A7290"/>
          <circle cx="1.5" cy="7" r="1" fill="#5A7290"/>
          <circle cx="4.5" cy="7" r="1" fill="#5A7290"/>
          <circle cx="1.5" cy="11.5" r="1" fill="#5A7290"/>
          <circle cx="4.5" cy="11.5" r="1" fill="#5A7290"/>
        </svg>
      </span>
      <svg class="idm-play-icon" viewBox="0 0 16 16" aria-hidden="true">
        <defs>
          <linearGradient id="idmGreen" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#84F268"/>
            <stop offset="50%" stop-color="#28BD24"/>
            <stop offset="100%" stop-color="#148012"/>
          </linearGradient>
        </defs>
        <polygon points="2,1.5 14.5,8 2,14.5" fill="url(#idmGreen)" stroke="#0F5C0E" stroke-width="1.2" stroke-linejoin="round"/>
      </svg>
      <span class="idm-bar-label">Download this video</span>
      <span class="idm-mini-btns">
        <button type="button" class="idm-mini-btn" data-act="help" title="About TurboIDM Video Panel">?</button>
        <button type="button" class="idm-mini-btn" data-act="close" title="Close panel for this video">×</button>
      </span>
    `;
    tabTextEl = tabBtn.querySelector(".idm-bar-label");

    dropdownEl = document.createElement("div");
    dropdownEl.className = "idm-dropdown";

    helpBoxEl = document.createElement("div");
    helpBoxEl.className = "idm-help-tip";
    helpBoxEl.innerHTML = `
      <strong>TurboIDM Universal Video Panel</strong><br/>
      Click <em>"Download this video"</em> to pick quality, or <strong>drag this bar anywhere</strong> on screen.<br/>
      <a href="#" data-act="reset-pos" style="color:#1559B5; text-decoration:underline; display:inline-block; margin-top:4px;">Reset bar position to video corner</a>
    `;

    helpBoxEl.addEventListener("click", (e) => {
      e.stopPropagation();
      const resetLink = e.target.closest("[data-act='reset-pos']");
      if (resetLink) {
        e.preventDefault();
        resetCustomPosition();
        helpOpen = false;
        helpBoxEl.classList.remove("visible");
      }
    });

    // Smooth pointer-based dragging in ANY direction (works with mouse, trackpad, touch!)
    let pointerDownActive = false;
    tabBtn.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      if (e.target.closest("[data-act]")) return; // Don't drag from ? / x buttons
      e.stopPropagation();
      pointerDownActive = true;
      isDragging = false;
      suppressNextClick = false;
      dragStartX = e.clientX;
      dragStartY = e.clientY;
      const rect = hostEl.getBoundingClientRect();
      dragOrigLeft = rect.left;
      dragOrigTop = rect.top;
      try {
        tabBtn.setPointerCapture(e.pointerId);
      } catch (_) {}
    });

    tabBtn.addEventListener("pointermove", (e) => {
      if (!pointerDownActive) return;
      const dx = e.clientX - dragStartX;
      const dy = e.clientY - dragStartY;
      if (!isDragging && Math.hypot(dx, dy) > 4) {
        isDragging = true;
        suppressNextClick = true;
        tabBtn.classList.add("dragging");
        closeDropdown();
        helpOpen = false;
        if (helpBoxEl) helpBoxEl.classList.remove("visible");
      }
      if (isDragging) {
        e.preventDefault();
        const barW = tabBtn.offsetWidth || 196;
        const barH = tabBtn.offsetHeight || 26;
        customLeft = Math.max(4, Math.min(window.innerWidth - barW - 4, Math.round(dragOrigLeft + dx)));
        customTop = Math.max(4, Math.min(window.innerHeight - barH - 4, Math.round(dragOrigTop + dy)));
        hasCustomPos = true;
        hostEl.style.left = `${customLeft}px`;
        hostEl.style.top = `${customTop}px`;
        hostEl.style.right = "auto";
      }
    });

    function finishDrag(e) {
      if (!pointerDownActive) return;
      pointerDownActive = false;
      try {
        if (e && typeof e.pointerId === "number") tabBtn.releasePointerCapture(e.pointerId);
      } catch (_) {}
      if (isDragging) {
        isDragging = false;
        tabBtn.classList.remove("dragging");
        alignDropdownInViewport(customLeft, customTop);
      }
    }

    tabBtn.addEventListener("pointerup", finishDrag);
    tabBtn.addEventListener("pointercancel", finishDrag);

    // Double-click the grip handle to snap back to the video's top-right corner
    tabBtn.addEventListener("dblclick", (e) => {
      if (e.target.closest("[data-grip]")) {
        e.stopPropagation();
        resetCustomPosition();
      }
    });

    tabBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (suppressNextClick) {
        suppressNextClick = false;
        return;
      }
      const btn = e.target.closest("[data-act]");
      if (btn) {
        const act = btn.getAttribute("data-act");
        if (act === "close") {
          dismissedForUrl = window.location.href;
          closeDropdown();
          hideHost();
        } else if (act === "help") {
          closeDropdown();
          helpOpen = !helpOpen;
          helpBoxEl.classList.toggle("visible", helpOpen);
        }
        return;
      }

      helpOpen = false;
      helpBoxEl.classList.remove("visible");

      if (dropdownOpen) {
        closeDropdown();
      } else {
        openDropdown();
      }
    });

    dropdownEl.addEventListener("click", (e) => e.stopPropagation());

    wrapper.appendChild(tabBtn);
    wrapper.appendChild(dropdownEl);
    wrapper.appendChild(helpBoxEl);
    shadow.appendChild(style);
    shadow.appendChild(wrapper);
    document.documentElement.appendChild(hostEl);

    document.addEventListener("click", onDocClick);
    document.addEventListener("keydown", onDocKeydown);
  }

  function hideHost() {
    if (hostEl) hostEl.style.display = "none";
  }

  function closeDropdown() {
    dropdownOpen = false;
    if (dropdownEl) dropdownEl.classList.remove("visible");
    if (tabBtn) tabBtn.classList.remove("open");
  }

  function resetCustomPosition() {
    hasCustomPos = false;
    try {
      if (isExtensionContextValid() && chrome.storage && chrome.storage.local) {
        chrome.storage.local.remove("turboidmBarPos");
      }
    } catch (_) {}
    positionHostOverVideo();
  }

  function alignDropdownInViewport(leftPos, topPos) {
    if (!dropdownEl) return;
    const ddWidth = Math.min(495, window.innerWidth - 24);
    dropdownEl.style.width = `${ddWidth}px`;
    if (leftPos + ddWidth > window.innerWidth - 12) {
      const shiftLeft = Math.max(8, window.innerWidth - ddWidth - 12) - leftPos;
      dropdownEl.style.left = `${shiftLeft}px`;
    } else {
      dropdownEl.style.left = "0px";
    }
    // If user dragged the bar near the bottom of screen, flip dropdown UPWARDS cleanly!
    const spaceBelow = window.innerHeight - (topPos + 28);
    if (spaceBelow < 220 && topPos > 240) {
      dropdownEl.style.top = "auto";
      dropdownEl.style.bottom = "24px";
    } else {
      dropdownEl.style.top = "24px";
      dropdownEl.style.bottom = "auto";
    }
  }

  function positionHostOverVideo() {
    if (!hostEl || !barEnabled || isDragging) return;
    if (document.fullscreenElement) {
      hostEl.style.display = "none";
      return;
    }

    const player = findPrimaryPlayerElement();
    if (!player && !isVideoPage()) {
      hostEl.style.display = "none";
      return;
    }

    // If user dragged the bar to a custom position, respect it cleanly (clamped inside viewport!)
    if (hasCustomPos) {
      const barW = (tabBtn && tabBtn.offsetWidth) || 196;
      const barH = (tabBtn && tabBtn.offsetHeight) || 26;
      customLeft = Math.max(4, Math.min(window.innerWidth - barW - 4, customLeft));
      customTop = Math.max(4, Math.min(window.innerHeight - barH - 4, customTop));
      hostEl.style.display = "block";
      hostEl.style.left = `${customLeft}px`;
      hostEl.style.top = `${customTop}px`;
      hostEl.style.right = "auto";
      alignDropdownInViewport(customLeft, customTop);
      return;
    }

    if (!player) {
      const barWidth = 196;
      const leftPos = Math.max(8, window.innerWidth - barWidth - 22);
      const topPos = 64;
      hostEl.style.display = "block";
      hostEl.style.top = `${topPos}px`;
      hostEl.style.left = `${leftPos}px`;
      hostEl.style.right = "auto";
      alignDropdownInViewport(leftPos, topPos);
      return;
    }

    const rect = player.getBoundingClientRect();
    if (rect.width < 160 || rect.height < 90) {
      hostEl.style.display = "none";
      return;
    }

    hostEl.style.display = "block";
    // Anchor right at the top-right corner of the video player (Classic IDM signature!)
    const barWidth = (tabBtn && tabBtn.offsetWidth) || 196;
    const topPos = Math.max(6, Math.round(rect.top - 12));
    const leftPos = Math.max(
      8,
      Math.min(window.innerWidth - barWidth - 10, Math.round(rect.right - barWidth - 2))
    );

    hostEl.style.top = `${topPos}px`;
    hostEl.style.left = `${leftPos}px`;
    hostEl.style.right = "auto";
    alignDropdownInViewport(leftPos, topPos);
  }

  function renderDropdownContent() {
    if (!dropdownEl) return;
    dropdownEl.innerHTML = "";

    const pageUrl = window.location.href;
    const stateKey = getCurrentStateKey();
    const formats =
      cachedFormatsUrl === stateKey && cachedVideoData && Array.isArray(cachedVideoData.formats)
        ? cachedVideoData.formats
        : [];
    const effectiveSourceUrl =
      (cachedFormatsUrl === stateKey && cachedVideoData && cachedVideoData.sourceUrl) || pageUrl;
    const videoTitle =
      (cachedFormatsUrl === stateKey && cachedVideoData && cachedVideoData.title) ||
      cleanPageTitle();

    // Download All row at top (exact IDM dropdown layout!)
    const dlAllRow = document.createElement("div");
    dlAllRow.className = "idm-download-all";
    dlAllRow.textContent = "Download all";
    dlAllRow.addEventListener("click", () => {
      closeDropdown();
      triggerFormatDownload({ download_all: true, url: effectiveSourceUrl, title: videoTitle });
    });
    dropdownEl.appendChild(dlAllRow);

    const sniffedFallback = buildSniffedFormatRows(videoTitle);
    const mergedFormats = mergeYtdlpAndSniffedFormats(formats, sniffedFallback);

    if (formats.length > 0) {
      renderFormatRows(mergedFormats, videoTitle, effectiveSourceUrl);
      return;
    }

    // Even while yt-dlp is still extracting OR if site isn't natively supported by yt-dlp,
    // show parsed HLS resolutions & direct MP4/WebM streams!
    if (isFetching && sniffedFallback.length === 0) {
      const msg = document.createElement("div");
      msg.className = "idm-state-msg";
      msg.innerHTML = `<span class="idm-spinner"></span><span>Fetching available video qualities from TurboIDM...</span>`;
      dropdownEl.appendChild(msg);
      return;
    }

    if (sniffedFallback.length > 0) {
      renderFormatRows(sniffedFallback, videoTitle, pageUrl);
      if (isFetching) {
        const note = document.createElement("div");
        note.className = "idm-state-msg";
        note.innerHTML = `<span class="idm-spinner"></span><span>Checking for additional HD qualities...</span>`;
        dropdownEl.appendChild(note);
      }
      return;
    }

    const msg = document.createElement("div");
    msg.className = "idm-state-msg";
    if (isOffline) {
      msg.innerHTML = `<span>TurboIDM desktop app is offline. Start TurboIDM first.</span>`;
    } else {
      msg.innerHTML = `<span>${lastError || "No downloadable video formats detected yet."}</span>`;
    }
    const retry = document.createElement("span");
    retry.className = "idm-action-link";
    retry.textContent = "Retry";
    retry.addEventListener("click", () => requestFormats(true));
    msg.appendChild(retry);
    dropdownEl.appendChild(msg);
  }

  function renderFormatRows(formats, videoTitle, sourceUrl) {
    const listWrap = document.createElement("div");
    listWrap.className = "idm-format-list";

    formats.forEach((fmt, idx) => {
      const row = document.createElement("div");
      row.className = "idm-format-row";
      const sizeHint = fmt.filesize_str ? ` (${fmt.filesize_str})` : "";
      row.title = `${videoTitle}\n${fmt.idm_label || fmt.label}${sizeHint}`;

      const left = document.createElement("div");
      left.className = "idm-row-left";

      const numSpan = document.createElement("span");
      numSpan.className = "idm-row-num";
      numSpan.textContent = `${idx + 1}.`;

      const titleSpan = document.createElement("span");
      titleSpan.className = "idm-row-title";
      titleSpan.textContent = videoTitle;

      left.appendChild(numSpan);
      left.appendChild(titleSpan);

      const qualSpan = document.createElement("span");
      qualSpan.className = "idm-row-quality";
      qualSpan.textContent = fmt.idm_label || fmt.label || `${(fmt.ext || "MP4").toUpperCase()} file`;

      row.appendChild(left);
      row.appendChild(qualSpan);

      row.addEventListener("click", () => {
        closeDropdown();
        triggerFormatDownload({
          url: sourceUrl,
          title: videoTitle,
          format_id: fmt.format_id,
          ext: fmt.ext || "mp4",
          resolution: fmt.resolution || "",
          filesize: fmt.filesize || 0,
          is_audio_only: Boolean(fmt.is_audio_only),
          idm_label: fmt.idm_label || fmt.label || "",
          direct_src_only: fmt.direct_src_only || "",
          filename: fmt.filename || "",
          direct_url: fmt.direct_url || "",
          direct_audio_url: fmt.direct_audio_url || "",
          video_exact_size: fmt.video_exact_size || 0,
          audio_exact_size: fmt.audio_exact_size || 0,
          referer: fmt.referer || window.location.href,
          origin: fmt.origin || "",
          page_url: window.location.href
        });
      });

      listWrap.appendChild(row);
    });

    dropdownEl.appendChild(listWrap);
  }

  function fetchFormatsForCandidateUrl(pageUrl, candidateUrl, force, onDone) {
    try {
      chrome.runtime.sendMessage(
        { type: "FETCH_VIDEO_FORMATS", url: candidateUrl, title: cleanPageTitle(), force },
        (resp) => {
          if (!isExtensionContextValid()) {
            teardownInvalidated();
            return;
          }
          const lastErr = chrome.runtime.lastError;
          if (window.location.href !== pageUrl) return;
          onDone(lastErr, resp);
        }
      );
    } catch (_) {
      isFetching = false;
      teardownInvalidated();
    }
  }

  function resolveFacebookPostVideoUrl(pageUrl) {
    try {
      const u = new URL(pageUrl);
      const host = u.hostname.toLowerCase();
      if (!host.includes("facebook.com")) return pageUrl;
      const p = u.pathname.toLowerCase();
      if (
        p.includes("/reel/") ||
        p.includes("/reels/") ||
        p.includes("/videos/") ||
        p.includes("/watch") ||
        p.includes("/share/v/") ||
        p.includes("/share/r/")
      ) {
        return pageUrl;
      }
      // On Facebook Home Feed / Profile / Page, locate the active <video>'s post permalink!
      const playerEl = findPrimaryPlayerElement();
      let node = playerEl;
      for (let depth = 0; node && depth < 18; depth++, node = node.parentElement) {
        if (!node.querySelectorAll) continue;
        const links = node.querySelectorAll(
          'a[href*="/reel/"], a[href*="/reels/"], a[href*="/videos/"], a[href*="/watch/"], a[href*="/watch?"], a[href*="/share/v/"], a[href*="/share/r/"]'
        );
        if (links.length > 0) {
          const rawHref = links[0].getAttribute("href") || links[0].href || "";
          if (rawHref) {
            const abs = new URL(rawHref, "https://www.facebook.com").href;
            return abs;
          }
        }
        if (node.getAttribute && node.getAttribute("role") === "article") break;
      }
    } catch (_) {}
    return pageUrl;
  }

  function requestFormats(force = false) {
    if (!isExtensionContextValid()) {
      teardownInvalidated();
      return;
    }
    const pageUrl = window.location.href;
    const stateKey = getCurrentStateKey();
    const targetCandidateUrl = resolveFacebookPostVideoUrl(pageUrl);
    if (!force && cachedFormatsUrl === stateKey && cachedVideoData && cachedVideoData.formats?.length) {
      renderDropdownContent();
      return;
    }
    if (isFetching && cachedFormatsUrl === stateKey && !force) {
      renderDropdownContent();
      return;
    }

    isFetching = true;
    isOffline = false;
    lastError = "";
    cachedFormatsUrl = stateKey;
    if (dropdownOpen) renderDropdownContent();

    fetchFormatsForCandidateUrl(pageUrl, targetCandidateUrl, force, (lastErr, resp) => {
      if (!lastErr && resp && resp.ok && Array.isArray(resp.formats) && resp.formats.length > 0) {
        isFetching = false;
        cachedVideoData = { ...resp, sourceUrl: targetCandidateUrl };
        lastError = "";
        isOffline = false;
        if (dropdownOpen) {
          renderDropdownContent();
          positionHostOverVideo();
        }
        return;
      }

      // If pageUrl wasn't extracted by yt-dlp, try any embedded video iframe URL
      // (e.g. Dailymotion / Vimeo / Streamtape iframe embedded inside a 3rd-party site!)
      const iframeCand =
        !lastErr && !(resp && resp.offline)
          ? tabIframeVideos.find(
              (f) => f && f.frameUrl && f.frameUrl.startsWith("http") && f.frameUrl !== pageUrl
            )
          : null;

      if (iframeCand) {
        fetchFormatsForCandidateUrl(pageUrl, iframeCand.frameUrl, force, (err2, resp2) => {
          isFetching = false;
          if (!err2 && resp2 && resp2.ok && Array.isArray(resp2.formats) && resp2.formats.length > 0) {
            cachedVideoData = {
              ...resp2,
              title: resp2.title || cleanPageTitle(),
              sourceUrl: iframeCand.frameUrl
            };
            lastError = "";
            isOffline = false;
          } else {
            cachedVideoData = null;
            isOffline = Boolean(resp2 && resp2.offline);
            lastError = (resp2 && resp2.error) || (resp && resp.error) || "Could not load formats.";
          }
          if (dropdownOpen) {
            renderDropdownContent();
            positionHostOverVideo();
          }
        });
        return;
      }

      isFetching = false;
      if (lastErr) {
        isOffline = true;
        lastError = "Extension reconnecting — refresh this tab once if needed.";
      } else {
        cachedVideoData = null;
        isOffline = Boolean(resp && resp.offline);
        lastError = (resp && resp.error) || "Could not load formats.";
      }
      if (dropdownOpen) {
        renderDropdownContent();
        positionHostOverVideo();
      }
    });
  }

  function openDropdown() {
    if (!isExtensionContextValid()) {
      teardownInvalidated();
      return;
    }
    dropdownOpen = true;
    tabBtn.classList.add("open");
    dropdownEl.classList.add("visible");
    syncTabMediaState(() => {
      renderDropdownContent();
      positionHostOverVideo();
    });
    requestFormats(false);
  }

  function triggerFormatDownload(payload) {
    if (!isExtensionContextValid()) {
      teardownInvalidated();
      return;
    }
    if (tabTextEl) tabTextEl.textContent = "Opening TurboIDM...";
    try {
      chrome.runtime.sendMessage({ type: "DOWNLOAD_VIDEO_FORMAT", ...payload }, (resp) => {
        if (!isExtensionContextValid()) {
          teardownInvalidated();
          return;
        }
        const lastErr = chrome.runtime.lastError;
        if (tabTextEl) {
          tabTextEl.textContent =
            !lastErr && resp && resp.ok ? "Sent to TurboIDM!" : "Start TurboIDM first";
          setTimeout(() => {
            if (tabTextEl) tabTextEl.textContent = "Download this video";
          }, 2200);
        }
      });
    } catch (_) {
      if (tabTextEl) tabTextEl.textContent = "Download this video";
      teardownInvalidated();
    }
  }

  function syncTabMediaState(cb) {
    if (!isExtensionContextValid()) return;
    try {
      chrome.runtime.sendMessage({ type: "GET_TAB_MEDIA_STATE" }, (resp) => {
        if (!isExtensionContextValid()) {
          teardownInvalidated();
          return;
        }
        if (!chrome.runtime.lastError && resp && resp.ok) {
          if (Array.isArray(resp.media)) tabSniffedMedia = resp.media;
          if (Array.isArray(resp.iframes)) tabIframeVideos = resp.iframes;
        }
        if (cb) cb();
      });
    } catch (_) {
      teardownInvalidated();
    }
  }

  function evaluate() {
    if (!isExtensionContextValid()) {
      teardownInvalidated();
      return;
    }
    try {
      chrome.storage.sync.get({ videoButton: true }, (cfg) => {
        if (!isExtensionContextValid()) {
          teardownInvalidated();
          return;
        }
        if (chrome.runtime.lastError) return;
        barEnabled = Boolean(cfg && cfg.videoButton);
        const url = window.location.href;

        if (url !== currentUrl) {
          const isRealNav = currentUrl !== "";
          currentUrl = url;
          cachedVideoData = null;
          cachedFormatsUrl = "";
          isFetching = false;
          if (isRealNav) {
            tabSniffedMedia = [];
            tabIframeVideos = [];
          }
          closeDropdown();
          syncTabMediaState();
        }

        if (!barEnabled || dismissedForUrl === url || !isVideoPage()) {
          closeDropdown();
          hideHost();
          return;
        }

        ensureHostMounted();
        positionHostOverVideo();

        // Quietly prefetch formats in background on known video sites or when player is active
        const stateKey = getCurrentStateKey();
        if (cachedFormatsUrl !== stateKey && !isFetching && (isKnownVideoSiteUrl() || findPrimaryPlayerElement())) {
          requestFormats(false);
        }
      });
    } catch (_) {
      teardownInvalidated();
    }
  }

  window.addEventListener("scroll", positionHostOverVideo, { passive: true });
  window.addEventListener("resize", positionHostOverVideo, { passive: true });
  document.addEventListener("fullscreenchange", positionHostOverVideo);
  window.addEventListener("yt-navigate-finish", onYtNavigate);
  window.addEventListener("popstate", onYtNavigate);
  document.addEventListener("play", onMediaEvent, true);
  document.addEventListener("playing", onMediaEvent, true);
  document.addEventListener("loadedmetadata", onMediaEvent, true);
  if (chrome.runtime && chrome.runtime.onMessage) {
    chrome.runtime.onMessage.addListener(onRuntimeMessage);
  }

  syncTabMediaState();
  initTimer = setTimeout(evaluate, 700);
  pollTimer = setInterval(evaluate, 1500);
})();
