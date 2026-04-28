const CORS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
  'Access-Control-Allow-Headers': 'Authorization, Content-Type, Range',
};

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { ...CORS, 'Content-Type': 'application/json' },
  });
}

function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

function retryDelay(attempt) {
  return Math.min(4000, 300 * (2 ** (attempt - 1))) + Math.floor(Math.random() * 200);
}

function isRetryableProxyError(error, status) {
  if ([516, 523, 524, 502, 503, 504].includes(status)) return true;
  const msg = String(error?.message || error || '').toLowerCase();
  return msg.includes('content-length') ||
    msg.includes('exceeds response body') ||
    msg.includes('terminated') ||
    msg.includes('internal_error') ||
    msg.includes('http/2') ||
    msg.includes('network') ||
    msg.includes('body');
}

export async function onRequest(context) {
  const { request } = context;

  if (request.method === 'OPTIONS') {
    return new Response(null, { status: 204, headers: CORS });
  }

  const url = new URL(request.url);
  const raw = url.searchParams.get('url');
  if (!raw) return json({ error: 'Missing ?url= parameter' }, 400);

  let targetUrl;
  try {
    // NOTE: url.searchParams.get() already decodes percent-encoding once.
    // Do NOT call decodeURIComponent(raw) again — Impartus uses nested
    // percent-encoded URLs (inm3u8=http%3A%2F%2F...) that double-decoding breaks.
    targetUrl = raw;
    const parsed = new URL(targetUrl);
    // Allow both HTTP and HTTPS — Impartus CDN segment URLs can use plain HTTP.
    if (!['http:', 'https:'].includes(parsed.protocol)) {
      return json({ error: 'Only HTTP/HTTPS URLs are allowed' }, 403);
    }
  } catch {
    return json({ error: 'Invalid URL' }, 400);
  }

  const headers = {};
  const auth = request.headers.get('Authorization');
  if (auth) headers['Authorization'] = auth;
  const ct = request.headers.get('Content-Type');
  if (ct) headers['Content-Type'] = ct;
  const range = request.headers.get('Range');
  if (range) headers['Range'] = range;

  const targetOrigin = new URL(targetUrl).origin;
  const upstreamOrigin = request.headers.get('Origin');
  headers['Origin'] = targetOrigin;
  headers['Referer'] = `${targetOrigin}/ilc/`;
  headers['User-Agent'] = request.headers.get('User-Agent') || 'Mozilla/5.0';
  if (upstreamOrigin) headers['X-Forwarded-Origin'] = upstreamOrigin;

  let lastError;
  const attempts = request.method === 'GET' ? 4 : 1;
  for (let attempt = 1; attempt <= attempts; attempt++) {
    try {
      const upstream = await fetch(targetUrl, {
        method: request.method,
        headers,
        body: ['POST', 'PUT', 'PATCH'].includes(request.method) ? request.body : undefined,
      });

      const respHeaders = { ...CORS };
      const respCt = upstream.headers.get('Content-Type');
      if (respCt) respHeaders['Content-Type'] = respCt;

      if (!upstream.ok && isRetryableProxyError(null, upstream.status) && attempt < attempts) {
        lastError = new Error(`Upstream HTTP ${upstream.status}`);
        await sleep(retryDelay(attempt));
        continue;
      }

      // Buffer the proxied body so broken upstream Content-Length/body pairs are
      // caught here and retried before the browser downloader sees a dead stream.
      const body = await upstream.arrayBuffer();
      return new Response(body, { status: upstream.status, headers: respHeaders });
    } catch (e) {
      lastError = e;
      if (!isRetryableProxyError(e) || attempt === attempts) break;
      await sleep(retryDelay(attempt));
    }
  }
  return json({ error: lastError?.message || 'Proxy request failed' }, 502);
}
