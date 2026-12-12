const cookieName = '__Host-cozmo-preview';
const encoder = new TextEncoder();
let signer;

function matches(value, secret) {
  if (typeof value !== 'string' || !secret) return false;
  const submitted = encoder.encode(value);
  const expected = encoder.encode(secret);
  return submitted.length === expected.length && crypto.subtle.timingSafeEqual(submitted, expected);
}

async function proof(method, path, key) {
  signer ??= crypto.subtle.importKey(
    'pkcs8', Uint8Array.from(atob(key), byte => byte.charCodeAt(0)),
    {name: 'ECDSA', namedCurve: 'P-256'}, false, ['sign'],
  );
  const time = Math.floor(Date.now() / 1000);
  const nonce = crypto.randomUUID();
  const data = encoder.encode(`${time}\n${nonce}\n${method}\n${path}`);
  const signature = await crypto.subtle.sign({name: 'ECDSA', hash: 'SHA-256'}, await signer, data);
  return `${time}.${nonce}.${btoa(String.fromCharCode(...new Uint8Array(signature)))}`;
}

function privateEntry(opening = false) {
  return new Response(`<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Cozmo · Private preview</title>
<style>
  body{font:1rem system-ui;background:#f5f7fb;color:#192239;padding:1rem}
  main{max-width:24rem;margin:12vh auto;background:white;border:1px solid #d8e0ec;border-radius:1rem;padding:1.5rem}
  h1{margin-top:0;font-size:1.5rem}
</style>
<main><h1>Cozmo private preview</h1>
<p id="message" role="status">Open the private link from your chat.</p></main>
${opening ? `<script>
(async () => {
  const key = location.hash.slice(1);
  if (!/^[A-Za-z0-9_-]{24}$/.test(key)) return;
  history.replaceState(null, '', location.pathname);
  const message = document.getElementById('message');
  message.textContent = 'Opening your walkthrough…';
  try {
    const response = await fetch('/unlock', {
      method: 'POST', body: key, mode: 'same-origin', credentials: 'same-origin',
    });
    if (response.ok) {
      location.replace('/');
      return;
    }
  } catch {}
  message.textContent = 'Could not open the preview. Try the private link from your chat again.';
})();
</script>` : ''}</html>`, {
    status: opening ? 200 : 401,
    headers: {'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'},
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const origin = request.headers.get('Origin');

    if (url.pathname === '/open' && request.method === 'GET') return privateEntry(true);
    if (url.pathname === '/unlock' && request.method === 'POST') {
      const fetchSite = request.headers.get('Sec-Fetch-Site');
      const length = Number(request.headers.get('Content-Length'));
      if ((origin !== url.origin && fetchSite !== 'same-origin') || length !== 24) {
        return new Response('Invalid request', {status: 400});
      }
      if (!matches(await request.text(), env.PASSCODE)) return new Response('Not authorized', {status: 401});
      return new Response(null, {
        status: 204,
        headers: {
          'Set-Cookie': `${cookieName}=${env.SESSION_KEY}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=28800`,
          'Cache-Control': 'no-store',
        },
      });
    }

    if (origin && origin !== url.origin) return new Response('Forbidden', {status: 403});
    const session = request.headers.get('Cookie')?.match(/(?:^|;\s*)__Host-cozmo-preview=([^;]+)/)?.[1];
    if (!matches(session, env.SESSION_KEY)) return privateEntry();

    const target = new URL(env.UPSTREAM);
    target.pathname = url.pathname;
    target.search = url.search;
    const upstream = new Request(target, request);
    upstream.headers.delete('Host');
    upstream.headers.delete('Cookie');
    upstream.headers.delete('Authorization');
    upstream.headers.set('X-Cozmo-Proof', await proof(request.method, target.pathname + target.search, env.SIGNING_KEY));
    if (origin) upstream.headers.set('Origin', target.origin);

    let response;
    try {
      response = await fetch(upstream, {redirect: 'manual'});
    } catch {
      return new Response('Preview is offline. Check that Cozmo is running on the PC.', {status: 503});
    }
    if (response.webSocket) return response;
    const result = new Response(response.body, response);
    result.headers.set('Cache-Control', 'private, no-store');
    return result;
  },
};
