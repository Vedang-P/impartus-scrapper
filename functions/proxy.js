const CORS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
  'Access-Control-Allow-Headers': 'Authorization, Content-Type',
};

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { ...CORS, 'Content-Type': 'application/json' },
  });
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
    targetUrl = decodeURIComponent(raw);
    const parsed = new URL(targetUrl);
    // Block plain HTTP to prevent SSRF against internal services; allow any HTTPS host
    // (Impartus serves .ts segments from CDN domains, not just impartus.com)
    if (parsed.protocol !== 'https:') {
      return json({ error: 'Only HTTPS URLs are allowed' }, 403);
    }
  } catch {
    return json({ error: 'Invalid URL' }, 400);
  }

  const headers = {};
  const auth = request.headers.get('Authorization');
  if (auth) headers['Authorization'] = auth;
  const ct = request.headers.get('Content-Type');
  if (ct) headers['Content-Type'] = ct;

  try {
    const upstream = await fetch(targetUrl, {
      method: request.method,
      headers,
      body: ['POST', 'PUT', 'PATCH'].includes(request.method) ? request.body : undefined,
    });

    const respHeaders = { ...CORS };
    const respCt = upstream.headers.get('Content-Type');
    if (respCt) respHeaders['Content-Type'] = respCt;

    return new Response(upstream.body, { status: upstream.status, headers: respHeaders });
  } catch (e) {
    return json({ error: e.message }, 502);
  }
}
