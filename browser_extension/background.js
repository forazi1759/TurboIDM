/**
 * TurboIDM Integration Module - Manifest V3 Background Service Worker
 * Auto-intercepts downloads, fetches live video qualities for the floating IDM dropdown,
 * and hands selected formats directly to TurboIDM Desktop App.
 */

const DEFAULT_SETTINGS = {
  enabled: true,               // ★ MASTER HIJACK SWITCH — Chrome er sob download TurboIDM e nibe!
  videoButton: true,
  showFileInfo: true,
  port: 9614,
  minSizeKB: 0,               // 0 = sob size intercept (IDM er moto full hijack). User chaile popup e barate parbe.
  ignoredExtensions: ["html", "htm", "mhtml", "crx", "php", "txt"], // egula browser ei handle korbe
  takeoverAllDownloads: true,   // New: IDM er moto sob dhoroner download hijack
  excludedDomains: []            // je site e hijack korte chao na, ekhane domain add korte parbe
};

// Short-lived in-memory format cache inside service worker
const formatCache = new Map();
const CACHE_TTL_MS = 4 * 60 * 1000;

// Passive Real-IDM-style YouTube googlevideo.com network sniffer!
// Captures Chrome's OWN V8-solved, unthrottled, local-GGC stream URLs per tab.
// Map<tabId, { streams: Object<itag, {url, itag, clen, mime, ts}>, ts }>
const sniffedStreamsByTab = new Map();
const STRIP_YT_PARAMS = ["range", "rn", "rbuf", "alr", "ump", "srfvp", "fallback_count"];

// Universal Any-Site Media Sniffer (Real-IDM behavior for Dailymotion, Facebook,
// embedded players, movie/drama/anime/course sites, HLS .m3u8, DASH .mpd, MP4/WebM!)
// Map<tabId, Map<url, {url, ext, kind, size, contentType, referer, origin, variants, durationSec, ts}>>
const genericMediaByTab = new Map();
// Map<tabId, Map<frameKey, {frameUrl, title, directStreams, playing, width, height, ts}>>
const iframeVideosByTab = new Map();
// Map<url, {referer, origin, ts}> captured from Chrome's own outgoing request headers
const mediaReqHeaders = new Map();
const hlsParseInFlight = new Set();
const lastTabNotifyTs = new Map();

const MEDIA_URL_EXT_RE = /\.(mp4|m4v|webm|mkv|mov|flv|m3u8|mpd)(?:$|[?#&])/i;
const SKIP_MEDIA_URL_RE = /\.(ts|m4s|m4a|vtt|srt|jpg|jpeg|png|gif|webp|svg|ico|woff2?|css|js|json)(?:$|[?#&])|\/segment[_-]|\/chunk[_-]|\/frag[_-]|googlevideo\.com|doubleclick\.net|googlesyndication\.com|google-analytics\.com/i;

function normalizePageVideoUrl(rawUrl) {
  try {
    const u = new URL(rawUrl);
    const host = u.hostname.toLowerCase();
    // Dailymotion video URLs with ?playlist= cause yt-dlp DailymotionPlaylistIE 'Not found' errors!
    if (host.includes("dailymotion.com") && /\/video\/[a-z0-9]+/i.test(u.pathname)) {
      u.searchParams.delete("playlist");
      return u.toString();
    }
    if (
      host === "m.facebook.com" ||
      host === "web.facebook.com" ||
      host === "mbasic.facebook.com" ||
      host === "touch.facebook.com" ||
      host === "facebook.com"
    ) {
      u.hostname = "www.facebook.com";
    }
    if (u.hostname.toLowerCase().endsWith("facebook.com")) {
      u.pathname = u.pathname.replace(/^\/reels\/(\d+)/, "/reel/$1");
      for (const noisy of ["__cft__[0]", "__tn__", "mibextid", "rdid", "share_url"]) {
        u.searchParams.delete(noisy);
      }
      if (u.pathname.startsWith("/reel/")) {
        u.searchParams.delete("s");
      }
      return u.toString();
    }
  } catch (_) {}
  return rawUrl;
}

function parseHlsAttrList(str) {
  const attrs = {};
  const re = /([A-Z0-9-]+)=("([^"]*)"|([^,]*))/g;
  let m;
  while ((m = re.exec(str)) !== null) {
    attrs[m[1]] = m[3] !== undefined ? m[3] : m[4];
  }
  return attrs;
}

function guessHeightFromUrl(urlStr) {
  const m = String(urlStr || "").match(/(?:^|[^0-9])(2160|1440|1080|720|540|480|380|360|288|240|144)(?:p|[^0-9]|$)/i);
  if (!m) return 0;
  const n = parseInt(m[1], 10);
  return n === 380 ? 360 : n;
}

/**
 * Parse an HLS (.m3u8) master or media playlist into Real-IDM-style resolution variants!
 * Returns { isMaster, variants: [{url, width, height, bandwidth, fps, name}], durationSec }
 */
function parseHlsPlaylistText(text, baseUrl) {
  const lines = String(text || "")
    .split(/\r?\n/)
    .map((l) => l.trim());
  if (!lines.some((l) => l.startsWith("#EXTM3U"))) {
    return null;
  }

  const variants = [];
  let durationSec = 0;
  let isMaster = false;

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (line.startsWith("#EXT-X-STREAM-INF:")) {
      isMaster = true;
      const attrs = parseHlsAttrList(line.slice("#EXT-X-STREAM-INF:".length));
      // Find next non-empty, non-comment URI line
      let uri = "";
      for (let j = i + 1; j < lines.length; j++) {
        if (!lines[j] || lines[j].startsWith("#")) continue;
        uri = lines[j];
        i = j;
        break;
      }
      if (!uri) continue;
      let absUrl = uri;
      try {
        absUrl = new URL(uri, baseUrl).href;
      } catch (_) {}

      let width = 0;
      let height = 0;
      if (attrs.RESOLUTION && attrs.RESOLUTION.includes("x")) {
        const parts = attrs.RESOLUTION.split("x");
        width = parseInt(parts[0], 10) || 0;
        height = parseInt(parts[1], 10) || 0;
      }
      if (!height && attrs.NAME) {
        const nm = String(attrs.NAME).match(/(\d{3,4})/);
        if (nm) height = parseInt(nm[1], 10) || 0;
      }
      if (!height) {
        height = guessHeightFromUrl(absUrl);
      }
      const bandwidth = parseInt(attrs.BANDWIDTH || attrs["AVERAGE-BANDWIDTH"] || "0", 10) || 0;
      const fps = Math.round(parseFloat(attrs["FRAME-RATE"] || "0") || 0);
      variants.push({
        url: absUrl,
        width,
        height,
        bandwidth,
        fps,
        name: attrs.NAME || ""
      });
    } else if (line.startsWith("#EXTINF:")) {
      const val = parseFloat(line.slice("#EXTINF:".length).split(",")[0]);
      if (!Number.isNaN(val) && val > 0) durationSec += val;
    }
  }

  // Deduplicate variants by height (keep highest bandwidth per resolution)
  if (variants.length > 1) {
    variants.sort((a, b) => b.height - a.height || b.bandwidth - a.bandwidth);
    const dedup = [];
    const seenH = new Set();
    for (const v of variants) {
      const key = v.height > 0 ? `h:${v.height}` : `u:${v.url}`;
      if (seenH.has(key)) continue;
      seenH.add(key);
      dedup.push(v);
    }
    return { isMaster, variants: dedup, durationSec: Math.round(durationSec) };
  }

  return { isMaster, variants, durationSec: Math.round(durationSec) };
}

async function prefetchTeraBoxStreamingVariants(tabId, baseStreamUrl, referer, origin) {
  try {
    const parsedBase = new URL(baseStreamUrl);
    if (!isTeraBoxUrl(baseStreamUrl) || !/\/share\/streaming/i.test(parsedBase.pathname)) return;
    const origType = parsedBase.searchParams.get("type") || "";
    const types = ["M3U8_AUTO_1080", "M3U8_AUTO_720", "M3U8_AUTO_480", "M3U8_AUTO_360"];

    await Promise.all(
      types.map(async (mType) => {
        if (mType === origType) return;
        const u = new URL(baseStreamUrl);
        u.searchParams.set("type", mType);
        if (!u.searchParams.has("preview")) u.searchParams.set("preview", "0");
        if (!u.searchParams.has("freevip")) u.searchParams.set("freevip", "1");
        const vUrl = u.toString();

        const tabMap = genericMediaByTab.get(tabId);
        if (!tabMap) return;
        const prev = tabMap.get(vUrl);
        if (prev && prev.rawM3u8) return;

        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 3800);
        try {
          const resp = await fetch(vUrl, {
            method: "GET",
            credentials: "include",
            signal: controller.signal
          });
          clearTimeout(timer);
          if (!resp.ok) return;
          const text = await resp.text();
          if (!text || text.length > 320 * 1024 || !text.trimStart().startsWith("#EXTM3U")) return;
          const pl = parseHlsPlaylistText(text, vUrl);
          if (!pl || !pl.durationSec) return;

          const mapNow = genericMediaByTab.get(tabId);
          if (!mapNow) return;
          mapNow.set(vUrl, {
            url: vUrl,
            ext: "m3u8",
            kind: "hls",
            size: 0,
            contentType: "application/vnd.apple.mpegurl",
            referer: referer || "",
            origin: origin || "",
            isMaster: false,
            variants: [],
            durationSec: pl.durationSec || 0,
            guessedHeight: guessHeightFromUrl(vUrl),
            rawM3u8: text,
            ts: Date.now()
          });
        } catch (_) {
          clearTimeout(timer);
        }
      })
    );
  } catch (_) {}
}

async function fetchAndParseHlsInChrome(tabId, m3u8Url) {
  if (!m3u8Url || hlsParseInFlight.has(m3u8Url)) return;
  hlsParseInFlight.add(m3u8Url);
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 4500);
    const resp = await fetch(m3u8Url, {
      method: "GET",
      credentials: "include",
      signal: controller.signal
    });
    clearTimeout(timer);
    if (!resp.ok) return;
    const text = await resp.text();
    if (!text || text.length > 512 * 1024) return;
    const parsed = parseHlsPlaylistText(text, m3u8Url);
    if (!parsed) return;

    const tabMap = genericMediaByTab.get(tabId);
    if (!tabMap) return;
    const existing = tabMap.get(m3u8Url);
    if (!existing) return;

    existing.isMaster = parsed.isMaster;
    existing.variants = parsed.variants || [];
    existing.durationSec = parsed.durationSec || 0;
    existing.guessedHeight = guessHeightFromUrl(m3u8Url);
    if (text.length <= 320 * 1024) {
      existing.rawM3u8 = text;
    }
    existing.ts = Date.now();
    notifyTopFrameMedia(tabId, true);

    // On TeraBox `/share/streaming`, prefetch 1080p/720p/480p/360p playlists over Chrome's live HTTP/2 connection!
    if (isTeraBoxUrl(m3u8Url) && /\/share\/streaming/i.test(m3u8Url)) {
      prefetchTeraBoxStreamingVariants(tabId, m3u8Url, existing.referer, existing.origin);
    }
  } catch (_) {
    // Ignore CORS/network errors — fallback stays intact
  } finally {
    hlsParseInFlight.delete(m3u8Url);
  }
}

const TERABOX_HOST_RE =
  /(?:^|\.)(?:terabox|teraboxapp|1024terabox|1024tera|1024box|1024-terabox|tera1024box|freeterabox|teraboxfree|teraboxlite|4funbox|mirrobox|nephobox|momerybox|tibibox|gibibox|pebibox|teraboxlink|teraboxshare|terasharelink|terasharefile|terafileshare|dubox|bestclouddrive)\.[a-z]+$|fancybox\.in$/i;

function isTeraBoxUrl(urlStr) {
  try {
    return TERABOX_HOST_RE.test(new URL(urlStr).hostname);
  } catch (_) {
    return false;
  }
}

function classifyMediaFromUrl(urlStr) {
  try {
    const parsed = new URL(urlStr);
    const full = parsed.pathname + parsed.search;
    if (SKIP_MEDIA_URL_RE.test(urlStr)) return null;
    // Detect TeraBox `/share/streaming` and extensionless HLS endpoints (`type=M3U8_...`, `format=m3u8`)
    if (
      /\/share\/streaming/i.test(parsed.pathname) ||
      /[?&](?:type|format|mime)=[^&#]*(?:m3u8|mpegurl)/i.test(parsed.search)
    ) {
      return { ext: "m3u8", kind: "hls" };
    }
    const m = full.match(MEDIA_URL_EXT_RE);
    if (!m) return null;
    const ext = m[1].toLowerCase();
    const kind = ext === "m3u8" ? "hls" : ext === "mpd" ? "dash" : "direct";
    return { ext, kind };
  } catch (_) {
    return null;
  }
}

function classifyMediaFromContentType(ctHeader, clBytes) {
  const ct = String(ctHeader || "").split(";")[0].trim().toLowerCase();
  if (!ct) return null;
  if (
    ct === "application/vnd.apple.mpegurl" ||
    ct === "application/x-mpegurl" ||
    ct === "audio/mpegurl" ||
    ct === "audio/x-mpegurl"
  ) {
    return { ext: "m3u8", kind: "hls" };
  }
  if (ct === "application/dash+xml") {
    return { ext: "mpd", kind: "dash" };
  }
  if (ct.startsWith("video/")) {
    // Ignore tiny video tracking pixels or sub-150 KB preview clips when Content-Length is known
    if (clBytes > 0 && clBytes < 150 * 1024) return null;
    if (ct === "video/mp2t") return null; // Individual HLS .ts transport chunks
    const sub = ct.slice(6);
    const extMap = {
      mp4: "mp4",
      webm: "webm",
      "x-matroska": "mkv",
      quicktime: "mov",
      "x-flv": "flv",
      "x-m4v": "m4v",
      ogg: "ogv"
    };
    return { ext: extMap[sub] || "mp4", kind: "direct" };
  }
  return null;
}

function notifyTopFrameMedia(tabId, force = false) {
  if (typeof tabId !== "number" || tabId < 0) return;
  const now = Date.now();
  const prev = lastTabNotifyTs.get(tabId) || 0;
  if (!force && now - prev < 450) return;
  lastTabNotifyTs.set(tabId, now);

  const media = getGenericMediaForTab(tabId);
  const iframes = getIframeVideosForTab(tabId);
  try {
    chrome.tabs.sendMessage(
      tabId,
      { type: "TAB_MEDIA_DETECTED", media, iframes },
      { frameId: 0 },
      () => {
        void chrome.runtime.lastError;
      }
    );
  } catch (_) {}
}

function recordGenericMedia(tabId, info) {
  if (typeof tabId !== "number" || tabId < 0 || !info || !info.url) return;
  if (info.url.includes("googlevideo.com")) return;
  let mediaUrl = info.url;
  let hadFbByteRange = false;
  if (mediaUrl.includes("fbcdn.net")) {
    try {
      const fbu = new URL(mediaUrl);
      if (fbu.searchParams.has("bytestart") || fbu.searchParams.has("byteend")) {
        fbu.searchParams.delete("bytestart");
        fbu.searchParams.delete("byteend");
        mediaUrl = fbu.toString();
        hadFbByteRange = true;
      }
    } catch (_) {}
  }
  let tabMap = genericMediaByTab.get(tabId);
  if (!tabMap) {
    tabMap = new Map();
    genericMediaByTab.set(tabId, tabMap);
  }
  const existing = tabMap.get(mediaUrl);
  const reqHdr = mediaReqHeaders.get(info.url) || mediaReqHeaders.get(mediaUrl) || {};
  const kind = info.kind || (existing && existing.kind) || "direct";
  // NEVER record the tiny .m3u8/.mpd text manifest OR partial fbcdn byte-range size as full video size!
  const incomingSize = hadFbByteRange ? 0 : info.size || 0;
  const cleanSize =
    kind === "hls" || kind === "dash"
      ? 0
      : Math.max(incomingSize, (existing && existing.size) || 0);

  const merged = {
    url: mediaUrl,
    ext: info.ext || (existing && existing.ext) || "mp4",
    kind,
    size: cleanSize,
    contentType: info.contentType || (existing && existing.contentType) || "",
    referer: reqHdr.referer || info.referer || (existing && existing.referer) || "",
    origin: reqHdr.origin || info.origin || (existing && existing.origin) || "",
    isMaster: Boolean(existing && existing.isMaster),
    variants: (existing && existing.variants) || [],
    durationSec: (existing && existing.durationSec) || 0,
    guessedHeight: guessHeightFromUrl(mediaUrl),
    rawM3u8: (existing && existing.rawM3u8) || "",
    ts: Date.now()
  };
  tabMap.set(mediaUrl, merged);
  // Keep newest 16 distinct media streams per tab
  if (tabMap.size > 16) {
    const oldestKey = tabMap.keys().next().value;
    if (oldestKey) tabMap.delete(oldestKey);
  }

  // Automatically parse HLS (.m3u8) master playlists inside Chrome to extract ALL real resolutions!
  if (kind === "hls" && (!existing || (!existing.variants.length && !existing.durationSec))) {
    fetchAndParseHlsInChrome(tabId, mediaUrl);
  }

  notifyTopFrameMedia(tabId, !existing);
}

function getGenericMediaForTab(tabId) {
  if (typeof tabId !== "number" || tabId < 0) return [];
  const tabMap = genericMediaByTab.get(tabId);
  if (!tabMap) return [];
  const now = Date.now();
  const list = [];
  for (const [k, item] of tabMap.entries()) {
    if (now - item.ts < 15 * 60 * 1000) {
      list.push(item);
    } else {
      tabMap.delete(k);
    }
  }
  // Prefer direct MP4/WebM with known size & master HLS/DASH playlists first
  list.sort((a, b) => {
    const score = (x) =>
      (x.kind === "direct" && x.size > 0 ? 4 : x.kind === "hls" || x.kind === "dash" ? 3 : 2);
    return score(b) - score(a) || b.size - a.size || b.ts - a.ts;
  });
  return list.slice(0, 12);
}

function getIframeVideosForTab(tabId) {
  if (typeof tabId !== "number" || tabId < 0) return [];
  const tabMap = iframeVideosByTab.get(tabId);
  if (!tabMap) return [];
  const now = Date.now();
  const out = [];
  for (const [k, v] of tabMap.entries()) {
    if (now - v.ts < 10 * 60 * 1000) {
      out.push(v);
    } else {
      tabMap.delete(k);
    }
  }
  return out;
}

if (chrome.webRequest && chrome.webRequest.onBeforeRequest) {
  // 1) YouTube local-GGC googlevideo.com stream sniffer
  chrome.webRequest.onBeforeRequest.addListener(
    (details) => {
      try {
        if (details.method !== "GET" || details.tabId < 0) return;
        const parsed = new URL(details.url);
        if (!parsed.hostname.endsWith(".googlevideo.com")) return;
        if (!parsed.pathname.includes("/videoplayback")) return;
        // Skip SABR binary muxed requests that are not standalone HTTP streams
        if (parsed.searchParams.get("sabr") === "1") return;
        const itag = parsed.searchParams.get("itag") || "";
        const clen = parseInt(parsed.searchParams.get("clen") || "0", 10) || 0;
        const mime = parsed.searchParams.get("mime") || "";
        if (!itag || clen <= 0) return;

        for (const p of STRIP_YT_PARAMS) {
          parsed.searchParams.delete(p);
        }
        const cleanUrl = parsed.toString();

        let entry = sniffedStreamsByTab.get(details.tabId);
        if (!entry) {
          entry = { streams: {}, ts: Date.now() };
          sniffedStreamsByTab.set(details.tabId, entry);
        }
        entry.ts = Date.now();
        entry.streams[itag] = {
          url: cleanUrl,
          itag,
          clen,
          mime,
          ts: Date.now()
        };
      } catch (_) {}
    },
    { urls: ["https://*.googlevideo.com/videoplayback*"] }
  );

  // 2) Universal Any-Site Video & Stream URL Sniffer (.mp4/.webm/.m3u8/.mpd)
  chrome.webRequest.onBeforeRequest.addListener(
    (details) => {
      try {
        if (details.method !== "GET" || details.tabId < 0) return;
        const cls = classifyMediaFromUrl(details.url);
        if (!cls) return;
        recordGenericMedia(details.tabId, {
          url: details.url,
          ext: cls.ext,
          kind: cls.kind,
          referer: details.initiator || details.documentUrl || ""
        });
      } catch (_) {}
    },
    { urls: ["http://*/*", "https://*/*"] }
  );
}

if (chrome.webRequest && chrome.webRequest.onBeforeSendHeaders) {
  // Capture Chrome's exact outgoing Origin & Referer headers for sniffed media URLs
  chrome.webRequest.onBeforeSendHeaders.addListener(
    (details) => {
      try {
        if (details.method !== "GET" || details.tabId < 0) return;
        if (!classifyMediaFromUrl(details.url)) return;
        let referer = "";
        let origin = "";
        for (const h of details.requestHeaders || []) {
          const n = (h.name || "").toLowerCase();
          if (n === "referer") referer = h.value || "";
          else if (n === "origin") origin = h.value || "";
        }
        if (referer || origin) {
          mediaReqHeaders.set(details.url, { referer, origin, ts: Date.now() });
          if (mediaReqHeaders.size > 60) {
            const firstKey = mediaReqHeaders.keys().next().value;
            if (firstKey) mediaReqHeaders.delete(firstKey);
          }
          const tabMap = genericMediaByTab.get(details.tabId);
          if (tabMap && tabMap.has(details.url)) {
            const item = tabMap.get(details.url);
            if (referer) item.referer = referer;
            if (origin) item.origin = origin;
          }
        }
      } catch (_) {}
    },
    { urls: ["http://*/*", "https://*/*"] },
    ["requestHeaders"]
  );
}

if (chrome.webRequest && chrome.webRequest.onHeadersReceived) {
  // 3) Universal Content-Type Video / HLS / DASH Response Sniffer
  chrome.webRequest.onHeadersReceived.addListener(
    (details) => {
      try {
        if (details.method !== "GET" || details.tabId < 0) return;
        if (details.statusCode < 200 || details.statusCode >= 400) return;
        if (details.url.includes("googlevideo.com")) return;
        const headers = details.responseHeaders || [];
        let ct = "";
        let cl = 0;
        for (const h of headers) {
          const name = (h.name || "").toLowerCase();
          if (name === "content-type") ct = h.value || "";
          else if (name === "content-length") cl = parseInt(h.value || "0", 10) || 0;
        }
        const cls = classifyMediaFromContentType(ct, cl);
        if (!cls) return;
        recordGenericMedia(details.tabId, {
          url: details.url,
          ext: cls.ext,
          kind: cls.kind,
          size: cl,
          contentType: ct,
          referer: details.initiator || details.documentUrl || ""
        });
      } catch (_) {}
    },
    { urls: ["http://*/*", "https://*/*"] },
    ["responseHeaders"]
  );
}

if (chrome.tabs) {
  chrome.tabs.onRemoved.addListener((tabId) => {
    sniffedStreamsByTab.delete(tabId);
    genericMediaByTab.delete(tabId);
    iframeVideosByTab.delete(tabId);
    lastTabNotifyTs.delete(tabId);
  });
  chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
    if (changeInfo.url) {
      sniffedStreamsByTab.delete(tabId);
      genericMediaByTab.delete(tabId);
      iframeVideosByTab.delete(tabId);
      lastTabNotifyTs.delete(tabId);
    }
  });
}

function getSniffedStreamsForTab(tabId) {
  if (typeof tabId !== "number" || tabId < 0) return {};
  const entry = sniffedStreamsByTab.get(tabId);
  if (!entry) return {};
  // Only return fresh streams captured within the last 10 minutes
  const now = Date.now();
  const out = {};
  for (const [itag, info] of Object.entries(entry.streams)) {
    if (now - info.ts < 10 * 60 * 1000) {
      out[itag] = info;
    }
  }
  return out;
}

async function getSettings() {
  const stored = await chrome.storage.sync.get(DEFAULT_SETTINGS);
  return { ...DEFAULT_SETTINGS, ...stored };
}

function getBaseUrl(port) {
  return `http://127.0.0.1:${port || 9614}`;
}

async function pingDesktopApp(port) {
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 900);
    const resp = await fetch(`${getBaseUrl(port)}/api/ping`, {
      method: "GET",
      signal: controller.signal
    });
    clearTimeout(timer);
    if (!resp.ok) return null;
    return await resp.json();
  } catch (_) {
    return null;
  }
}

async function getCookieHeaderForUrl(url) {
  try {
    const cookies = await chrome.cookies.getAll({ url });
    const map = new Map();
    let tbHomeDom = "";
    for (const c of cookies) {
      if (c && c.name && c.value) {
        map.set(c.name, c.value);
        if (c.name === "ndus" && !tbHomeDom && c.domain) {
          tbHomeDom = String(c.domain).replace(/^\.+/, "");
        }
      }
    }
    // TeraBox users often log in on terabox.com / 1024terabox.com / dm.terabox.app across sibling mirrors!
    // Harvest `ndus`, `ndut_fmt`, `TSID`, `browserid`, `csrfToken`, `lang`, `BDUSS` across ANY TeraBox mirror.
    if (isTeraBoxUrl(url)) {
      let curHost = "";
      try {
        curHost = new URL(url).hostname.toLowerCase();
      } catch (_) {}
      if (map.has("ndus") && curHost && !tbHomeDom) {
        tbHomeDom = curHost;
      }
      for (const ckName of ["ndus", "ndut_fmt", "TSID", "browserid", "csrfToken", "lang", "BDUSS"]) {
        if (map.has(ckName)) continue;
        try {
          const allMatches = await chrome.cookies.getAll({ name: ckName });
          // Prefer cookies matching current URL root domain first, then any TeraBox mirror
          let chosen = null;
          for (const ec of allMatches) {
            const dom = String((ec && ec.domain) || "").replace(/^\.+/, "").toLowerCase();
            if (!ec || !ec.value || !TERABOX_HOST_RE.test(dom)) continue;
            if (curHost && (curHost === dom || curHost.endsWith("." + dom))) {
              chosen = { val: ec.value, dom };
              break;
            }
            if (!chosen) {
              chosen = { val: ec.value, dom };
            }
          }
          if (chosen) {
            map.set(ckName, chosen.val);
            if (ckName === "ndus" && !tbHomeDom) {
              tbHomeDom = chosen.dom;
            }
          }
        } catch (_) {}
      }
      if (tbHomeDom) {
        map.set("__tb_home_dom", tbHomeDom);
      }
    }
    return Array.from(map.entries())
      .map(([k, v]) => `${k}=${v}`)
      .join("; ");
  } catch (_) {
    return "";
  }
}

async function postToTurboIDM(endpoint, payload, port, timeoutMs = 15000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const resp = await fetch(`${getBaseUrl(port)}${endpoint}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: controller.signal
    });
    clearTimeout(timer);
    const data = await resp.json().catch(() => ({}));
    return { ok: resp.ok, status: resp.status, data };
  } catch (err) {
    clearTimeout(timer);
    return { ok: false, status: 0, error: String(err) };
  }
}

// Register Classic IDM Context Menus on install
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    void chrome.runtime.lastError;
    chrome.contextMenus.create(
      {
        id: "turboidm-download-link",
        title: "Download with TurboIDM",
        contexts: ["link", "image", "audio", "video"]
      },
      () => void chrome.runtime.lastError
    );
    chrome.contextMenus.create(
      {
        id: "turboidm-grab-video",
        title: "Download Video with TurboIDM",
        contexts: ["page", "video", "link"]
      },
      () => void chrome.runtime.lastError
    );
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  const settings = await getSettings();
  if (info.menuItemId === "turboidm-download-link") {
    const targetUrl = info.linkUrl || info.srcUrl;
    if (!targetUrl || !targetUrl.startsWith("http")) return;
    const cookies = await getCookieHeaderForUrl(targetUrl);
    await postToTurboIDM(
      "/api/download",
      {
        url: targetUrl,
        referrer: info.pageUrl || (tab && tab.url) || "",
        cookies,
        userAgent: navigator.userAgent
      },
      settings.port
    );
  } else if (info.menuItemId === "turboidm-grab-video") {
    const targetUrl = info.linkUrl || info.srcUrl || (tab && tab.url) || "";
    if (!targetUrl.startsWith("http")) return;
    await postToTurboIDM(
      "/api/video",
      { url: targetUrl, title: (tab && tab.title) || "" },
      settings.port
    );
  }
});

// ================================================================
// ★ CORE CHROME DOWNLOAD HIJACK — DUAL-LOCK ENGINE (Real IDM Style) ★
// Why Chrome's native "Save As" dialog previously appeared:
//   `downloads.onCreated` is non-blocking — while awaiting async storage/HTTP,
//   Chromium's C++ DownloadTargetDeterminer rushed ahead and opened Win32 "Save As"!
// Solution (exact Real IDM architecture):
//   1. Synchronous `cachedSettings` in RAM + `downloads.onDeterminingFilename` returning `true`
//      SYNCHRONOUSLY -> freezes Chromium BEFORE "Save As" can ever open!
//   2. Immediately `downloads.cancel` + `downloads.erase` FIRST, then POST to TurboIDM!
//   3. `downloads.setUiOptions({ enabled: false })` hides Chrome's download bubble while active!
//   4. `downloads.onCreated` (300ms fallback) + `downloads.onChanged` cleanup catch every edge case!
// ================================================================

let cachedSettings = { ...DEFAULT_SETTINGS };
const hijackedDownloadIds = new Set();
const recentForwardedUrls = new Map();
const SKIP_WEBPAGE_MIMES = new Set([
  "text/html",
  "application/xhtml+xml",
  "multipart/related",
  "application/x-mimearchive"
]);

function refreshCachedSettings() {
  try {
    chrome.storage.sync.get(DEFAULT_SETTINGS, (stored) => {
      if (!chrome.runtime.lastError && stored) {
        cachedSettings = { ...DEFAULT_SETTINGS, ...stored };
        updateChromeDownloadUiState();
      }
    });
  } catch (_) {}
}

refreshCachedSettings();

if (chrome.storage && chrome.storage.onChanged) {
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "sync") {
      for (const [k, v] of Object.entries(changes)) {
        cachedSettings[k] = v.newValue !== undefined ? v.newValue : DEFAULT_SETTINGS[k];
      }
      updateChromeDownloadUiState();
    }
  });
}

function setChromeDownloadUiEnabled(enabled) {
  try {
    if (chrome.downloads && typeof chrome.downloads.setUiOptions === "function") {
      chrome.downloads.setUiOptions({ enabled: Boolean(enabled) }, () => {
        void chrome.runtime.lastError;
      });
    }
  } catch (_) {}
}

async function updateChromeDownloadUiState() {
  if (!cachedSettings.enabled || cachedSettings.takeoverAllDownloads === false) {
    setChromeDownloadUiEnabled(true);
    return;
  }
  const alive = await pingDesktopApp(cachedSettings.port);
  // Hide Chrome's built-in download bubble/shelf ONLY when TurboIDM desktop app is running!
  setChromeDownloadUiEnabled(!alive);
  if (alive && alive.version) {
    maybeAutoReloadUpdatedExtension(alive.version);
  }
}

function maybeAutoReloadUpdatedExtension(desktopVersion) {
  try {
    const extVersion = chrome.runtime.getManifest().version || "";
    if (!desktopVersion || !extVersion || desktopVersion === extVersion) return;
    chrome.storage.local.get({ lastAutoReloadVersion: "" }, (st) => {
      if (st && st.lastAutoReloadVersion === desktopVersion) return;
      chrome.storage.local.set({ lastAutoReloadVersion: desktopVersion }, () => {
        setTimeout(() => {
          try {
            chrome.runtime.reload();
          } catch (_) {}
        }, 400);
      });
    });
  } catch (_) {}
}

updateChromeDownloadUiState();

function isExcludedDomainUrl(url, excludedList) {
  if (!Array.isArray(excludedList) || excludedList.length === 0) return false;
  try {
    const host = new URL(url).hostname.toLowerCase();
    for (const raw of excludedList) {
      const d = String(raw || "").trim().toLowerCase();
      if (d && (host === d || host.endsWith("." + d))) return true;
    }
  } catch (_) {}
  return false;
}

function isIgnoredFileOrMime(filename, mimeType, ignoredExts) {
  const mime = String(mimeType || "").split(";")[0].trim().toLowerCase();
  if (mime && SKIP_WEBPAGE_MIMES.has(mime)) return true;
  const cleanName = String(filename || "").split(/[\\/]/).pop() || "";
  const ext = cleanName.includes(".") ? cleanName.split(".").pop().toLowerCase() : "";
  if (ext && Array.isArray(ignoredExts) && ignoredExts.includes(ext)) return true;
  return false;
}

function wasUrlJustForwarded(url) {
  const now = Date.now();
  for (const [k, ts] of recentForwardedUrls.entries()) {
    if (now - ts > 3500) recentForwardedUrls.delete(k);
  }
  return recentForwardedUrls.has(url);
}

function markUrlForwarded(url) {
  recentForwardedUrls.set(url, Date.now());
}

function safeSuggest(suggestFn) {
  if (typeof suggestFn !== "function") return;
  try {
    suggestFn();
  } catch (_) {}
}

function cancelAndEraseDownload(downloadId) {
  return new Promise((resolve) => {
    try {
      chrome.downloads.cancel(downloadId, () => {
        void chrome.runtime.lastError;
        chrome.downloads.erase({ id: downloadId }, () => {
          void chrome.runtime.lastError;
          resolve();
        });
        // Second erase pass 180ms later ensures zero lingering 'Canceled' item in Chrome UI
        setTimeout(() => {
          try {
            chrome.downloads.erase({ id: downloadId }, () => void chrome.runtime.lastError);
          } catch (_) {}
        }, 180);
      });
    } catch (_) {
      resolve();
    }
  });
}

function flashHijackBadge() {
  try {
    chrome.action.setBadgeText({ text: "IDM" });
    chrome.action.setBadgeBackgroundColor({ color: "#1A8718" });
    setTimeout(() => {
      try {
        chrome.action.setBadgeText({ text: "" });
      } catch (_) {}
    }, 2500);
  } catch (_) {}
}

async function handoffDownloadToTurboIDM(item, settings, sourceTag) {
  const url = item.finalUrl || item.url || "";
  const cleanName = (item.filename || "").split(/[\\/]/).pop() || "";
  const knownSize =
    item.totalBytes && item.totalBytes > 0
      ? item.totalBytes
      : item.fileSize && item.fileSize > 0
        ? item.fileSize
        : 0;
  const reqHdr = mediaReqHeaders.get(url) || mediaReqHeaders.get(item.url || "") || {};
  const referrer = item.referrer || reqHdr.referer || "";
  const cookies = await getCookieHeaderForUrl(url);

  const res = await postToTurboIDM(
    "/api/download",
    {
      url,
      filename: cleanName,
      referrer,
      cookies,
      userAgent: navigator.userAgent,
      fileSize: knownSize,
      mimeType: item.mime || "",
      hijackedFrom: sourceTag
    },
    settings.port,
    5000
  );
  if (res.ok) {
    flashHijackBadge();
  }
  return res.ok;
}

// ★ LOCK #1: Synchronous `onDeterminingFilename` Blocker (BLOCKS Chrome "Save As" 100%!) ★
if (chrome.downloads && chrome.downloads.onDeterminingFilename) {
  chrome.downloads.onDeterminingFilename.addListener((item, suggest) => {
    if (!cachedSettings.enabled || cachedSettings.takeoverAllDownloads === false) {
      return false;
    }
    const url = item.finalUrl || item.url || "";
    if (!url.startsWith("http://") && !url.startsWith("https://")) {
      return false;
    }
    if (isExcludedDomainUrl(url, cachedSettings.excludedDomains)) {
      return false;
    }
    if (isIgnoredFileOrMime(item.filename, item.mime, cachedSettings.ignoredExtensions)) {
      return false;
    }
    const minBytes = (cachedSettings.minSizeKB || 0) * 1024;
    const knownBytes =
      item.totalBytes && item.totalBytes > 0
        ? item.totalBytes
        : item.fileSize && item.fileSize > 0
          ? item.fileSize
          : 0;
    if (minBytes > 0 && knownBytes > 0 && knownBytes < minBytes) {
      return false;
    }

    // Returning `true` synchronously FREEZES Chromium's DownloadTargetDeterminer right here,
    // strictly BEFORE the Windows "Save As" dialog (`GetSaveFileNameW`) can ever open!
    (async () => {
      try {
        const settings = await getSettings();
        if (!settings.enabled || settings.takeoverAllDownloads === false) {
          setChromeDownloadUiEnabled(true);
          safeSuggest(suggest);
          return;
        }
        const alive = await pingDesktopApp(settings.port);
        if (!alive) {
          setChromeDownloadUiEnabled(true);
          safeSuggest(suggest);
          return;
        }

        setChromeDownloadUiEnabled(false);
        if (alive.version) maybeAutoReloadUpdatedExtension(alive.version);

        hijackedDownloadIds.add(item.id);
        setTimeout(() => hijackedDownloadIds.delete(item.id), 30000);

        // 1) Cancel & erase in Chrome FIRST while DownloadTargetDeterminer is still frozen!
        await cancelAndEraseDownload(item.id);
        safeSuggest(suggest);

        // 2) Send exact URL + filename + fileSize + cookies to TurboIDM Desktop App
        if (!wasUrlJustForwarded(url)) {
          markUrlForwarded(url);
          await handoffDownloadToTurboIDM(item, settings, "onDeterminingFilename");
        }
      } catch (_) {
        safeSuggest(suggest);
      }
    })();

    return true;
  });
}

// ★ LOCK #2: `onCreated` 300ms Backup Guard + `onChanged` Cleanup ★
chrome.downloads.onCreated.addListener((item) => {
  if (!cachedSettings.enabled || cachedSettings.takeoverAllDownloads === false) return;
  const initialUrl = item.finalUrl || item.url || "";
  if (!initialUrl.startsWith("http://") && !initialUrl.startsWith("https://")) return;
  if (isExcludedDomainUrl(initialUrl, cachedSettings.excludedDomains)) return;

  // Give `onDeterminingFilename` (fires in ~1-5ms) priority so it blocks "Save As" cleanly;
  // only step in if `onDeterminingFilename` didn't already intercept this download ID!
  setTimeout(async () => {
    if (hijackedDownloadIds.has(item.id)) return;
    const settings = await getSettings();
    if (!settings.enabled || settings.takeoverAllDownloads === false) return;

    let latest = item;
    try {
      const found = await chrome.downloads.search({ id: item.id });
      if (found && found[0]) latest = found[0];
    } catch (_) {}

    if (hijackedDownloadIds.has(item.id)) return;
    if (latest.state && latest.state !== "in_progress") return;

    const url = latest.finalUrl || latest.url || "";
    if (!url.startsWith("http://") && !url.startsWith("https://")) return;
    if (isExcludedDomainUrl(url, settings.excludedDomains)) return;
    if (isIgnoredFileOrMime(latest.filename, latest.mime, settings.ignoredExtensions)) return;

    const minBytes = (settings.minSizeKB || 0) * 1024;
    const knownBytes =
      latest.totalBytes && latest.totalBytes > 0
        ? latest.totalBytes
        : latest.fileSize && latest.fileSize > 0
          ? latest.fileSize
          : 0;
    if (minBytes > 0 && knownBytes > 0 && knownBytes < minBytes) return;

    const alive = await pingDesktopApp(settings.port);
    if (!alive) {
      setChromeDownloadUiEnabled(true);
      return;
    }

    setChromeDownloadUiEnabled(false);
    hijackedDownloadIds.add(item.id);
    setTimeout(() => hijackedDownloadIds.delete(item.id), 30000);

    await cancelAndEraseDownload(item.id);
    if (!wasUrlJustForwarded(url)) {
      markUrlForwarded(url);
      await handoffDownloadToTurboIDM(latest, settings, "onCreated_fallback");
    }
  }, 300);
});

if (chrome.downloads && chrome.downloads.onChanged) {
  chrome.downloads.onChanged.addListener((delta) => {
    if (delta && hijackedDownloadIds.has(delta.id) && delta.state && delta.state.current === "interrupted") {
      try {
        chrome.downloads.erase({ id: delta.id }, () => void chrome.runtime.lastError);
      } catch (_) {}
    }
  });
}

// Handle messages from content.js (floating IDM video bar + dropdown) & popup.js
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  const safeReply = (data) => {
    try {
      sendResponse(data);
    } catch (_) {}
  };
  (async () => {
    try {
      const settings = await getSettings();

      if (msg.type === "IFRAME_VIDEO_DETECTED") {
        const tabId = sender.tab ? sender.tab.id : -1;
        if (tabId >= 0) {
          let map = iframeVideosByTab.get(tabId);
          if (!map) {
            map = new Map();
            iframeVideosByTab.set(tabId, map);
          }
          const key = `${sender.frameId || 0}:${msg.frameUrl || ""}`;
          map.set(key, {
            frameId: sender.frameId || 0,
            frameUrl: msg.frameUrl || "",
            title: msg.title || "",
            directStreams: Array.isArray(msg.directStreams) ? msg.directStreams : [],
            playing: Boolean(msg.playing),
            width: Number(msg.width || 0),
            height: Number(msg.height || 0),
            ts: Date.now()
          });
          notifyTopFrameMedia(tabId, Boolean(msg.playing));
        }
        safeReply({ ok: true });
        return;
      }

      if (msg.type === "GET_TAB_MEDIA_STATE") {
        const tabId = sender.tab ? sender.tab.id : -1;
        safeReply({
          ok: true,
          media: getGenericMediaForTab(tabId),
          iframes: getIframeVideosForTab(tabId)
        });
        return;
      }

      if (msg.type === "FETCH_VIDEO_FORMATS") {
        const rawTargetUrl = msg.url || (sender.tab && sender.tab.url) || "";
        const targetUrl = normalizePageVideoUrl(rawTargetUrl);
        if (!targetUrl.startsWith("http")) {
          safeReply({ ok: false, offline: false, error: "Invalid video URL" });
          return;
        }

        const tabId = sender.tab ? sender.tab.id : -1;
        const sniffedMedia = getGenericMediaForTab(tabId);
        // Include active TeraBox `fid` in cache key so switching episodes in a folder updates immediately!
        let activeFid = "";
        for (const m of sniffedMedia) {
          if (m && m.url && /\/share\/streaming/i.test(m.url)) {
            try {
              activeFid = new URL(m.url).searchParams.get("fid") || "";
              if (activeFid) break;
            } catch (_) {}
          }
        }
        const cookieUrl = targetUrl.includes("youtube.com")
          ? "https://www.youtube.com/"
          : targetUrl;
        const chromeCookies = await getCookieHeaderForUrl(cookieUrl);
        const tbAuthTag = isTeraBoxUrl(targetUrl)
          ? /(?:^|;\s*)ndus=[^;]{12,}/.test(chromeCookies)
            ? "#ndus=1"
            : "#ndus=0"
          : "";
        const cacheKey = `${activeFid ? `${targetUrl}#fid=${activeFid}` : targetUrl}${tbAuthTag}`;

        if (!msg.force) {
          const cached = formatCache.get(cacheKey);
          if (cached && Date.now() - cached.ts < CACHE_TTL_MS) {
            safeReply({ ok: true, ...cached.data });
            return;
          }
        }

        const alive = await pingDesktopApp(settings.port);
        if (!alive) {
          safeReply({ ok: false, offline: true, error: "TurboIDM desktop app is not running." });
          return;
        }

        // yt-dlp / TeraBox extraction
        const chromeStreams = getSniffedStreamsForTab(tabId);
        const res = await postToTurboIDM(
          "/api/video/formats",
          {
            url: targetUrl,
            force: Boolean(msg.force),
            chrome_streams: chromeStreams,
            sniffed_media: sniffedMedia,
            active_title: String(msg.title || ""),
            chrome_cookies: chromeCookies,
            chrome_ua: navigator.userAgent
          },
          settings.port,
          28000
        );

        if (res.ok && res.data && !res.data.error) {
          formatCache.set(cacheKey, { ts: Date.now(), data: res.data });
          safeReply({ ok: true, ...res.data });
        } else {
          safeReply({
            ok: false,
            offline: false,
            error: (res.data && res.data.error) || res.error || "Could not extract video formats."
          });
        }
        return;
      }

      if (msg.type === "DOWNLOAD_VIDEO_FORMAT") {
        const alive = await pingDesktopApp(settings.port);
        if (!alive) {
          safeReply({ ok: false, error: "TurboIDM desktop app is not running." });
          return;
        }
        const dlUrl = normalizePageVideoUrl(msg.url || (sender.tab && sender.tab.url) || "");
        const tabId = sender.tab ? sender.tab.id : -1;
        const chromeStreams = getSniffedStreamsForTab(tabId);
        const directTarget = msg.direct_src_only || dlUrl;
        const cookieUrl = dlUrl.includes("youtube.com")
          ? "https://www.youtube.com/"
          : directTarget;
        const chromeCookies = await getCookieHeaderForUrl(cookieUrl);
        const res = await postToTurboIDM(
          "/api/video/download",
          {
            url: dlUrl,
            page_url: normalizePageVideoUrl(msg.page_url || (sender.tab && sender.tab.url) || dlUrl),
            title: msg.title || (sender.tab && sender.tab.title) || "",
            format_id: msg.format_id || "",
            ext: msg.ext || "mp4",
            resolution: msg.resolution || "",
            filesize: msg.filesize || 0,
            is_audio_only: Boolean(msg.is_audio_only),
            idm_label: msg.idm_label || "",
            download_all: Boolean(msg.download_all),
            direct_src_only: msg.direct_src_only || "",
            filename: msg.filename || "",
            direct_url: msg.direct_url || "",
            direct_audio_url: msg.direct_audio_url || "",
            video_exact_size: msg.video_exact_size || 0,
            audio_exact_size: msg.audio_exact_size || 0,
            referer: msg.referer || (sender.tab && sender.tab.url) || dlUrl,
            origin: msg.origin || "",
            chrome_streams: chromeStreams,
            chrome_cookies: chromeCookies,
            chrome_ua: navigator.userAgent,
            show_file_info: Boolean(settings.showFileInfo)
          },
          settings.port,
          8000
        );
        safeReply({ ok: res.ok, error: res.error || "" });
        return;
      }

      if (msg.type === "GRAB_VIDEO") {
        const targetUrl = msg.url || (sender.tab && sender.tab.url) || "";
        const alive = await pingDesktopApp(settings.port);
        if (!alive) {
          safeReply({ ok: false, error: "TurboIDM desktop app is not running." });
          return;
        }
        const res = await postToTurboIDM(
          "/api/video",
          { url: targetUrl, title: msg.title || (sender.tab && sender.tab.title) || "" },
          settings.port,
          8000
        );
        safeReply({ ok: res.ok });
        return;
      }

      if (msg.type === "CHECK_STATUS") {
        const ping = await pingDesktopApp(settings.port);
        if (!ping) {
          safeReply({ online: false });
          return;
        }
        try {
          const resp = await fetch(`${getBaseUrl(settings.port)}/api/status`);
          const status = await resp.json();
          safeReply({ online: true, app: ping.app, version: ping.version, ...status });
        } catch (_) {
          safeReply({ online: true, app: ping.app, version: ping.version });
        }
      }
    } catch (err) {
      safeReply({ ok: false, error: String(err) });
    }
  })();
  return true;
});
