
// mojban TLS terminator — TLS for SNI mojban.ir (via xray 443 fallback) -> HTTP to Next on :80
const https = require('https');
const http = require('http');
const fs = require('fs');
const CERT_DIR = '/etc/letsencrypt/live/mojban.ir';
const opts = {
  key: fs.readFileSync(CERT_DIR + '/privkey.pem'),
  cert: fs.readFileSync(CERT_DIR + '/fullchain.pem'),
};
const server = https.createServer(opts, (req, res) => {
  const headers = Object.assign({}, req.headers, {
    'x-forwarded-proto': 'https',
    'x-forwarded-for': req.socket.remoteAddress || '',
  });
  const preq = http.request(
    { host: '127.0.0.1', port: 80, path: req.url, method: req.method, headers: headers },
    (pres) => { res.writeHead(pres.statusCode || 502, pres.headers); pres.pipe(res); }
  );
  preq.on('error', () => { try { res.writeHead(502); res.end('bad gateway'); } catch (e) {} });
  req.pipe(preq);
});
server.listen(8444, '127.0.0.1', () => console.log('mojban TLS terminator on 127.0.0.1:8444'));
